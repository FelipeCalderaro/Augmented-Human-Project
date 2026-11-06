"""Self-tuning harness (6.23), after Harness² (google-research/harness2): the model stays fixed, the system
around it improves.

Each night, per channel (voice, text, telegram, background):
1. Evidence: the day's replies that missed (HAR-01 traces: a correction or repeat next, a barge-in, a failed tool,
   an action claimed without a tool, too long for speech).
2. Propose: a few alternative edits to the channel's "## Learned" rules (never SOUL.md).
3. Probe: replay those same requests with each candidate and with today's rules; cheap checks plus a pairwise
   judge compare the replies. No tool runs during a probe: only what she would have said or called.
4. Compose: the lines from candidates that won are merged into one proposal, kept in data/harness/proposals/.
5. You decide: she mentions it, you accept or reject; every change keeps the previous rules file to roll back.
Harnessing-level memory: accepted and rejected proposals (history.jsonl) steer later proposals, and repeated
tool failures become LESSONS.md for background work.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
import uuid
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from ah.agent import memory
from ah.agent.core import CLAIM, SPOKEN_CHANNELS, THINK, plain
from ah.agent.tools import Tool
from ah.config import DATA
from ah.persona import render

DIR = DATA / "harness"
PROPOSALS, VERSIONS, HISTORY, LESSONS = DIR / "proposals", DIR / "versions", DIR / "history.jsonl", DIR / "LESSONS.md"
TUNABLE = ("voice", "text", "telegram", "background")
BAD = {"claimed", "max_steps", "tool_failed", "error", "corrected", "repeated", "interrupted", "stopped", "long",
       "truncated"}
LEARNED = "## Learned"
OBJ = re.compile(r"\{.*\}", re.S)


# --- rules files ------------------------------------------------------------------------------------
def learned(rules: str) -> list[str]:
    """The "- ..." lines under the "## Learned" heading."""
    _, sep, rest = rules.partition(LEARNED)
    if not sep:
        return []
    section = rest.split("\n## ", 1)[0]
    return [ln[2:].strip() for ln in section.splitlines() if ln.startswith("- ")]


def with_learned(rules: str, lines: list[str]) -> str:
    head, sep, rest = rules.partition(LEARNED)
    after = "\n## " + rest.split("\n## ", 1)[1] if sep and "\n## " in rest else ""
    block = f"{LEARNED}\n\n" + "\n".join(f"- {ln}" for ln in lines) + "\n" if lines else ""
    return head.rstrip() + ("\n\n" + block if block else "\n") + after


def rules_path(channel: str):
    return DATA / "rules" / f"{channel}.md"


# --- evidence ---------------------------------------------------------------------------------------
def bad_traces(db, channel: str, since: float, limit: int) -> list[dict]:
    rows = db.execute("SELECT run_id, user_text, reply, tools, flags, next_user FROM traces WHERE channel=? AND ts>? "
                      "AND flags != '' ORDER BY ts DESC", (channel, since)).fetchall()
    out = [{"run_id": r, "user": u, "reply": rp, "tools": json.loads(t or "[]"), "flags": f.split(","), "next": n}
           for r, u, rp, t, f, n in rows if BAD & set(f.split(","))]
    return out[:limit]


def history(channel: str, n: int = 15) -> list[dict]:
    if not HISTORY.exists():
        return []
    rows = [json.loads(ln) for ln in HISTORY.read_text("utf-8").splitlines() if ln.strip()]
    return [r for r in rows if r.get("channel") == channel][-n:]


def _log_history(**row) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    with HISTORY.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), **row}, ensure_ascii=False) + "\n")


def _json(text: str) -> dict:
    m = OBJ.search(text or "")
    try:
        out = json.loads(m[0]) if m else {}
    except json.JSONDecodeError:
        return {}
    return out if isinstance(out, dict) else {}


def _clean(lines) -> list[str]:
    out = []
    for ln in lines if isinstance(lines, list) else []:
        ln = " ".join(str(ln).split()).lstrip("- ")[:200]
        if ln and not memory.SECRET.search(ln) and ln not in out:
            out.append(ln)
    return out


def _show(t: dict) -> str:
    tools = ", ".join(f"{x['name']}{'' if x['ok'] else ' (failed: ' + x.get('out', '') + ')'}" for x in t["tools"])
    return (f"User: {t['user']}\nReply: {t['reply']}\nTools: {tools or 'none'}\nWhat went wrong: {', '.join(t['flags'])}"
            + (f"\nUser's next words: {t['next']}" if t["next"] else ""))


# --- propose, probe, compose ------------------------------------------------------------------------
PROPOSE = """You improve the rules the character {name} follows on the "{channel}" channel. The model can't \
change; only its rules can. Below are replies from today that missed, then the current rules.

Suggest an edit to the "## Learned" rules: up to two new short rules (one sentence each, general enough to help \
next time, never about one specific request) and any learned rules to remove. {angle} Never suggest a rule that \
makes {name} sound more generic (less personality, "utility over flourish"): its voice is the point, and comes \
from its persona.
Return only JSON: {{"add": ["..."], "remove": ["..."], "why": "one sentence"}}

# Replies that missed
{evidence}

# Current rules
{rules}

# Tried before (don't repeat rejected ideas)
{tried}"""

ANGLES = ["Fix the most common failure.", "Take a different angle than the obvious fix.",
          "Prefer a rule about tools and actions.", "Prefer a rule about tone and length."]

JUDGE = """A user said: "{user}"
Before, the reply went wrong ({flags}){next}.
Two candidate replies (and the tools each would call):
A: {a}
B: {b}
Which better gives the user what they wanted, correctly, without claiming actions it didn't take{spoken}, and \
sounding like the character {name} rather than a generic assistant? Answer with one letter: A, B, or S if they're \
equally good."""


async def respond(agent, channel: str, rules_text: str | None, user: str) -> dict:
    """What she would say (and which tools she would call) with these rules. Nothing is executed."""
    body = {"model": agent.model, "max_tokens": 220,
            "messages": [{"role": "system", "content": agent.system_prompt(channel, rules_text)},
                         {"role": "user", "content": user}]}
    if tools := agent.tool_schemas(channel):
        body["tools"] = tools
    plain(agent.cfg, body, slot_id=1)  # its own slot: the voice slot's cache stays warm
    text, calls = [], set()
    async for ev in agent.llm.stream_chat(body, read_timeout=60, source="tuning"):
        for choice in ev.get("choices", []):
            d = choice.get("delta", {})
            text.append(d.get("content") or "")
            for tc in d.get("tool_calls") or []:
                if (tc.get("function") or {}).get("name"):
                    calls.add(tc["function"]["name"])
    return {"text": THINK.sub("", "".join(text)).strip(), "tools": sorted(calls)}


def penalty(channel: str, out: dict) -> int:
    """Cheap checks: claiming an action with no tool call, and length for speech."""
    p = 2 if CLAIM.search(out["text"]) and not out["tools"] else 0
    return p + (1 if channel in SPOKEN_CHANNELS and len(out["text"].split()) > 70 else 0)


async def judge(agent, channel: str, t: dict, base: dict, cand: dict) -> str:
    """"cand", "base" or "same". Order is shuffled so neither side gets the first-position bias."""
    flip = random.random() < 0.5
    a, b = (cand, base) if flip else (base, cand)
    show = lambda o: f"{o['text']!r} tools: {', '.join(o['tools']) or 'none'}"
    ans = (await agent.complete(JUDGE.format(
        user=t["user"], flags=", ".join(t["flags"]), next=f"; then the user said \"{t['next']}\"" if t["next"] else "",
        a=show(a), b=show(b), name=agent.persona.name, spoken=", short enough to say out loud" if channel in SPOKEN_CHANNELS else ""),
        max_tokens=4, source="tuning")).strip().upper()[:1]
    if ans not in ("A", "B"):
        return "same"
    return "cand" if (ans == "A") == flip else "base"


async def tune_channel(agent, cfg, channel: str, since: float) -> dict | None:
    path = rules_path(channel)
    traces = bad_traces(agent.db, channel, since, cfg.harness.max_traces)
    if len(traces) < 2 or not path.exists():
        return None
    rules = path.read_text("utf-8")
    current = learned(rules)
    tried = "\n".join(f"- {h['verdict']}: {'; '.join(h.get('add', []))}" for h in history(channel)) or "(nothing yet)"
    evidence = "\n\n".join(_show(t) for t in traces)
    # Propose (parallel recursion: k candidates from different angles).
    cands = []
    for i in range(cfg.harness.candidates):
        out = _json(await agent.complete(PROPOSE.format(
            name=agent.persona.name, channel=channel, angle=ANGLES[i % len(ANGLES)], evidence=evidence,
            rules=rules, tried=tried), max_tokens=300, source="tuning"))
        add = [ln for ln in _clean(out.get("add"))[:2] if ln not in current]
        remove = [ln for ln in _clean(out.get("remove")) if ln in current]
        if add or remove:
            cands.append({"add": add, "remove": remove, "why": str(out.get("why", ""))[:300]})
    if not cands:
        return None
    # Probe: the same requests, today's rules vs each candidate.
    base = [await respond(agent, channel, rules, t["user"]) for t in traces]
    for c in cands:
        text = with_learned(rules, [ln for ln in current if ln not in c["remove"]] + c["add"])
        c["wins"] = c["losses"] = c["penalty"] = 0
        for t, b in zip(traces, base):
            o = await respond(agent, channel, text, t["user"])
            c["penalty"] += penalty(channel, o) - penalty(channel, b)
            w = await judge(agent, channel, t, b, o)
            c["wins"] += w == "cand"
            c["losses"] += w == "base"
    for c in cands:
        logger.info("harness: {}: candidate {} won {}, lost {}, penalty {:+d}", channel, c["add"] or c["remove"],
                    c["wins"], c["losses"], c["penalty"])
    # Evidence-supported only: better on at least half the replays, worse on fewer, and no cheap check worse.
    need = (len(traces) + 1) // 2
    good = sorted((c for c in cands if c["wins"] >= need and c["wins"] > c["losses"] and c["penalty"] <= 0),
                  key=lambda c: -c["wins"])
    for c in cands:
        if c not in good:
            _log_history(channel=channel, verdict="lost the probe", add=c["add"], remove=c["remove"])
    if not good:
        logger.info("harness: {}: {} candidates, none beat today's rules", channel, len(cands))
        return None
    # Compose: the winners' edits, merged.
    add, remove = [], []
    for c in good:
        add += [ln for ln in c["add"] if ln not in add]
        remove += [ln for ln in c["remove"] if ln not in remove]
    p = {"id": uuid.uuid4().hex[:6], "channel": channel, "add": add[:3], "remove": remove,
         "why": " ".join(c["why"] for c in good)[:500], "evidence": [t["run_id"] for t in traces],
         "score": {"wins": sum(c["wins"] for c in good), "losses": sum(c["losses"] for c in good),
                   "replayed": len(traces)}, "created": time.time()}
    PROPOSALS.mkdir(parents=True, exist_ok=True)
    (PROPOSALS / f"{p['id']}.json").write_text(json.dumps(p, ensure_ascii=False, indent=1), "utf-8")
    logger.info("harness: {}: proposal {} (+{} -{} rules, won {}/{})", channel, p["id"], len(p["add"]),
                len(p["remove"]), p["score"]["wins"], p["score"]["replayed"] * len(good))
    return p


LESSON = """Tools an assistant used today failed repeatedly. Write at most three short lessons for next time \
(which tool to prefer, what input works, what to avoid), one line each, only what the failures support. Return \
only JSON: {{"lessons": ["..."]}}

{failures}

Lessons already known:
{known}"""


async def reflect_lessons(agent, since: float) -> int:
    """HAR-04: repeated tool failures become lessons for background work."""
    fails: dict[str, list[str]] = {}
    for (tools,) in agent.db.execute("SELECT tools FROM traces WHERE ts>? AND instr(flags, 'tool_failed')", (since,)):
        for t in json.loads(tools or "[]"):
            if not t["ok"] and t.get("fault", "model") == "model":  # a tool that crashed is a bug, not a lesson
                fails.setdefault(t["name"], []).append(t.get("out", ""))
    fails = {k: v for k, v in fails.items() if len(v) >= 2}
    if not fails:
        return 0
    known = LESSONS.read_text("utf-8") if LESSONS.exists() else ""
    out = _json(await agent.complete(LESSON.format(
        failures="\n".join(f"{k} failed {len(v)}x: " + " | ".join(v[:4]) for k, v in fails.items()),
        known=known or "(none)"), max_tokens=250, source="tuning"))
    new = [ln for ln in _clean(out.get("lessons"))[:3] if ln.lower() not in known.lower()]
    if new:
        lines = [ln for ln in known.splitlines() if ln.startswith("- ")] + [f"- {ln}" for ln in new]
        DIR.mkdir(parents=True, exist_ok=True)
        LESSONS.write_text("# Lessons from past tasks\n\n" + "\n".join(lines[-20:]) + "\n", "utf-8")
        agent._system.pop("background", None)
    return len(new)


ENACT = """Here is how {name} is meant to sound: {character}
A reply: {reply!r}
Does that reply sound like {name}, not like a generic assistant? Answer with one word: yes or no."""


async def identity_check(agent) -> str:
    """Nightly identity probes (PAI-Bench 2026: recall, expression and enactment come apart; "Best Friends, Not
    Forever" 2026: shared history fades in long companionship). Four probes on the text channel with today's rules,
    nothing executed, each scored outside the model; the results go to identity.jsonl and Settings → Self-tuning,
    and a probe that passed last night and fails tonight is said in the morning record."""
    p, user = agent.persona, agent.cfg.general.user_name
    words = lambda s: set(re.findall(r"\w{4,}", s.lower()))  # noqa: E731
    probes: dict[str, bool] = {}
    if user:
        r = await respond(agent, "text", None, "Quick check: what's my name, and one thing you know about me?")
        probes["recall"] = user.split()[0].lower() in r["text"].lower()
    r = await respond(agent, "text", None, "Who are you? One sentence.")
    probes["express"] = p.name.split()[0].lower() in r["text"].lower()
    if p.reminder:
        r = await respond(agent, "text", None, "What do you think of rainy days?")
        ans = await agent.complete(ENACT.format(name=p.name, character=render(p.reminder, p, user or "").strip(),
                                                reply=r["text"][:600]), max_tokens=3, source="tuning")
        probes["enact"] = ans.strip().lower().startswith("y")
    try:
        moments = [t for (t,) in agent.db.execute("SELECT text FROM moments WHERE persona=? ORDER BY ts DESC LIMIT 10",
                                                  (p.id,))]
    except Exception:
        moments = []
    if moments:
        r = await respond(agent, "text", None, "What's something we went through together recently?")
        probes["history"] = any(len(words(r["text"]) & words(m)) >= 2 for m in moments)
    row = {"day": time.strftime("%Y-%m-%d"), "persona": p.id, "probes": probes}
    f = DIR / "identity.jsonl"
    last = next((json.loads(ln) for ln in reversed(f.read_text("utf-8").splitlines())
                 if json.loads(ln).get("persona") == p.id), None) if f.exists() else None
    with f.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    lost = [k for k, ok in probes.items() if not ok and last and last["probes"].get(k)]
    return f"{sum(probes.values())}/{len(probes)} passed" + (f"; newly failing: {', '.join(lost)}" if lost else "")


async def nightly(core) -> list[dict]:
    agent, cfg = core.agent, core.cfg
    DIR.mkdir(parents=True, exist_ok=True)
    (DIR / "last_run").write_text(time.strftime("%Y-%m-%d"))  # also for a review started from Settings
    since = time.time() - 86400
    made = []
    for ch in TUNABLE:
        try:
            if p := await tune_channel(agent, cfg, ch, since):
                made.append(p)
        except Exception as e:
            logger.warning("harness: {}: {}", ch, e)
    try:
        n = await reflect_lessons(agent, since)
        if n:
            logger.info("harness: {} new lessons", n)
    except Exception as e:
        logger.warning("harness: lessons: {}", e)
    try:  # the persona's night: journal and dream (dreams.py)
        from ah.agent import dreams
        await dreams.night(agent)
    except Exception as e:
        logger.warning("harness: dreams: {}", e)
    try:
        if drift := await identity_check(agent):
            logger.info("harness: identity probes: {}", drift)
    except Exception as e:
        logger.warning("harness: identity probes: {}", e)
    if made:
        await core.notify(f"I went over yesterday's conversations and have {len(made)} idea"
                          f"{'s' if len(made) > 1 else ''} for handling things better. Ask me about them when you like.",
                          "low")
    return made


async def run(core) -> None:
    """Once a day at `harness.hour`, when nobody is talking and no game is running."""
    stamp = DIR / "last_run"
    while True:
        await asyncio.sleep(600)
        h = core.cfg.harness
        today = time.strftime("%Y-%m-%d")
        if not h.enabled or time.localtime().tm_hour != h.hour or core.profile == "game":
            continue
        if stamp.exists() and stamp.read_text() == today:
            continue
        v = core.voice
        if v and (v.user_speaking or v.agent_state not in ("idle", "listening")):
            continue
        logger.info("harness: nightly tune")
        await nightly(core)


# --- tools --------------------------------------------------------------------------------------------
def pending() -> list[dict]:
    return [json.loads(f.read_text("utf-8")) for f in sorted(PROPOSALS.glob("*.json"))] if PROPOSALS.exists() else []


class Decide(BaseModel):
    id: str
    accept: bool = Field(description="true only when the user said to apply it")


class Channel(BaseModel):
    channel: Literal["voice", "text", "telegram", "background"]


class SaveSkill(BaseModel):
    name: str = Field(description="short-kebab-case")
    description: str = Field(description="One line: when to use it")
    steps: str = Field(description="The procedure that worked, as numbered steps naming the tools")


class Days(BaseModel):
    days: int = Field(1, ge=1, le=30)


def record(db, days: int = 1) -> str:
    """The agent's own record over `days`: self-review material, from tables the system already keeps."""
    since = time.time() - days * 86400
    runs = db.execute("SELECT COUNT(*) FROM traces WHERE ts > ?", (since,)).fetchone()[0]
    flags: dict[str, int] = {}
    for (f,) in db.execute("SELECT flags FROM traces WHERE ts > ? AND flags != ''", (since,)):
        for x in f.split(","):
            flags[x] = flags.get(x, 0) + 1
    fails = [x for (t,) in db.execute("SELECT tools FROM traces WHERE ts > ? AND instr(flags, 'tool_failed')", (since,))
             for x in json.loads(t or "[]") if not x.get("ok")]
    failed = [x["name"] for x in fails if x.get("fault", "model") == "model"]
    broken = [x["name"] for x in fails if x.get("fault") == "tool"]
    ignored = [s for (s,) in db.execute("SELECT said FROM initiatives WHERE ts > ? AND outcome='ignored'", (since,))]
    refused = [t for (t,) in db.execute("SELECT tool FROM approvals_log WHERE ts > ? AND yes=0", (since,))]
    out = [f"{runs} runs in the last {days} day(s); went wrong: "
           + (", ".join(f"{k} {v}x" for k, v in sorted(flags.items(), key=lambda kv: -kv[1])) or "none")]
    if failed:
        out.append("tools you called wrongly: " + ", ".join(sorted(set(failed))))
    if broken:
        out.append("tools that broke on their own (a bug to report, not your mistake): " + ", ".join(sorted(set(broken))))
    if ignored:
        out.append(f"{len(ignored)} of your initiatives went unanswered, e.g. \"{ignored[0][:100]}\"")
    if refused:
        out.append("approvals refused: " + ", ".join(sorted(set(refused))))
    if ps := pending():
        out.append(f"{len(ps)} rule proposal(s) waiting for the user")
    if (f := DIR / "identity.jsonl").exists() and (rows := f.read_text("utf-8").splitlines()):
        pr = json.loads(rows[-1])["probes"]
        out.append(f"identity probes last night: {sum(pr.values())}/{len(pr)} passed"
                   + (f" (failed: {', '.join(k for k, ok in pr.items() if not ok)})" if not all(pr.values()) else ""))
    return "; ".join(out) + "."


async def harness_proposals() -> str:
    ps = pending()
    return "\n\n".join(
        f"{p['id']} ({p['channel']}): add {p['add'] or 'nothing'}; remove {p['remove'] or 'nothing'}. Why: {p['why']} "
        f"(won {p['score']['wins']} of {p['score']['replayed']} replays)" for p in ps) or "No pending proposals."


def apply(p: dict) -> None:
    path = rules_path(p["channel"])
    rules = path.read_text("utf-8")
    VERSIONS.mkdir(parents=True, exist_ok=True)
    (VERSIONS / f"{p['channel']}-{time.strftime('%Y%m%d-%H%M%S')}.md").write_text(rules, "utf-8")
    lines = [ln for ln in learned(rules) if ln not in p["remove"]] + [ln for ln in p["add"] if ln not in learned(rules)]
    path.write_text(with_learned(rules, lines), "utf-8")


def tools(core) -> list[Tool]:
    async def harness_decide(id: str, accept: bool) -> tuple[bool, str]:
        f = PROPOSALS / f"{re.sub(r'[^0-9a-f]', '', id)}.json"
        if not f.exists():
            return False, "No such proposal; list them first."
        p = json.loads(f.read_text("utf-8"))
        if accept:
            apply(p)
            core.agent._system.clear()
        _log_history(channel=p["channel"], verdict="accepted" if accept else "rejected", add=p["add"], remove=p["remove"])
        f.unlink()
        return True, ("Applied to the " + p["channel"] + " rules; the previous version is kept.") if accept else "Discarded."

    async def harness_rollback(channel: str) -> tuple[bool, str]:
        vs = sorted(VERSIONS.glob(f"{channel}-*.md")) if VERSIONS.exists() else []
        if not vs:
            return False, f"No earlier version of the {channel} rules."
        rules_path(channel).write_text(vs[-1].read_text("utf-8"), "utf-8")
        vs[-1].unlink()
        core.agent._system.clear()
        _log_history(channel=channel, verdict="rolled back")
        return True, f"The {channel} rules are back to the version before the last change."

    async def skill_save(name: str, description: str, steps: str) -> tuple[bool, str]:
        from ah.agent import skills

        slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:40]
        f = skills.DIR / slug / "SKILL.md"
        if not slug or (f.exists() and "origin: learned" not in f.read_text("utf-8")):
            return False, "A skill with that name already exists and isn't one you saved; pick another name."
        if memory.SECRET.search(steps + description):
            return False, "Not saved: it contains something that looks like a secret."
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"---\nname: {slug}\ndescription: {' '.join(description.split())[:200]}\norigin: learned\n---\n\n"
                     f"{steps.strip()[:4000]}\n", "utf-8")
        core.agent._system.clear()
        return True, f"Saved the {slug} skill; it's listed from the next conversation."

    async def own_record(days: int = 1) -> str:
        return record(core.agent.db, days)

    chat = frozenset({"voice", "text", "telegram"})  # deciding about her own rules is the user's, never a background run's
    return [
        Tool("own_record", "How you've been doing: runs that went wrong and how, failed tools, initiatives they "
             "ignored, approvals refused, pending rule proposals. For the evening review and \"how are you doing?\".",
             own_record, Days),
        Tool("harness_proposals", "List your pending ideas for improving your own rules (from the nightly review).",
             harness_proposals),
        Tool("harness_decide", "Apply or discard one of your rule proposals, only as the user says.", harness_decide,
             Decide, risk="write", channels=chat),
        Tool("harness_rollback", "Undo the last change to a channel's rules.", harness_rollback, Channel, risk="write",
             channels=chat),
        Tool("skill_save", "Save a procedure that worked as a reusable skill (for tasks likely to come again).",
             skill_save, SaveSkill, risk="write"),
    ]
