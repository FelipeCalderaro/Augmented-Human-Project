"""Situational awareness (Jarvis step 1): an event log of what the user is doing, and a "Now" block built from
it for every trusted prompt.

Signals are sampled every 30 s and logged only when they change (events table in agent.db): at the PC (active /
idle / away), the game, the phone's place and activity, and sleep from a watch (via POST /phone). The Now block
says what is true now and since when ("playing Titanfall 2 for 40 min"), so replies and openers fit the moment
without being told. It goes with the latest user message only, never into the cached system prompt (AG-08), and
never to channels other people can read (Discord, webhooks): it carries the user's location.

The log feeds what comes next: routines learned from it (prediction), and the VPS node's copy.
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time

from loguru import logger

SAMPLE_S = 30
SUSPEND_S = 120  # a sample loop this much late: the PC was asleep (a blocked loop never stalls 2 min)
ACTIVE_S = 120  # input this recent: actively using the PC
_FRIEND_SAID: dict[tuple[str, str], float] = {}  # (friend, game) -> when friend_alert last told the user
LOCAL = {"llama", "lmstudio"}  # runtimes on this PC: nothing in a prompt leaves it
# The tools that read a sense's data: hidden too while that sense is local-only and a hosted model answers.
SENSE_TOOLS = {"email": {"read_email"}, "phone": {"phone_health", "phone_location", "route"},
               "steam": {"steam_friends", "steam_watch"}, "calendar": {"list_events", "get_event", "find_free_slots"}}


def allowed(cfg, name: str) -> bool:
    """A sense may run and reach the prompt: it's on, and if it's marked local-only (senses.local_only), the model
    answering runs on this PC. With OpenRouter in use its data stays here: not refreshed, not in the Now note, and
    its tools hidden. `name` is a senses toggle, or "phone" (location, health) / "calendar", which have none."""
    return bool(getattr(cfg.senses, name, True)) and not (name in cfg.senses.local_only and cfg.llm.backend not in LOCAL)


def hidden_tools(cfg) -> set[str]:
    return {t for s, ts in SENSE_TOOLS.items() if not allowed(cfg, s) and s in cfg.senses.local_only for t in ts}


def last(db, kind: str) -> tuple[float, str] | None:
    row = db.execute("SELECT ts, value FROM events WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
    return (row[0], row[1]) if row else None


def record(db, kind: str, value: str, now: float | None = None, **data) -> bool:
    """Logs `kind` = `value` if it changed; True when it did."""
    prev = last(db, kind)
    if prev and prev[1] == value:
        return False
    db.execute("INSERT INTO events(ts, kind, value, data) VALUES (?,?,?,?)",
               (now or time.time(), kind, value, json.dumps(data) if data else None))
    return True


def sample(core) -> dict[str, str]:
    """The current value of every signal, from what ah-core already knows."""
    from ah.agent import desk, phone

    p = desk.presence(core)
    pc = "away" if not p["at_pc"] else "active" if p["last_input_s"] < ACTIVE_S else "idle"
    ph = phone.state(core.cfg)
    out = {"pc": pc, "game": p["game"] or "none", "place": ph.get("place", "unknown"),
           "activity": ph.get("activity", "unknown") if not ph.get("stale", True) else "unknown"}
    if "sleeping" in ph:  # present only while fresh (phone.state)
        out["sleep"] = "asleep" if ph["sleeping"] else "awake"
    if allowed(core.cfg, "apps") and pc != "away" and out["game"] == "none":  # the program, never its window title
        out["app"] = desk.app_name(desk.foreground_exe()) or "none"
    if allowed(core.cfg, "media"):
        out["media"] = desk.now_playing() or "none"
    d = getattr(core, "discord", None)
    out["call"] = f"#{d.vc.channel.name}" if d and d.in_call() else "none"
    if (fr := getattr(core, "friends", None)) is not None:  # watched Steam friends: alerts, and their habits
        from ah.agent import steam
        by_id = {f["id"]: f for f in fr}
        for w in steam.watches():
            out[f"friend:{w['name']}"] = steam.status(by_id.get(w["id"]))
    return out


async def friend_alert(core, name: str, value: str) -> None:
    """A watched Steam friend changed: tell the user if they started the game the watch is for. Not on the first
    sight after a watch is set (already playing isn't "just started"), nor for staying in the same game."""
    from ah import flow
    from ah.agent import steam

    rows = core.agent.db.execute("SELECT value FROM events WHERE kind=? ORDER BY id DESC LIMIT 2",
                                 (f"friend:{name}",)).fetchall()
    if len(rows) < 2:
        return
    ws = steam.watches()
    for w in ws:
        if w["name"] == name and steam.matches(w, value) and not steam.matches(w, rows[1][0]):
            # Steam flips to "online" when they tab out or idle: Kairan "started" Stellaris 3 times between 23:58
            # and 02:37 (2026-10-31). Once per game every 3 h, and a silent note in quiet hours.
            now = time.time()
            if not steam.in_hours(w, time.localtime(now).tm_hour) or now - _FRIEND_SAID.get((name, value), 0) < 3 * 3600:
                continue
            _FRIEND_SAID[(name, value)] = now
            from ah.agent.companion import quiet
            text = f"{name} just came online on Steam." if value == "online" else f"{name} just started playing {value} on Steam."
            flow.emit("signal:friend", "notify", text)
            cfg = getattr(core, "cfg", None)
            night = cfg and quiet(cfg.companion.quiet_hours, time.localtime().tm_hour)
            await core.notify(text, "low" if night else "normal")
            if w["once"]:  # done: the watch goes, and so does what was recorded of them for it
                steam._save([x for x in ws if x is not w], core.agent.db)


def record_night(db, ph: dict) -> bool:
    """Health Connect reports a night as a session after it ends (slept_h, woke), never a live asleep/awake, so the
    sleep signal had no events and bedtime and waking could never become habits. Logged once, at its real times."""
    try:
        woke = time.mktime(time.strptime(str(ph.get("woke", "")), "%Y-%m-%d %H:%M"))
        slept = float(ph["slept_h"])
    except (KeyError, TypeError, ValueError):
        return False
    if slept <= 0 or db.execute("SELECT 1 FROM events WHERE kind='sleep' AND value='awake' AND abs(ts - ?) < 1800",
                                (woke,)).fetchone():
        return False
    db.executemany("INSERT INTO events(ts, kind, value, data) VALUES (?, 'sleep', ?, NULL)",
                   [(woke - slept * 3600, "asleep"), (woke, "awake")])
    return True


def _for(db, kind: str, now: float, before: str = " ", after: str = "") -> str:
    """How long the current value has held ("for 40 min"), or "" before the first event."""
    prev = last(db, kind)
    if not prev:
        return ""
    m = round((now - prev[0]) / 60)
    return before + ("just now" if m < 1 else f"for {m} min" if m < 90 else f"for {m / 60:.1f} h") + after


# --- step 2: routines -----------------------------------------------------------------------------------------
# What usually happens next, from the log itself: the value each signal had at the same hour on the same weekday
# over the last weeks, or at the same hour on each recent day. ponytail: plain frequencies, no model; a sequence
# model when these miss obvious habits.
WEEKS, DAYS = 6, 14
MIN_SEEN, MIN_SHARE = 3, 0.6  # at least 3 observations, and the same value 60% of the time
HORIZON_H = (1, 2, 3)
SAYS = {"pc": {"away": "away from the PC", "active": "at the PC", "idle": "at the PC"},
        "sleep": {"asleep": "asleep", "awake": "awake"}}


def value_at(db, kind: str, t: float) -> str | None:
    row = db.execute("SELECT value FROM events WHERE kind=? AND ts<=? ORDER BY ts DESC LIMIT 1", (kind, t)).fetchone()
    return row[0] if row else None


def predict(db, kind: str, t: float) -> tuple[str, str, int, int] | None:
    """(value, "Thursdays" | "most days", times, seen) when `kind` at time `t` is a habit, else None. The learned
    model (learn.habit, "learned", percent of 100) first; the frequency rule when it has none or isn't sure."""
    from ah.agent import learn

    if m := learn.habit(db, kind, t):
        return m[0], "learned", round(m[1] * 100), 100
    first = db.execute("SELECT MIN(ts) FROM events WHERE kind=?", (kind,)).fetchone()[0]
    if first is None:
        return None
    for label, step, n in ((time.strftime("%As", time.localtime(t)), 7 * 86400, WEEKS), ("most days", 86400, DAYS)):
        seen = [v for i in range(1, n + 1) if (ti := t - i * step) >= first and (v := value_at(db, kind, ti))]
        if len(seen) >= MIN_SEEN:
            top = max(set(seen), key=seen.count)
            if seen.count(top) / len(seen) >= MIN_SHARE:
                return top, label, seen.count(top), len(seen)
    return None


def say(kind: str, value: str) -> str:
    if kind == "place":
        return f"phone at {value}"
    if kind == "game":
        return "not gaming" if value == "none" else f"playing {value}"
    if kind.startswith("friend:"):
        return f"{kind[7:]} {value}" if value in ("online", "offline") else f"{kind[7:]} playing {value}"
    return SAYS.get(kind, {}).get(value, value)


def likely_next(db, current: dict[str, str], now: float) -> list[str]:
    """Upcoming changes from habits: "phone at gym around 19:00 (Thursdays, 4/5)". Only what differs from now,
    once per signal, nearest first."""
    out, done = [], set()
    for h in HORIZON_H:
        t = now + h * 3600
        for kind, cur in current.items():
            # these flip too often to predict by the hour; a watched friend is never predicted (an alert, not a habit)
            if kind in done or kind in ("activity", "media", "app") or kind.startswith("friend:"):
                continue
            p = predict(db, kind, t)
            if p and p[0] != cur and say(kind, p[0]) != say(kind, cur):
                done.add(kind)
                out.append(f"{say(kind, p[0])} around {time.strftime('%H:00', time.localtime(t))} "
                           + (f"(learned, {p[2]}% sure)" if p[1] == "learned" else f"({p[1]}, {p[2]}/{p[3]})"))
    return out


def upcoming(events: list[dict], now: float, limit: int = 3) -> list[str]:
    """The next calendar events (refreshed by watch): "Volleyball at 19:00 (in 2.5 h)", "Dentist tomorrow 10:00"."""
    from datetime import datetime

    out = []
    for e in events:
        try:
            start = datetime.fromisoformat(str(e.get("start", ""))).astimezone().timestamp()
        except ValueError:
            continue
        if start < now - 600:  # started more than 10 min ago
            continue
        hours = (start - now) / 3600
        day = time.strftime("%Y-%m-%d", time.localtime(start))
        when = (time.strftime("at %H:%M", time.localtime(start)) if day == time.strftime("%Y-%m-%d", time.localtime(now))
                else time.strftime("tomorrow %H:%M", time.localtime(start)))
        soon = f" (in {round(hours * 60)} min)" if hours < 1.5 else f" (in {hours:.1f} h)" if hours < 12 else ""
        out.append(f"{e.get('title', 'event')} {when}{soon}")
        if len(out) == limit:
            break
    return out


def last_talk(db, now: float) -> str:
    """When the user last spoke to the agent anywhere they own (voice, text, Telegram): "3 h ago"."""
    row = db.execute("SELECT MAX(m.ts) FROM messages m JOIN sessions s ON s.id = m.session_id WHERE m.role='user' "
                     "AND s.channel IN ('voice','text','telegram')").fetchone()
    if not row or not row[0]:
        return ""
    m = (now - row[0]) / 60
    return "just now" if m < 2 else f"{round(m)} min ago" if m < 90 else f"{m / 60:.1f} h ago" if m < 48 * 60 else \
        f"{round(m / 1440)} days ago"


def _workout(w: dict | None, now: float) -> str:
    """ "last workout: running, 45 min, 7.2 km, ended 18:05" (today) or "... ended yesterday 18:05"; older: ""."""
    if not isinstance(w, dict) or not w.get("end"):
        return ""
    day = w["end"][:10]
    when = ("" if day == time.strftime("%Y-%m-%d", time.localtime(now)) else
            "yesterday " if day == time.strftime("%Y-%m-%d", time.localtime(now - 86400)) else None)
    if when is None:
        return ""
    km = f", {w['km']} km" if w.get("km") else ""
    return f"last workout: {w['type']}, {w['min']} min{km}, ended {when}{w['end'][11:]}"


def now_block(core, now: float | None = None) -> str:
    """What is going on right now, in a few plain lines for the model."""
    from ah.agent import memory, phone

    now = now or time.time()
    db, s = core.agent.db, sample(core)
    user = core.cfg.general.user_name or "The user"
    lines = [f"It is {time.strftime('%A %H:%M', time.localtime(now))}."]
    # The model got "on Friday" wrong (scheduled it for Tuesday): the next days' dates, so it doesn't count.
    lines.append("Next days: " + ", ".join(time.strftime("%a %Y-%m-%d", time.localtime(now + d * 86400))
                                            for d in range(1, 8)) + ".")
    at = {"active": "at the PC, using it", "idle": "at the PC, not typing", "away": "away from the PC"}[s["pc"]]
    lines.append(f"{user} is {at}{_for(db, 'pc', now, ' (', ')')}.")
    if s["game"] != "none":
        lines.append(f"Playing {s['game']}{_for(db, 'game', now)}.")
    if s.get("app", "none") != "none":
        lines.append(f"In {s['app']}{_for(db, 'app', now)}.")
    if s.get("media", "none") != "none":
        lines.append(f"Listening to {s['media']} on Spotify.")
    if s.get("call", "none") != "none":
        d = core.discord
        lines.append(f"In a Discord call in {s['call']} with {', '.join(d.roster()) or 'nobody else'}"
                     f"{_for(db, 'call', now)}.")
    elif getattr(getattr(core, "discord", None), "status", "") == "ready":  # else "I'm in the channel" from history
        lines.append("Not in a Discord call (discord_join_call joins the user's).")
    cfg = core.cfg
    if allowed(cfg, "calendar") and (agenda := upcoming(getattr(core, "agenda", []), now)):
        lines.append("Calendar: " + "; ".join(agenda) + ".")
    w = getattr(core, "weather", None)
    if w and now - w["ts"] < 3 * 3600 and allowed(cfg, "weather"):
        lines.append(f"Weather: {w['summary']}" + (f"; heads-up: {'; '.join(w['alerts'])}" if w["alerts"] else "") + ".")
    if talked := last_talk(db, now):
        lines.append(f"Last talked with you {talked}.")
    ph = phone.state(core.cfg) if allowed(cfg, "phone") else {}  # location and health: local-only keeps them here
    if s["place"] != "unknown" and ph:
        bits = [f"phone at {s['place']}{_for(db, 'place', now)}"]
        if s["activity"] not in ("unknown", "still"):
            bits.append(s["activity"])
        if "battery" in ph:
            bits.append(f"battery {ph['battery']}%{' charging' if ph.get('charging') else ''}")
        lines.append("; ".join(bits).capitalize() + ".")
    woke_today = str(ph.get("woke", "")).startswith(time.strftime("%Y-%m-%d", time.localtime(now)))
    health = ["not wearing the watch" if ph.get("worn") is False else "",
              f"heart rate {ph['heart_rate']}" if "heart_rate" in ph and ph.get("worn") is not False else "",
              phone.moving(ph["motion"]) if "motion" in ph and ph.get("worn") is not False else "",
              f"{ph['steps']} steps today" if "steps" in ph else "",
              f"{ph['distance'] / 1000:.1f} km today" if ph.get("distance") else "",
              f"{ph['steps_yesterday']} steps yesterday" if ph.get("steps_yesterday") else "",
              f"{ph['active_calories']} active kcal today" if ph.get("active_calories") else "",
              _workout(ph.get("workout"), now),
              "asleep" if ph.get("sleeping") else "",
              f"slept {ph['slept_h']} h, woke at {ph['woke'][11:]}" if woke_today and "slept_h" in ph else "",
              f"{ph['deep_min']} min deep and {ph.get('rem_min', 0)} min REM sleep"
              if woke_today and "deep_min" in ph else ""]
    if any(health):
        lines.append("Watch: " + ", ".join(h for h in health if h) + ".")
    if allowed(cfg, "phone") and (nxt := likely_next(db, s, now)):  # routines: where they usually go next
        lines.append("Usually next: " + "; ".join(nxt) + ".")
    from ah.agent import insights
    lines += insights.now_lines(s)  # session length, the usual next program, a hard week (nightly, a file read)
    lines += senses_lines(core, ph, now, at_pc=s["pc"] == "active")
    if loops := memory.due_loops():
        # Background, not a script: it brought them up in reply after reply, done ones too.
        lines.append("Open follow-ups (bring one up only if it fits the conversation; if it's done or they said "
                     "drop it, delete it with memory_replace): " + "; ".join(loops[:3]))
    if jobs := running_jobs(db):  # it said "I can't repeat that" while its own 20-min job was running
        lines.append("Your scheduled jobs (change one with edit_job): " + "; ".join(jobs) + ".")
    if mine := own_status(core, db):  # "what are you up to?" got "on duty, keeping track of everything"
        lines.append(mine)
    if (board := getattr(core, "board", None)) and (b := board.summary()):
        lines.append(b)
    return " ".join(lines)


def own_status(core, db) -> str:
    """What the agent itself has coming, running and just did, so it can say so."""
    try:
        nxt = db.execute("SELECT id, skill, prompt, next_run FROM jobs WHERE enabled=1 ORDER BY next_run LIMIT 3").fetchall()
        last = db.execute("SELECT ts, user_text FROM traces WHERE channel='background' AND reply != '' "
                          "ORDER BY ts DESC LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        return ""
    # The task, never its reply: "Background check on the unread emails is in progress" rode along with every
    # message, and chat after chat went back to the emails (2026-10-30, 17 read_email calls answering "4").
    task = lambda t: re.sub(r"^\(On your own initiative, because:.*?\.\)\s*", "", t or "", flags=re.S)  # noqa: E731
    jobs = getattr(core, "jobs", None)
    busy = [task(t["task"])[:60] for t in (getattr(jobs, "tasks", None) or {}).values() if t.get("state") != "done"]
    bits = []
    if nxt:
        # With the job id: "move my morning brief" called edit_job("morning-brief"), failed, and made a duplicate.
        bits.append("next up " + ", ".join(f"{s or ' '.join(p.split()[:6])} (job {j}) "
                                           f"{time.strftime('%a %H:%M', time.localtime(n))}" for j, s, p, n in nxt))
    if busy:
        bits.append("working on " + "; ".join(busy[:2]))
    # Finished and recent only: "last background work (Wed 15:00): (Scheduled job, due now.) Remind Felipe to
    # contact Base T1" sat in every Now note for hours, read as an open order, and was sent twice more (2026-11-04).
    if last and time.time() - last[0] < 2 * 3600:
        job = re.sub(r"^\(Scheduled job, due now\.\)\s*", "", last[1] or "")
        bits.append(f"finished background work ({time.strftime('%a %H:%M', time.localtime(last[0]))}, done, "
                    "nothing left to do about it): " + " ".join(task(job).split())[:90])
    return ("What you're doing yourself: " + "; ".join(bits) + ".") if bits else ""


def running_jobs(db) -> list[str]:
    """The jobs the user asked for that are still on (not the built-in rituals)."""
    from ah.agent.jobs import Jobs

    try:
        rows = db.execute("SELECT id, kind, spec, prompt FROM jobs WHERE enabled=1 AND id NOT IN (?,?,?) "
                          "ORDER BY next_run LIMIT 5", Jobs.SEEDED).fetchall()
    except sqlite3.OperationalError:  # no jobs table yet
        return []
    return [f"{j} ({k} {s}): {p[:120]}" for j, k, s, p in rows]


def awareness(core, now: float | None = None) -> dict:
    """For Settings → Awareness: what the agent has observed in the last 24 h, what its initiative loop did with
    it, and in plain words why it is (or isn't yet) predicting and acting, and whether that's expected."""
    from collections import Counter

    from ah.agent import desk
    from ah.agent.initiative import paused

    now, db, cfg = now or time.time(), core.agent.db, core.cfg
    day = now - 86400
    first = db.execute("SELECT MIN(ts) FROM events").fetchone()[0]
    # the owner's own signals; a watched friend's state exists only for its alert and is never shown as their life
    kinds = [k for (k,) in db.execute("SELECT DISTINCT kind FROM events WHERE kind NOT LIKE 'friend:%'")]
    timeline = [{"ts": day, "kind": k, "value": v} for k in kinds if (v := value_at(db, k, day))] + [
        {"ts": ts, "kind": k, "value": v} for ts, k, v in
        db.execute("SELECT ts, kind, value FROM events WHERE ts > ? AND kind NOT LIKE 'friend:%' ORDER BY ts", (day,))]
    counts = dict(db.execute("SELECT kind, COUNT(*) FROM events WHERE ts > ? GROUP BY kind", (day,)).fetchall())
    ini = getattr(core, "initiative", None)
    rounds = Counter(r for ts, r in (ini.rounds if ini else []) if ts > day)
    told = dict(db.execute("SELECT COALESCE(outcome, 'waiting'), COUNT(*) FROM initiatives WHERE ts > ? AND "
                           "said != '' GROUP BY 1", (day,)).fetchall())
    trusted = db.execute("SELECT COUNT(*) FROM trusted").fetchone()[0]
    acted = db.execute("SELECT COUNT(*) FROM audit WHERE ts > ?", (day,)).fetchone()[0]
    try:
        predictions = likely_next(db, sample(core), now)
    except Exception:
        predictions = []
    win_idle, idle = desk.windows_idle_s(), desk.last_input_s()
    why = []
    hours = (now - first) / 3600 if first else 0
    if hours < 72:
        ready = time.strftime("%a %d %b", time.localtime((first or now) + 3 * 86400))
        why.append({"tone": "warn", "expected": True, "text":
                    f"The activity log is {hours:.0f} h old. A daily habit needs the same thing at the same hour on "
                    f"3 different days (weekly ones, 3 weeks), so predictions can start around {ready}."})
    if desk._input["hooked"] and win_idle < 1 and idle > 5:
        why.append({"tone": "ok", "expected": False, "text":
                    "Windows' own idle timer is stuck at 0 s on this PC (a controller, Parsec or Armoury Crate keeps "
                    "resetting it), so before the fix you always looked active and the PC signal never changed. "
                    "Presence now comes from real keyboard and mouse input only."})
    if counts.get("pc", 0) <= 1 and hours > 6:
        why.append({"tone": "warn", "expected": False, "text":
                    "At the PC / idle / away changed at most once in 24 h: too few changes to learn a routine from."})
    if not cfg.autonomy.enabled:
        why.append({"tone": "err", "expected": False, "text": "Initiative is off (Companion → Bring things up on its own)."})
    elif paused(now):
        why.append({"tone": "warn", "expected": True, "text": "Initiative is paused (you said \"pause\")."})
    blocked = {r: n for r, n in rounds.items() if r not in ("told", "none", "nothing")}
    if rounds:
        why.append({"tone": "ok", "expected": True, "text":
                    f"{sum(rounds.values())} checks since ah-core started: {rounds.get('nothing', 0)} found nothing new, "
                    f"{rounds.get('none', 0)} judged not worth saying, {rounds.get('told', 0)} said something"
                    + (f"; held back by {', '.join(f'{k} ({n})' for k, n in blocked.items())}" if blocked else "") + "."})
    if not trusted:
        why.append({"tone": "idle", "expected": True, "text":
                    f"Nothing runs without asking yet: after you approve the same action {cfg.autonomy.trust_after} "
                    "times in a row it offers \"Always\". Deleting never becomes automatic."})
    if not acted:
        why.append({"tone": "idle", "expected": True, "text":
                    "No actions taken on its own in 24 h: so far initiative only speaks up; acting needs trusted actions."})
    return {"since": first, "now": now, "timeline": timeline, "counts": counts, "rounds": dict(rounds),
            "told": told, "trusted": trusted, "acted": acted, "predictions": predictions,
            "input": {"hooks": desk._input["hooked"], "idle_s": round(idle), "windows_idle_s": round(win_idle, 1)},
            "why": why}


OFF_VALUES = {"none", "away", "offline", "still", "home", "awake", "unknown", ""}  # nothing going on, for the heatmap


def heat(db, kind: str, now: float, weeks: int = 6) -> list[list[float]]:
    """Hour-of-week heatmap of a signal: 7 rows (Monday first) × 24 hours, each the share of the last `weeks` weeks
    that hour had something going on (at the PC, in a game, away from home, asleep…). -1: never sampled."""
    start = now - weeks * 7 * 86400
    rows = db.execute("SELECT ts, value FROM events WHERE kind=? AND ts > ? ORDER BY ts", (kind, start)).fetchall()
    cur, i = value_at(db, kind, start), 0
    on, seen = [[0] * 24 for _ in range(7)], [[0] * 24 for _ in range(7)]
    t = start - start % 3600 + 1800  # the middle of each hour
    while t < now:
        while i < len(rows) and rows[i][0] <= t:
            cur, i = rows[i][1], i + 1
        if cur is not None:
            lt = time.localtime(t)
            seen[lt.tm_wday][lt.tm_hour] += 1
            on[lt.tm_wday][lt.tm_hour] += cur not in OFF_VALUES
        t += 3600
    return [[round(on[d][h] / seen[d][h], 2) if seen[d][h] else -1 for h in range(24)] for d in range(7)]


def brain(core, now: float | None = None) -> dict:
    """Settings → Brain: everything happening behind the scenes. Awareness (24 h of signals, why) plus the gate as it
    stands, what it held back and why, its recent decisions, background work and approvals waiting, the schedule,
    each signal's habit evidence, follow-ups, goals and mood."""
    from ah.agent import memory
    from ah.agent.initiative import SPOKE

    now = now or time.time()
    out, db, cfg = awareness(core, now), core.agent.db, core.cfg
    ini, jobs = getattr(core, "initiative", None), getattr(core, "jobs", None)
    last_spoke = db.execute(f"SELECT MAX(ts) FROM initiatives WHERE {SPOKE}").fetchone()[0] or 0
    out["gate"] = {
        "state": ini.blocked(now, False) if ini else "not running",  # "" = open
        "cooldown_left_s": max(0, round(cfg.autonomy.cooldown_min * 60 - (now - last_spoke))) if last_spoke else 0,
        "spoke_today": ini._today(now, SPOKE) if ini else 0, "work_today": ini._today(now, "said LIKE 'DO:%'") if ini else 0,
        "daily_max": cfg.autonomy.daily_max, "check_every_min": cfg.autonomy.check_every_min,
        "urgent": bool(ini and ini.urgent)}
    out["held"] = [{"ts": t, "why": w, "what": what} for t, w, what in (ini.held if ini else [])][::-1]
    out["pending"] = [{"kind": k, "value": v} for k, v in (ini.pending if ini else [])]
    out["recent_rounds"] = [{"ts": t, "result": r} for t, r in (ini.rounds[-60:] if ini else [])][::-1]
    out["decisions"] = [{"ts": t, "trigger": tr, "said": s, "outcome": o} for t, tr, s, o in db.execute(
        "SELECT ts, trigger, said, outcome FROM initiatives ORDER BY ts DESC LIMIT 30")]
    out["tasks"] = [{"id": tid, "task": t.get("task", "")[:240], "state": t.get("state"), "result": (t.get("result") or "")[:240]}
                    for tid, t in list((jobs.tasks if jobs else {}).items())[-20:]][::-1]
    out["approvals"] = [{"id": a.id, "summary": a.summary, "tool": a.tool, "channel": a.channel}
                        for a in core.agent.approvals.values() if not a.future.done()]
    out["schedule"] = [j for j in (jobs.all_jobs() if jobs else []) if j["enabled"]][:10]
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    habits = []
    for (k,) in db.execute("SELECT DISTINCT kind FROM events WHERE kind NOT LIKE 'friend:%' ORDER BY kind"):
        days = db.execute("SELECT COUNT(DISTINCT date(ts,'unixepoch','localtime')), MIN(ts) FROM events WHERE kind=?",
                          (k,)).fetchone()
        nxt = [{"in_h": h, "value": p[0], "when": p[1], "times": p[2], "seen": p[3]}
               for h in HORIZON_H if (p := predict(db, k, now + h * 3600))]
        habits.append({"kind": k, "now": value_at(db, k, now), "days": days[0], "since": days[1], "next": nxt,
                       "changes_24h": out["counts"].get(k, 0), "heat": heat(db, k, now)})
    from ah.agent import learn

    try:
        out["models"] = json.loads(learn.HABITS.read_text("utf-8")).get("report", {})
    except (OSError, ValueError):
        out["models"] = {}
    out["places"] = learn.spots()
    from ah.agent import graph, rank, series
    graph.init(db)
    rank.init(db)
    out["ranked"] = [dict(zip(("ts", "kind", "text", "impact", "urgency", "alignment", "confidence", "novelty", "score", "sent"), r))
                     for r in db.execute("SELECT ts, kind, text, impact, urgency, alignment, confidence, novelty, score, sent FROM candidates "
                                         "WHERE ts > ? ORDER BY ts DESC, score DESC LIMIT 25", (now - 86400,))]
    out["goals_measured"] = [p for g in graph.goals(db) if (p := graph.progress(db, g, now))]
    out["people"], out["skills"], out["deadlines"] = graph.cadence(db, now)[:10], graph.recall(db, now)[:10], graph.deadline_risk(db, now)[:5]
    out["metrics_tracked"] = len(series.metrics(db))
    out["embeddings"] = "EmbeddingGemma" if rank.ready() else "hashed n-grams (download EmbeddingGemma in Setup for better matching)"
    from ah.agent import insights
    out["insights"] = {k: v for k, v in insights.get().items() if k != "days"}
    m = getattr(core, "money", None) or {}
    out["money"] = {"forecast_month": m.get("forecast_month"), "recurring": m.get("recurring", []), "spent_month": m.get("spent_month")}
    try:
        out["styles"] = [{"channel": c, "arm": a, "n": n, "won": r} for c, a, n, r in db.execute(
            "SELECT channel, arm, COUNT(*), COALESCE(SUM(reward), 0) FROM styles WHERE reward IS NOT NULL GROUP BY channel, arm")]
    except sqlite3.OperationalError:  # no written replies since this shipped
        out["styles"] = []
    out["habits"], out["habit_rule"] = habits, {"min_seen": MIN_SEEN, "min_share": MIN_SHARE, "weeks": WEEKS, "days": DAYS}
    loops = []
    for ln in (memory.path("loops").read_text("utf-8").splitlines() if memory.path("loops").exists() else []):
        if m := memory.LOOP.match(ln.strip()):
            due = m[1] or ""
            loops.append({"text": (m[2] or m[3] or "").strip(), "due": due,
                          "status": "waiting on its job" if "[job " in ln else "due" if due <= today else "later"})
    out["followups"] = loops
    out["goals"] = [ln[2:] for ln in (memory.path("goals").read_text("utf-8").splitlines()
                                      if memory.path("goals").exists() else []) if ln.startswith("- ")]
    mood = memory.path("loops").with_name("MOOD.md")
    out["mood"] = mood.read_text("utf-8").strip() if mood.exists() else ""
    return out


def reach_line(core) -> str:
    """Which ways to the user work right now: the agent says how it would reach them, and picks one that works."""
    tg, ub, dc = (getattr(core, k, None) for k in ("telegram", "userbot", "discord"))
    ok = lambda x: bool(x and x.ready())  # noqa: E731
    msg = [n for n, up in (("your Telegram account", ok(ub)), ("Telegram bot", ok(tg)),
                           ("Discord DM", bool(dc and getattr(dc, "status", "") == "ready"))) if up]
    call = [n for n, up in (("Telegram call to their phone", ok(ub) and getattr(ub, "calls", None) is not None),
                            ("Discord voice", bool(dc and getattr(dc, "status", "") == "ready"))) if up]
    if not (msg or call):
        return ""
    return (f"Ways to reach them now: messages by {', '.join(msg) or 'nothing'}; calls by "
            f"{', '.join(call) or 'nothing'}" + ("; you're in a Telegram call with them" if getattr(ub, "in_call", False) else "") + ".")


def blind_spots(core) -> list[str]:
    from ah import config
    cfg, cal = getattr(core, "cfg", None), getattr(core, "calendar", None)
    out = []
    if cfg is None:
        return out
    if not (cal and cal.connected()):
        out.append("their calendar")
    if cfg.senses.money and not (cfg.money.item_ids and config.secret("PLUGGY_CLIENT_ID")):
        out.append("their bank accounts and spending")
    if cfg.senses.steam and not cfg.steam.steam_id:
        out.append("Steam friends and wishlist")
    if cfg.senses.anime and not config.secret("ANILIST_TOKEN"):
        out.append("their anime list")
    return out


def senses_lines(core, ph: dict, now: float, at_pc: bool = False) -> list[str]:
    """Travel, email, anime, PC health, the phone's own extras: one short line each, only when there's news."""
    out = []
    if reach := reach_line(core):
        out.append(reach)
    if blind := blind_spots(core):  # without this, an unconnected calendar reads as an empty day
        out.append("Not set up, so you can't see it (say so if asked; it's set up in Settings → Integrations): "
                   + ", ".join(blind) + ".")
    cfg = getattr(core, "cfg", None)  # (a bare test core has none: everything shows)
    on = lambda name: cfg is None or allowed(cfg, name)  # noqa: E731 (cached before a switch to a hosted model: stays out)
    if (t := getattr(core, "travel", None)) and t["start"] > now and on("travel"):
        leave = time.strftime("%H:%M", time.localtime(t["leave"]))
        out.append(f"To get to {t['title']}: about {t['minutes']} min by car, leave by {leave}"
                   + (" (now!)" if t["leave"] <= now else "") + ".")
    if on("calendar") and (new := [e for ts, e in getattr(core, "new_events", []) if now - ts < 86400]):
        out.append("Added to the calendar today: " + "; ".join(
            f"{e['title']} ({e['start'][:16].replace('T', ' ')}{', ' + e['account'] if e.get('account') else ''})"
            for e in new[:3]) + ".")
    if on("email") and (mail := getattr(core, "mail", None)):
        from ah.agent.senses import READ_BY_AGENT
        new = [m for m in mail if m.get("id") not in READ_BY_AGENT]
        seen = len(mail) - len(new)
        if new:
            out.append("Unread email: " + "; ".join(f"{m['from']}: {m['subject']}" for m in new[:3]) + ".")
        if seen:
            out.append(f"{seen} more unread email{'s' if seen > 1 else ''} you already read and reported on: "
                       "nothing to do unless they ask.")
    if on("anime") and (eps := [e for ts, e in getattr(core, "new_episodes", []) if now - ts < 86400]):
        seen = {w["title"]: w["progress"] for w in getattr(core, "watching", None) or []}
        out.append("New episodes: " + "; ".join(
            e + (f" (they've seen {seen[t]})" if (t := e.rsplit(" episode ", 1)[0]) in seen else "")
            for e in eps[:3]) + ".")
    if on("pc_health") and (pc := getattr(core, "pc", None)):
        from ah.agent.initiative import muted
        bits = ([] if "disk" in muted() else [f"disk {d}" for d in pc["low_disks"]]) \
            + [f"downloaded {f}" for f in pc["downloaded"]]
        if (pc.get("gpu_c") or 0) >= 85:
            bits.append(f"GPU at {pc['gpu_c']}°C")
        if bits:
            out.append("PC: " + "; ".join(bits) + ".")
    if on("money") and (m := getattr(core, "money", None)):
        from ah.agent.money import money
        out.append("Money: " + "; ".join(m["accounts"]) + f"; spent this month {money(m['spent_month'])}"
                   + (f" (on pace for {money(m['forecast_month'])} by month end)" if m.get("forecast_month") else "")
                   + "".join(f"; {r['what']} {money(r['amount'])} expected {r['next']}" for r in m.get("recurring", [])
                             if r["next"] <= time.strftime("%Y-%m-%d", time.localtime(now + 3 * 86400)))
                   + "".join(f"; {b['card']} bill {money(b['amount'])} due {b['due']}" for b in m["bills_due"]) + ".")
    if on("steam") and (fr := getattr(core, "friends", None)):  # was the first 6 names only: "who's online?" got 6 of 27
        playing = [f for f in fr if f["game"]]
        out.append(f"Steam: {len(fr)} friends online, {len(playing)} in a game"
                   + (": " + "; ".join(f"{f['name']} ({f['game']})" for f in playing[:12]) if playing else "")
                   + ". steam_friends has everyone.")
    if on("steam") and (sales := getattr(core, "sales", None)):
        out.append("Wishlist on sale: " + "; ".join(f"{x['name']} -{x['discount']}% {x['price']}" for x in sales[:3]) + ".")
    if isinstance(ph.get("hrv"), int) and ph.get("hrv_base") and ph["hrv"] < 0.7 * ph["hrv_base"]:
        out.append(f"Heart-rate variability {ph['hrv']} ms, well below their usual {round(ph['hrv_base'])}: "
                   "possibly stressed or tired.")
    if ph.get("car"):
        out.append("Phone connected to the car.")
    bits = [b for b in ("on a phone call" if ph.get("in_call") else "",
                        "Do Not Disturb on" if ph.get("dnd") else "",
                        "earbuds in" if ph.get("earbuds") else "",
                        f"using {ph['foreground_app']}" if ph.get("foreground_app") else "",
                        f"next alarm {ph['next_alarm'][5:]}" if ph.get("next_alarm") else "") if b]
    hour = time.localtime(now).tm_hour
    # Not while they're using the PC: at 06:50 with the phone still charging and the watch still, they were typing
    # at the desk and the Now note said "probably asleep", so the persona told them to go back to sleep.
    if (hour >= 22 or hour < 7) and not at_pc and not ph.get("in_call") and ph.get("screen_on") is not True:
        # Health Connect only reports a night after it ends; the watch's arm movement says it now (sleep keeps the
        # wrist under ~15 mg). ponytail: a threshold, not a sleep classifier (van Hees 2015) over the night's series.
        if ph.get("worn") and isinstance(ph.get("motion"), int) and ph["motion"] < 15:
            bits.append("probably asleep (wrist still, screen off)")
        elif ph.get("charging") and ph.get("screen_on") is False:
            bits.append("probably asleep (charging overnight, screen off)")
    if bits:
        out.append("Phone: " + "; ".join(bits) + ".")
    if isinstance(ph.get("screen_time_min"), int) and ph["screen_time_min"] >= 180:
        out.append(f"{ph['screen_time_min'] // 60} h {ph['screen_time_min'] % 60} min of phone screen time today.")
    if notes := ph.get("notifications"):
        out.append("Recent phone notifications: " + "; ".join(f"{n['app']}: {n['title']}" for n in notes[-3:]) + ".")
    return out


# --- the slower senses: each refreshed on its own clock, into an attribute of core ---------------------------------
async def _agenda(core):
    from datetime import datetime, timedelta

    from ah.agent.calendar import local_iso
    cal = getattr(core, "calendar", None)
    if cal and cal.connected():  # the next 36 h
        start = datetime.now().astimezone()
        core.agenda = await cal.list_events(local_iso(start), local_iso(start + timedelta(hours=36)))
        return f"{len(core.agenda)} events in the next 36 h"


async def _new_events(core):
    """Watches every connected Google account for events created since the last look (any future date)."""
    from datetime import datetime, timezone

    cal = getattr(core, "calendar", None)
    if not (cal and cal.connected()):
        return None
    now = datetime.now(timezone.utc)
    since = getattr(core, "events_checked", None) or now  # the first look sets the mark: no flood of old events
    core.events_checked = now
    if since == now:
        return f"watching {len(cal.accounts())} accounts"
    fresh = await cal.created_since(since)
    core.new_events = [(time.time(), e) for e in fresh] + [
        x for x in getattr(core, "new_events", []) if time.time() - x[0] < 86400]
    return f"watching {len(cal.accounts())} accounts, {len(core.new_events)} new events today"


async def _weather(core):
    from ah.agent import phone, weather
    if allowed(core.cfg, "weather") and (loc := weather.where(core.cfg, phone.load())):
        core.weather = weather.analyze(await weather.fetch(*loc))
        return f"{len(core.weather.get('alerts', []))} alerts"


async def _travel(core):
    from ah.agent import phone, senses
    s = phone.load()
    here = (round(s["lat"], 3), round(s["lon"], 3)) if isinstance(s.get("lat"), (int, float)) else None
    if allowed(core.cfg, "travel") and getattr(core, "agenda", None):
        core.travel = await senses.travel(core.agenda, here, time.time())
        return f"{core.travel['minutes']} min to {core.travel['title']}" if core.travel else "no event with a place"


async def _mail(core):
    from ah.agent import senses
    cal = getattr(core, "calendar", None)
    if allowed(core.cfg, "email") and cal and cal.connected() and core.cfg.calendar.provider == "google":
        core.mail = await senses.important_mail(cal)
        from ah.agent import graph
        graph.init(core.agent.db)
        for m in core.mail:  # who writes to them: the counterpart only, for relationship cadence
            graph.touch(core.agent.db, re.sub(r"\s*<[^>]*>", "", m.get("from", "")).strip('" '), "email")
        return f"{len(core.mail)} unread"


async def _anime(core):
    from ah import config
    from ah.agent import senses
    if allowed(core.cfg, "anime") and config.secret("ANILIST_TOKEN"):
        core.watching = await senses.watching()
        core.new_episodes = await senses.aired()
        return f"{len(core.watching)} airing on their list, {len(core.new_episodes)} new episodes in 24 h"


async def _pc(core):
    from ah.agent import senses
    if allowed(core.cfg, "pc_health"):
        from ah.agent import learn

        core.pc = await asyncio.to_thread(senses.pc_health)
        hist = core.__dict__.setdefault("gpu_hist", [])  # a day of readings at one per refresh
        if (g := core.pc.get("gpu_c")) is not None:
            core.pc["gpu_unusual"] = g >= 75 and learn.robust_z(hist, g) >= learn.UNUSUAL_Z  # hot *for this PC*
            hist[:] = (hist + [g])[-288:]
        from ah.agent import insights
        insights.record_disks(core.pc.get("free", {}), time.time())  # for the disk-full forecast
        hot = (core.pc.get("gpu_c") or 0) >= 85  # not the temperature itself: it'd log a change every refresh
        return f"{len(core.pc['low_disks'])} disks low, GPU {'hot' if hot else 'ok'}"


async def _money(core):
    from ah import config
    from ah.agent import money
    m = core.cfg.money
    if allowed(core.cfg, "money") and m.item_ids and config.secret("PLUGGY_CLIENT_ID"):
        core.money = money.summarize(await money.fetch(m.item_ids), m.big_purchase)
        return f"{len(core.money['accounts'])} accounts"


async def _friends(core):
    from ah import config
    from ah.agent import steam
    if allowed(core.cfg, "steam") and core.cfg.steam.steam_id and config.secret("STEAM_API_KEY"):
        core.friends = await steam.friends(core.cfg.steam.steam_id)
        return f"{len(core.friends)} friends online"


async def _wishlist(core):
    from ah.agent import steam
    st = core.cfg.steam
    if allowed(core.cfg, "steam") and st.steam_id:
        core.sales = [x for x in await steam.wishlist_sales(st.steam_id, st.country) if x["discount"] >= st.min_discount]
        return f"{len(core.sales)} on sale"


async def _tunnel(core):
    """The public address really reaches the hub port. 2026-10-25: public_port 6421 (meant 4621) and every webhook
    and phone ping got Cloudflare's 502, with nothing in Settings saying so."""
    from urllib.parse import urlsplit

    import aiohttp
    hub = core.cfg.hub
    if not (hub.public_url and hub.public_port):
        return None
    u = urlsplit(hub.public_url)
    try:
        async with aiohttp.ClientSession() as s, s.get(f"{u.scheme}://{u.netloc}/phone",
                                                       timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status in (502, 503, 504, 530):  # Cloudflare: the tunnel is up, nothing answers behind it
                raise RuntimeError(f"the tunnel answers {r.status}: it doesn't reach the hub on port {hub.public_port}; "
                                   "the tunnel's service URL and hub.public_port must match")
    except (TimeoutError, aiohttp.ClientConnectorError) as e:
        # 2026-11-05: Vivo stopped routing to the Cloudflare IPs of the hostname (even /cdn-cgi/trace hung) while the
        # tunnel itself stayed connected; "TimeoutError:" told nobody anything
        raise RuntimeError(f"{u.netloc} doesn't answer from this network ({type(e).__name__}): the tunnel may be fine "
                           "and the internet provider not routing to Cloudflare's address for it; the phone on mobile "
                           "data, or Cloudflare WARP, gets around it") from e
    return f"reaches the hub (port {hub.public_port})"


async def _feeds(core):
    from ah.agent import feeds
    return await feeds.fetch_feeds(core)


REFRESH = [(_feeds, 3600), (_agenda, 600), (_new_events, 300), (_weather, 1800), (_travel, 300), (_mail, 600), (_anime, 1800), (_pc, 300),
           (_money, 7200), (_friends, 300), (_wishlist, 21600), (_tunnel, 900)]  # Pluggy data only updates daily


async def refresh(core, fn) -> None:
    """One sense, its outcome kept for Settings (core.sense_status): what it found, or why it failed."""
    from ah import flow

    status = core.__dict__.setdefault("sense_status", {})
    try:
        if said := await fn(core):
            before = status.get(fn.__name__.lstrip("_"), {})
            (logger.info if before.get("said") != said else logger.debug)("sense {}: {}", fn.__name__.lstrip("_"), said)
            status[fn.__name__.lstrip("_")] = {"ok": True, "said": said, "at": time.time()}
            flow.emit(f"sense:{fn.__name__.lstrip('_')}", "context", said)
    except Exception as e:
        # aiohttp puts the request URL in its errors, and a URL can carry an API key (?key=...): never shown
        said = re.sub(r"\?\S*", "", f"{getattr(e, 'status', '') or type(e).__name__}: {getattr(e, 'message', '') or e}")
        before = status.get(fn.__name__.lstrip("_"), {})
        if before.get("ok", True):  # once per failure streak, not every refresh
            logger.warning("sense {}: {}", fn.__name__, said)
        status[fn.__name__.lstrip("_")] = {"ok": False, "said": said[:200], "at": time.time(),
                                           "fails": before.get("fails", 0) + 1}  # the doctor acts on streaks
        flow.emit(f"sense:{fn.__name__.lstrip('_')}", "context", said, ok=False)


async def watch(core) -> None:
    """Samples every SAMPLE_S and logs what changed; refreshes the slower senses on their clocks; prunes past
    privacy.event_retention_days once a day. One failing sense never stops the others."""
    db = core.agent.db  # the events table is created with agent.db's schema (core.py)
    pruned, due = 0.0, {fn: 0.0 for fn, _ in REFRESH}
    while True:
        try:
            changed = [(k, v) for k, v in sample(core).items() if record(db, k, v)]
            from ah import flow
            from ah.agent import phone

            record_night(db, phone.state(core.cfg))
            for kind, value in changed:
                logger.debug("event {} = {}", kind, value)
                if kind.startswith("friend:"):  # asked for: straight to them, not weighed by initiative
                    await friend_alert(core, kind[7:], value)
                    continue
                flow.emit(f"signal:{kind}", "initiative", f"{kind}: {value}")
            changed = [(k, v) for k, v in changed if not k.startswith("friend:")]
            if changed and getattr(core, "initiative", None):
                core.initiative.nudge(changed)  # something happened: maybe worth acting on
        except Exception as e:
            logger.debug("context watch: {}", e)
        for fn, every in REFRESH:
            if time.time() >= due[fn]:
                due[fn] = time.time() + every
                await refresh(core, fn)
        try:  # every number the senses now know, over time (series.py): at most every 15 min per metric
            from ah.agent import series
            series.record(db, series.snapshot(core))
        except Exception as e:
            logger.debug("series: {}", e)
        if time.time() - pruned > 86400:
            keep = core.cfg.privacy.event_retention_days * 86400
            db.execute("DELETE FROM events WHERE ts < ?", (time.time() - keep,))
            pruned = time.time()
        before = time.time()
        await asyncio.sleep(SAMPLE_S)
        slept_through(db, before, time.time())


def slept_through(db, before: float, after: float) -> bool:
    """A 30 s sleep that took much longer: Windows suspended (ah-core froze with it). Nothing was sampled meanwhile,
    so "at the PC" ran on from the evening: on waking, the Now note said they'd been at the PC all night ("since
    23:10, 8 h") and the persona told them to go to bed. The gap is logged as away, from when it began; the next
    sample logs them back at the PC, now."""
    if after - before < SAMPLE_S + SUSPEND_S:
        return False
    record(db, "pc", "away", now=before)
    logger.info("context: the PC was asleep for {:.0f} min", (after - before) / 60)
    return True
