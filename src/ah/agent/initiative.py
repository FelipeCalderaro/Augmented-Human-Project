"""The initiative loop (Jarvis step 3): the agent decides on its own whether something is worth bringing up.

Every autonomy.check_every_min, and whenever the context watcher logs a change, it collects concrete triggers (you
arrived somewhere, a game ended, you woke up, a calendar event is near, a follow-up is due, a workout finished),
passes a cheap gate with no model in it (enabled, not paused, not quiet hours, cooldown, daily cap, not mid
conversation, not while gaming unless it's urgent), and only then asks the model once, with the user's goals in
view: DO: <task> (work on it in the background, then tell them; write tools still ask first), something worth
saying, or NONE.

Learning from outcomes: whatever it says is logged; if the user answers within 15 minutes it landed, otherwise it
was ignored. A kind of trigger ignored 3 of its last 4 times in a week is dropped until it lands again.
"""
from __future__ import annotations

import asyncio
import json
import time

from loguru import logger

from ah.config import DATA

PAUSE = DATA / "autonomy.json"
ANSWER_WINDOW_S = 15 * 60
URGENT_MIN = 15  # a calendar event this close goes through cooldown and the game profile
def spoken(text: str) -> str:
    """The model's answer → "DO: task", the words to say, or "" (nothing). Only a DO: or SAY: answer counts: Mistral
    answered with its deliberation ("The user has already been reminded ... it would be noise to ...") and that was
    read out loud at the PC."""
    t = text.strip().strip('"').strip()
    head = t[:4].upper()
    if head.startswith("DO:"):
        return "DO: " + t[3:].strip()
    if head.startswith("SAY:"):
        return t[4:].strip().strip('"')
    if t and not t.upper().startswith("NONE"):
        logger.info("initiative: answer without DO:/SAY: taken as nothing: {}", t[:160])
    return ""


SPOKE = "said != '' AND said NOT LIKE 'DO:%'"  # it interrupted them; DO: is background work (its own daily cap)


def paused(now: float | None = None) -> bool:
    """`autonomy pause`: no initiatives and no auto-approved actions until it ends or is resumed."""
    try:
        return json.loads(PAUSE.read_text("utf-8")).get("until", 0) > (now or time.time())
    except (OSError, ValueError):
        return False


def set_pause(minutes: int) -> None:
    PAUSE.write_text(json.dumps({"until": time.time() + minutes * 60 if minutes else 0}), "utf-8")


class Initiative:
    def __init__(self, core):
        self.core = core
        self.pending: list[tuple[str, str]] = []
        self.event = asyncio.Event()
        self.mentioned: set[str] = set()  # calendar ids, loops, workouts already brought up
        self.urgent = False  # set by triggers(): something can't wait (a calendar event within URGENT_MIN)
        self.rounds: list[tuple[float, str]] = []  # (when, how each round ended) for Settings → Awareness
        self.held: list[tuple[float, str, list[str]]] = []  # (when, why, what): held back by the gate, for Brain

    def nudge(self, changed: list[tuple[str, str]]) -> None:
        """The context watcher logged changes: consider them now rather than at the next tick."""
        self.pending += changed
        self.event.set()

    async def run(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self.event.wait(), self.core.cfg.autonomy.check_every_min * 60)
            except TimeoutError:
                pass
            self.event.clear()
            if getattr(self.core, "llm_status", "loaded") != "loaded":  # loading or switching: "model is not loaded"
                self.rounds.append((time.time(), "model loading"))  # the changes wait for the next round
                continue
            changed, self.pending = self.pending, []
            try:
                self.rounds.append((time.time(), await self.consider(changed)))
            except Exception as e:
                logger.exception("initiative")
                self.rounds.append((time.time(), f"error: {e}"))
            self.rounds = self.rounds[-500:]

    # --- what could be worth saying --------------------------------------------------------------------------
    def triggers(self, changed: list[tuple[str, str]], now: float) -> list[tuple[str, str]]:
        """(kind, what happened) pairs. `kind` is what outcomes are learned by."""
        from datetime import datetime

        from ah.agent import memory, phone

        out, self.urgent = [], False
        before = set(self.mentioned)  # what this round marks as handled; given back if the gate holds it (consider)
        for kind, value in changed:
            if kind == "place" and value not in ("unknown",):
                out.append(("place", f"their phone is now at {value}"))
            elif kind == "game":
                out.append(("game", "they stopped playing" if value == "none" else f"they started playing {value}"))
            elif kind == "sleep" and value == "awake":
                out.append(("woke", "they just woke up"))
            elif kind == "pc" and value == "active" and self._was(kind, "away"):
                out.append(("back", "they came back to the PC"))
        for e in getattr(self.core, "agenda", []) or []:
            try:
                start = datetime.fromisoformat(str(e.get("start", ""))).astimezone().timestamp()
            except ValueError:
                continue
            mins = (start - now) / 60
            if 90 <= mins <= 180 and (key := f"prep:{e.get('id')}") not in self.mentioned:  # time to get ready
                out.append(("prep", f"in about {round(mins / 60, 1)} h: {e.get('title', 'an event')}"
                            + (f" at {e['location']}" if e.get("location") else "")
                            + ": anything to prepare or look up for it beforehand?"))
                self.mentioned.add(key)
            if 0 < mins <= 60 and (key := f"cal:{e.get('id')}") not in self.mentioned:
                out.append(("calendar", f"calendar: {e.get('title', 'an event')} starts in {round(mins)} min"
                            + (f" at {e['location']}" if e.get("location") else "")))
                self.mentioned.add(key)
                self.urgent = self.urgent or mins <= URGENT_MIN
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        w = getattr(self.core, "weather", None) or {}
        away = phone.state(self.core.cfg).get("place") not in ("home", "unknown")
        for alert in w.get("alerts", []) if now - w.get("ts", 0) < 3600 else []:
            if (key := f"weather:{day}:{alert.split(' (')[0]}") not in self.mentioned:  # each kind once a day
                out.append(("weather", f"weather: {alert}" + (" (and they're out)" if away else "")))
                self.mentioned.add(key)
                self.urgent = self.urgent or (away and "thunderstorm" in alert)  # out in a storm can't wait
        core = self.core
        if (t := getattr(core, "travel", None)) and t["leave"] - 600 <= now < t["start"] \
                and (key := f"leave:{t.get('id')}") not in self.mentioned:  # time to go, 10 min of warning
            out.append(("leave", f"time to leave for {t['title']}: about {t['minutes']} min by car, starts at "
                        f"{time.strftime('%H:%M', time.localtime(t['start']))}"))
            self.mentioned.add(key)
            self.urgent = True
        for ts, e in getattr(core, "new_events", None) or []:
            if (key := f"newev:{e['id']}") not in self.mentioned:  # someone invited them, or it was added elsewhere
                out.append(("new_event", f"a new calendar event: {e['title']} on {e['start'][:16].replace('T', ' ')}"
                            + (f" (in {e['account']})" if e.get("account") else "")))
                self.mentioned.add(key)
        for m in getattr(core, "mail", None) or []:
            if (key := f"mail:{m['id']}") not in self.mentioned:
                out.append(("email", f"new email from {m['from']}: {m['subject']} (id {m['id']}; unless it's a "
                                     "newsletter, promo or routine notice, DO: read_email it and pull out what they "
                                     "need to know or do)"))
                self.mentioned.add(key)
        for ts, ep in getattr(core, "new_episodes", None) or []:
            if (key := f"ep:{ep}") not in self.mentioned:
                out.append(("anime", ep))
                self.mentioned.add(key)
        pc = getattr(core, "pc", None) or {}
        for f in pc.get("downloaded", []):
            if (key := f"dl:{f}") not in self.mentioned:
                out.append(("download", f"a download finished: {f}"))
                self.mentioned.add(key)
        for d in pc.get("low_disks", []):
            if (key := f"disk:{day}:{d[:2]}") not in self.mentioned:
                out.append(("disk", f"disk almost full: {d}"))
                self.mentioned.add(key)
        if (pc.get("gpu_c") or 0) >= 85 and (key := f"gpu:{day}:{time.localtime(now).tm_hour}") not in self.mentioned:
            out.append(("gpu", f"the GPU is at {pc['gpu_c']}°C"))
            self.mentioned.add(key)
        m = getattr(core, "money", None) or {}
        for b in m.get("big", []):
            if (key := f"big:{b['id']}") not in self.mentioned:
                out.append(("money", f"a big purchase: {b['what']}, R$ {b['amount']:.2f} on {b['date']}"))
                self.mentioned.add(key)
        for b in m.get("bills_due", []):
            if b["days"] <= 3 and (key := f"bill:{b['card']}:{b['due']}:{day}") not in self.mentioned:  # daily till paid
                out.append(("bill", f"{b['card']} card bill of R$ {b['amount']:.2f} is due {b['due']}"))
                self.mentioned.add(key)
        for x in getattr(core, "sales", None) or []:
            if (key := f"sale:{x['appid']}:{x['discount']}") not in self.mentioned:
                out.append(("sale", f"{x['name']} from their Steam wishlist is {x['discount']}% off ({x['price']})"))
                self.mentioned.add(key)
        ph = phone.state(core.cfg)
        if isinstance(ph.get("hrv"), int) and ph.get("hrv_base") and ph["hrv"] < 0.7 * ph["hrv_base"] \
                and (key := f"stress:{day}:{time.localtime(now).tm_hour // 3}") not in self.mentioned:
            out.append(("stress", f"their heart-rate variability is well below usual ({ph['hrv']} vs "
                                  f"{round(ph['hrv_base'])} ms): maybe stressed or worn out"))
            self.mentioned.add(key)
        # The phone knew they slept 1.7 h and walked 384 steps by 17:00, and nothing came of it. Once a day each.
        hour = time.localtime(now).tm_hour
        if isinstance(ph.get("slept_h"), (int, float)) and ph["slept_h"] < 5 and str(ph.get("woke", ""))[:10] == day \
                and (key := f"rest:{day}") not in self.mentioned:
            out.append(("rest", f"they slept only {ph['slept_h']} h last night (woke {str(ph['woke'])[11:16]})"))
            self.mentioned.add(key)
        if isinstance(ph.get("steps"), int) and ph["steps"] < 2000 and hour >= 17 \
                and now - (ph.get("health_ts") or 0) < 3 * 3600 and (key := f"move:{day}") not in self.mentioned:
            out.append(("move", f"only {ph['steps']} steps so far today"))
            self.mentioned.add(key)
        if isinstance(ph.get("battery"), int) and ph["battery"] <= 15 and not ph.get("charging") \
                and (key := f"battery:{day}") not in self.mentioned:
            out.append(("battery", f"their phone battery is at {ph['battery']}% and not charging"
                        + (" (and they're out)" if away else "")))
            self.mentioned.add(key)
        for goal, due in memory.goal_deadlines():
            left = (datetime.fromisoformat(due).date() - datetime.fromtimestamp(now).date()).days  # calendar days
            if 0 <= left <= 3 and (key := f"deadline:{day}:{goal[:60]}") not in self.mentioned:  # daily, last 3 days
                out.append(("deadline", f"a goal is due {due} ({'today' if not left else f'{left} days left'}): {goal}"))
                self.mentioned.add(key)
        for loop in memory.due_loops():
            if (key := f"loop:{day}:{loop}") not in self.mentioned:
                out.append(("followup", f"a follow-up is due: {loop}"))
                self.mentioned.add(key)
        w = phone.state(self.core.cfg).get("workout")
        if isinstance(w, dict) and (key := f"workout:{w.get('end')}") not in self.mentioned:
            try:
                ended = time.mktime(time.strptime(w["end"], "%Y-%m-%d %H:%M"))
            except (KeyError, ValueError):
                ended = 0
            if 0 <= now - ended <= 30 * 60:
                out.append(("workout", f"they finished a workout: {w.get('type')}, {w.get('min')} min"))
                self.mentioned.add(key)
        out += self._situation(now, day)
        self.added = self.mentioned - before
        return [t for t in out if not self._ignored_lately(t[0], now)
                and not (t[0] == "followup" and self._handled_today(t[1], now))]

    def _situation(self, now: float, day: str) -> list[tuple[str, str]]:
        """Not one event: the whole picture. 73 checks found "nothing" all night while the user gamed at 3 AM with
        training next day; only single events woke it. Hourly while they're active, a look at everything (the
        model weighs it against their goals and what's coming, and most hours says NONE); past midnight, once."""
        from ah.agent import context

        try:
            active = context.sample(self.core)["pc"] == "active"
        except Exception:  # a core without presence (tests, early start): no review
            return []
        t = time.localtime(now)
        out = []
        if not active:
            return out
        if t.tm_hour < 5:  # the small hours: one "still up" a night, no hourly reviews
            if (key := f"late:{day}") not in self.mentioned:
                out.append(("late", f"it's {time.strftime('%H:%M', t)} and they're still up at the PC"))
                self.mentioned.add(key)
        elif (key := f"review:{day}:{t.tm_hour}") not in self.mentioned:
            out.append(("review", "a regular look at the whole picture: the time, what they're doing, what's "
                                  "coming up in the next day, and their goals"))
            self.mentioned.add(key)
        return out

    def _handled_today(self, what: str, now: float) -> bool:
        """A follow-up already considered today. `mentioned` is lost on a restart, and a follow-up's text is the
        same all day: a done one came back five times. (Arriving home twice is two events: not for those.)"""
        today = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
        return bool(self.core.agent.db.execute(
            "SELECT 1 FROM initiatives WHERE ts >= ? AND instr(trigger, ?) > 0 LIMIT 1", (today, what)).fetchone())

    def _was(self, kind: str, value: str) -> bool:
        rows = self.core.agent.db.execute("SELECT value FROM events WHERE kind=? ORDER BY id DESC LIMIT 2",
                                          (kind,)).fetchall()
        return len(rows) == 2 and rows[1][0] == value

    def _ignored_lately(self, kind: str, now: float) -> bool:
        rows = self.core.agent.db.execute(  # `trigger` is "kind,kind: what happened"
            "SELECT outcome FROM initiatives WHERE ',' || substr(trigger, 1, instr(trigger, ':') - 1) || ',' LIKE ? "
            f"AND ts > ? AND outcome IN ('answered', 'ignored') AND {SPOKE} ORDER BY ts DESC LIMIT 4",
            (f"%,{kind},%", now - 7 * 86400)).fetchall()
        return sum(o == "ignored" for (o,) in rows) >= 3

    # --- the gate: no model, cheap ------------------------------------------------------------------------------
    def blocked(self, now: float, urgent: bool, kinds: set[str] = frozenset()) -> str:
        """Why not to speak up now, or "" when it may."""
        from ah.agent.companion import quiet

        core, cfg = self.core, self.core.cfg.autonomy
        if not cfg.enabled:
            return "off"
        if paused(now):
            return "paused"
        if quiet(core.cfg.companion.quiet_hours, time.localtime(now).tm_hour):
            return "quiet hours"
        db = core.agent.db
        # Only what interrupted them counts: background work (DO:) used up all 8 by 14:00 and then nothing at all.
        last = db.execute(f"SELECT MAX(ts) FROM initiatives WHERE {SPOKE}").fetchone()[0] or 0
        if now - last < cfg.cooldown_min * 60 and not urgent:
            return "cooldown"
        if self._today(now, SPOKE) >= cfg.daily_max:
            return "daily max"
        voice = getattr(core, "voice", None)
        if voice and (voice.user_speaking or voice.window_open() or voice.agent_state not in ("idle", "listening")):
            return "in a conversation"
        from ah.agent import phone

        ph = phone.state(core.cfg, now)
        if ph.get("in_call"):  # never over a call with someone else, not even for something urgent
            return "on a phone call"
        if ph.get("dnd") and not urgent:  # urgent still gets through, like the phone's own starred contacts
            return "do not disturb"
        if getattr(core, "profile", "desk") == "game" and not urgent and "late" not in kinds:
            return "gaming"  # except "still up at 3 AM": the game is exactly what's keeping them up
        return ""

    def _today(self, now: float, where: str) -> int:
        today = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
        return self.core.agent.db.execute(f"SELECT COUNT(*) FROM initiatives WHERE {where} AND ts >= ?",
                                          (today,)).fetchone()[0]

    # --- outcomes: did it land? ---------------------------------------------------------------------------------
    def settle(self, now: float) -> None:
        """Spoken initiatives older than ANSWER_WINDOW_S: answered (the user said anything to the agent) or ignored.
        Not background work: its result comes later than the window, so it read as "ignored" and muted its kind."""
        db = self.core.agent.db
        for iid, ts in db.execute(f"SELECT id, ts FROM initiatives WHERE outcome IS NULL AND {SPOKE} AND ts < ?",
                                  (now - ANSWER_WINDOW_S,)).fetchall():
            db.execute("UPDATE initiatives SET outcome=? WHERE id=?",
                       ("answered" if self.answered(ts, ts + ANSWER_WINDOW_S) else "ignored", iid))

    async def consider(self, changed: list[tuple[str, str]], now: float | None = None) -> str:
        """One round: triggers → gate → the model's call → said (or not). Returns what happened, for logs/tests."""
        from ah.agent import context, desk

        now = now or time.time()
        self.settle(now)
        found = self.triggers(changed, now)
        if not found:
            return "nothing"
        from ah import flow

        urgent = self.urgent
        kinds_seen = ", ".join(sorted({k for k, _ in found}))
        if why := self.blocked(now, urgent, {k for k, _ in found}):
            # Held back, not handled: these come up again at the next round past the gate. An email that arrived
            # during the cooldown was marked handled and never acted on.
            self.mentioned -= getattr(self, "added", set())
            self.pending += changed
            self.held = [*self.held[-29:], (now, why, [t for _, t in found])]
            logger.debug("initiative: {} ({})", why, "; ".join(t for _, t in found))
            flow.emit("initiative", "gate", f"held back ({why}): {kinds_seen}")  # by design, not a failure
            return why
        flow.emit("initiative", "agent", f"worth saying? {kinds_seen}")
        core, user = self.core, self.core.cfg.general.user_name or "the user"
        happened = "; ".join(t for _, t in found)
        from ah.agent import memory

        goals = memory.path("goals").read_text("utf-8").strip() if memory.path("goals").exists() else ""
        text = await core.agent.one_line(
            f"You're deciding on your own what to do about what just happened, for {user}. What's going on: "
            f"{context.now_block(core, now)}\n{goals or 'No goals written down yet.'}\nWhat just happened: "
            f"{happened}.\nChoose one:\n- If you can do useful work on it for them first (read the email and pull out "
            f"what matters, look something up, compare options, prepare a draft, move one of their goals a step, "
            f"or, when what would help needs a capability you don't have, build it with build_capability, which "
            f"asks them first), "
            f"write DO: then the task, self-contained. You'll do it in the background and tell them the result; "
            f"anything that changes things for them still asks first.\n- If it's simply worth bringing up now (a "
            f"heads-up, a reminder, a caring word), write SAY: then the one or two sentences you'd say, in "
            f"character, to them.\n- If it would just be noise, write exactly: NONE\nAnswer with only one of those "
            f"three; no reasoning.",
            channel="background", max_tokens=120)
        said = spoken(text)
        kinds = ",".join(sorted({k for k, _ in found}))
        task = said[3:].strip() if said.upper().startswith("DO:") else ""
        if task and self._today(now, "said LIKE 'DO:%'") >= core.cfg.autonomy.daily_max:
            logger.info("initiative: enough background work today; not starting: {}", task)
            return "daily max (work)"
        if task:
            said = "DO: " + task  # the prefix SPOKE looks for, however the model cased it
        elif said:
            from ah.agent.core import CLAIM, STARTED

            if CLAIM.search(said) or STARTED.search(said):
                # SAY is words only, no tools: "I have deleted the newsletters from your inbox" and "I am clearing
                # temporary cache" were sent as true with nothing done (2026-10-27). Acting goes through DO:.
                logger.warning("initiative: dropped a SAY that claims an action it can't take: {}", said[:200])
                flow.emit("initiative", "gate", "dropped: claimed an action", ok=False)
                said = ""
        core.agent.db.execute("INSERT INTO initiatives(ts, trigger, said, outcome) VALUES (?,?,?,?)",
                              (now, f"{kinds}: {happened}"[:300], said,
                               "delegated" if task else None if said else "none"))
        for kind, what in found:  # raised once is enough (ALV-03), or judged noise: either way it's dealt with.
            if kind == "followup":  # It came back every day until it expired, and again after every restart.
                memory.drop_loop(what.removeprefix("a follow-up is due: "))
        if not said:
            logger.info("initiative: nothing worth saying about: {}", happened)
            flow.emit("agent", "initiative", "not worth saying")
            return "none"
        if task:  # acting, not just talking: read/prepare freely; write tools still ask (approvals, trust ledger)
            logger.info("initiative ({}): working on it: {}", kinds, task)
            flow.emit("initiative", "tools", f"{kinds}: doing it")
            await core.jobs.delegate(f"(On your own initiative, because: {happened}.) {task}", deliver="notify")
            return "doing"
        logger.info("initiative ({}): {}", kinds, said)
        flow.emit("initiative", "notify", f"{kinds} ({'urgent' if urgent else 'normal'})")
        where = await desk.notify(core, said, "high" if urgent else "normal")
        if urgent and "phone" in where and core.cfg.autonomy.call_if_unanswered_min:
            asyncio.create_task(self.escalate(said, now))
        return "told"

    def answered(self, since: float, until: float) -> bool:
        """The user said anything to the agent (voice, chat, Telegram) between the two times."""
        return bool(self.core.agent.db.execute(
            "SELECT 1 FROM messages m JOIN sessions s ON s.id = m.session_id WHERE m.role='user' AND m.ts > ? "
            "AND m.ts < ? AND s.channel IN ('voice','text','telegram') LIMIT 1", (since, until)).fetchone())

    async def escalate(self, said: str, sent: float, wait_s: float | None = None) -> str:
        """The use case for calling: something urgent went to their phone as a message (a storm while they're out,
        time to leave, an event in 15 min). Unanswered after autonomy.call_if_unanswered_min and still away from
        the PC: a Telegram call, saying the same thing. Returns what happened, for logs/tests."""
        from ah.agent import desk

        await asyncio.sleep(self.core.cfg.autonomy.call_if_unanswered_min * 60 if wait_s is None else wait_s)
        if self.answered(sent, time.time()):
            return "answered"
        if desk.presence(self.core)["at_pc"] or paused():
            return "back at the PC" if not paused() else "paused"
        from ah import flow

        flow.emit("initiative", "call", "unanswered urgent message: calling")
        ok, out = await desk.call_owner(self.core, f"Sorry to call. I messaged you and it can't wait: {said}")
        logger.info("initiative: urgent message unanswered; called: {}", out)
        self.core.agent.db.execute("INSERT INTO initiatives(ts, trigger, said, outcome) VALUES (?,?,?,?)",
                                   (time.time(), f"call: {said}"[:300], said, None if ok else "none"))
        return "called" if ok else "call failed"
