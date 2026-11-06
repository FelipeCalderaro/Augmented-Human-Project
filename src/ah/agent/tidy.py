"""Self-management: what the agent remembers stays true. Once a day (and when asked) it tidies its memory files:
follow-ups whose job is gone or whose date is long past go mechanically; then one model pass finds repeats, facts
that were only true for a day, things a later line contradicts, and finished goals and follow-ups. The model only
picks lines to delete, it never rewrites one, so it can't invent a memory; each file is backed up first, and no pass
deletes more than half a file.

The weekly memory-tidy skill used to propose changes and wait for an answer that never came (a notification isn't a
conversation), so nothing was ever applied: GOALS.md held one goal four times, USER.md one fact four times."""
from __future__ import annotations

import json
import re
import time

from loguru import logger
from pydantic import BaseModel

from ah.agent import memory
from ah.agent.tools import Tool

FILES = ("loops", "goals", "memory", "user")
# A fact or goal can go as stale only when its own words say it was time-bound. 2026-10-27: the model called "Lives
# in Brazil" and "Work starts at 09:00" "that day is over" (it copied the prompt's example) and 16 facts went.
TIMEBOUND = re.compile(r"\b(today|tonight|tomorrow|yesterday|this (?:morning|afternoon|evening|week)|right now|"
                       r"currently|at the moment|soon|about to|going to bed|has (?:already )?(?:passed|ended|concluded)|"
                       r"is over|\d{4}-\d{2}-\d{2}|done|finished|completed)\b", re.I)  # not "at 09:00": it repeats
JOB = re.compile(r"\[job (\w+)\]")
PROMPT = """Below are the lines of {name}'s long-term memory about {user}, numbered. Today is {today}. \
Return only JSON: {{"drop": [{{"n": 12, "repeats": 7}}, {{"n": 3, "why": "..."}}]}}
"n" is the line to delete. Drop a line when:
- it repeats another line, even in other words or another file: give the number of the one to keep (the most \
complete or most recent) as "repeats";
- it was only true for a day or a moment that has passed: an earlier day's schedule ("training at 20:00 today"), \
where {user} was, "going to bed", an event that's over;
- a later line contradicts or replaces it;
- it's a follow-up or goal that is finished, over, or already a scheduled job.
Keep everything else. When unsure, keep it.

# Scheduled jobs
{jobs}

# Lines
{lines}"""


def _lines(f: str) -> list[str]:
    p = memory.path(f)
    return [ln for ln in p.read_text("utf-8").splitlines() if ln.startswith("- ") and ln[2:].strip()] if p.exists() else []


def _remove(f: str, gone: set[str]) -> None:
    p = memory.path(f)
    if not gone or not p.exists():
        return
    bak = p.with_name(f"{p.name}.bak-{time.strftime('%Y-%m-%d')}")
    if not bak.exists():
        bak.write_text(p.read_text("utf-8"), "utf-8")
    p.write_text("".join(ln for ln in p.read_text("utf-8").splitlines(True) if ln.rstrip("\n") not in gone), "utf-8")
    for ln in gone:  # traceable, not rejected: a tidy-up drops duplicates and stale lines, not things the user denied
        memory.log_change("tidy", f, "", ln)


def parse(text: str) -> list[dict]:
    try:
        drop = json.loads(re.search(r"\{.*\}", text, re.S)[0]).get("drop") or []
        return [d for d in drop if isinstance(d, dict)]
    except (TypeError, ValueError, AttributeError):
        # Cut off mid-list or fenced in ```json (2026-10-27: nothing was removed): the entries it wrote still count.
        drop = [json.loads(m) for m in re.findall(r'\{\s*"n"\s*:\s*\d+[^{}]*\}', text) if _json_ok(m)]
        if not drop:
            logger.warning("tidy: no usable answer from the model: {}", text[:200])
        return drop


def _json_ok(s: str) -> bool:
    try:
        json.loads(s)
        return True
    except ValueError:
        return False


FILLER = set("a an the and or of to in on at for with is are was be has have had his her their its this that "
             "who which as by from about into de do da e".split())


def _words(s: str, user: str) -> set[str]:
    return {w for w in memory._gist(s).split() if len(w) > 1 and w not in FILLER and w != user.lower()}


def kept_in(dropped: str, kept: str, user: str, share: float = 0.6) -> bool:
    """Most of what the dropped line says is in the one kept, so nothing is lost. 2026-10-27: "watching Blue Box"
    passed as a repeat of "watching Even the Student Council…" (only "Felipe is watching" in common), and one Steam
    friends list as a repeat of another, losing three names."""
    w = _words(dropped, user)
    return bool(w) and len(w & _words(kept, user)) / len(w) >= share


def _not_yet(ln: str, today: str) -> bool:
    """Dated today or later: still ahead, whatever the model thinks ("training today at 20:00" called over at 11:50)."""
    return any(d >= today for d in re.findall(r"\d{4}-\d{2}-\d{2}", ln))


def checked(entries: list[tuple[str, str]], drop: list[dict], user: str = "",
            today: str = "") -> dict[str, dict[str, str]]:
    """The model's picks that hold up, by file: {line: why}. A repeat must name a line that stays and that really
    looks like it, so nothing is lost; anything else (stale, contradicted, done) is at most a third of a file a
    pass. 2026-10-27: Mistral asked for 24 of 25 facts and all 34 lines about the user; one bad answer mustn't wipe
    a memory, and per-file all-or-nothing also blocked the right goal merges (5 of 8 lines were repeats)."""
    today = today or time.strftime("%Y-%m-%d")
    n_ok = lambda v: isinstance(v, int) and 1 <= v <= len(entries)  # noqa: E731
    gone = {d["n"] for d in drop if n_ok(d.get("n"))}
    picked: dict[str, dict[str, str]] = {}
    other: dict[str, int] = {}
    for d in drop:
        if not n_ok(n := d.get("n")):
            continue
        f, ln = entries[n - 1]
        ref = d.get("repeats")
        if ref is not None:
            # Goals are one-line aims worded anew each time (one was in four times, sharing only the countries).
            if not (n_ok(ref) and ref != n and ref not in gone and kept_in(
                    ln, entries[ref - 1][1], user, 0.35 if f == entries[ref - 1][0] == "goals" else 0.6)):
                continue  # not a real repeat of a line that stays
            why = f"repeats: {entries[ref - 1][1][2:][:60]}"
        else:
            if (f != "loops" and not TIMEBOUND.search(ln)) or _not_yet(ln, today):
                continue  # a lasting fact or goal (only a repeat can remove it), or something still ahead
            if other.get(f, 0) + 1 > max(1, len(_lines(f)) // 3):
                continue
            other[f] = other.get(f, 0) + 1
            why = str(d.get("why", ""))[:80]
        picked.setdefault(f, {})[ln] = why
    return picked


def orphans(db) -> list[str]:
    """Follow-ups tied to a job that's been cancelled or deleted."""
    live = {j for (j,) in db.execute("SELECT id FROM jobs WHERE enabled=1")}
    return [ln for ln in _lines("loops") if (m := JOB.search(ln)) and m[1] not in live]


async def tidy(core) -> list[str]:
    """What was removed, as "file: line (why)"."""
    agent, out = core.agent, []
    if gone := orphans(agent.db):
        _remove("loops", set(gone))
        out += [f"loops: {ln[2:]} (its job is gone)" for ln in gone]
    if n := memory.expire_loops():
        out.append(f"loops: {n} more than 3 days past their date")
    entries = [(f, ln) for f in FILES for ln in _lines(f)]
    if len(entries) >= 2:
        from ah.agent.context import running_jobs

        text = await agent.complete(PROMPT.format(
            name=agent.persona.name, user=agent.cfg.general.user_name or "the user",
            today=time.strftime("%A %Y-%m-%d"), jobs="\n".join(running_jobs(agent.db)) or "(none)",
            lines="\n".join(f"{i}. [{f}] {ln[2:]}" for i, (f, ln) in enumerate(entries, 1))),
            max_tokens=1500, source="tidy")
        for f, lines in checked(entries, parse(text), agent.cfg.general.user_name or "").items():
            _remove(f, set(lines))
            out += [f"{f}: {ln[2:]} ({why})" for ln, why in lines.items()]
    if out:
        agent._system.clear()  # the memory snapshot in the prompt changed
        logger.info("tidy: removed {}: {}", len(out), "; ".join(out)[:600])
    return out


class NoArgs(BaseModel):
    pass


def tools(core) -> list[Tool]:
    async def tidy_memory() -> tuple[bool, str]:
        gone = await tidy(core)
        return True, ("Removed:\n- " + "\n- ".join(gone) + "\n(Backups: <file>.bak-<date> in the memory folder.)"
                      if gone else "Nothing to remove: memory, goals and follow-ups are clean.")

    return [Tool("tidy_memory", "Clean up your own memory: follow-ups (done, over, repeated, or whose job is gone), "
                 "goals (repeated or finished) and facts (repeated, only true for a day, or contradicted). Runs by "
                 "itself once a day; use it when they ask you to clean up, or when you notice repeats or stale "
                 "follow-ups. Deletes lines only, with a backup.", tidy_memory, NoArgs, risk="write",
                 timeout_s=180)]
