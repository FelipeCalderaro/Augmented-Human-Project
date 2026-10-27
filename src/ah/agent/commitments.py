"""Commitments caught as they're said: "I'll send Ana the report tomorrow", "remind me to call the bank at 5",
"preciso pagar o boleto sexta". After every turn of the user (voice, chat, Telegram), a cheap phrase filter; only
when it matches, one short model call pulls out what and when. Then a follow-up in LOOPS.md (the morning brief and
the initiative loop already raise those) and, with a time, a reminder job. Nightly reflection used to find these
hours later.

Skipped when the turn itself already scheduled or wrote something down: the agent did it in the conversation.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from loguru import logger

CUE = re.compile(
    r"\b(remind me|don'?t let me forget|i(?:'ll| will| need to| have to| must| promised| should)|i'm going to|"
    r"tomorrow|tonight|next (?:week|month|mon|tue|wed|thu|fri|sat|sun)\w*|by (?:mon|tue|wed|thu|fri|sat|sun)\w*|"
    r"me lembr\w*|n[ãa]o (?:me )?deix\w* esquecer|vou |preciso |tenho que|prometi|amanh[ãa]|semana que vem|"
    r"(?:segunda|ter[çc]a|quarta|quinta|sexta|s[áa]bado|domingo))", re.I)
DID_IT = ("schedule", "memory_add", "create_event", "call_user", "cancel_job")  # the turn already took care of it

PROMPT = """It is {now}. The user just said this to you:
"{text}"

Did they commit to doing something later, or ask to be reminded of something? Only real tasks with a
consequence ("send Ana the report", "pay the electricity bill", "call the bank"), not plans that need no
follow-up ("I'll play later") and not things done in this same message.

Reply with JSON only, no other text:
{{"what": "the task in a few words, as a reminder to them", "when": "YYYY-MM-DD or YYYY-MM-DDTHH:MM, or empty"}}
or exactly: NONE"""


def parse(reply: str) -> dict | None:
    """The model's answer as {"what", "when"}, or None (NONE, junk, or a date that isn't one)."""
    m = re.search(r"\{.*\}", reply, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    what, when = str(d.get("what", "")).strip(), str(d.get("when", "")).strip()
    if not what:
        return None
    if when:
        try:
            datetime.fromisoformat(when)
        except ValueError:
            when = ""
    return {"what": what[:200], "when": when}


async def consider(core, user_text: str, used: list[str]) -> str:
    """After a turn: catch a commitment, if any. Returns what was saved ("" when nothing), for logs and tests."""
    from ah.agent import memory

    if len(user_text) > 600 or not CUE.search(user_text) or any(u.split(":")[0] in DID_IT for u in used):
        return ""
    now = datetime.now()
    reply = await core.agent.one_line(PROMPT.format(now=now.strftime("%A %Y-%m-%d %H:%M"), text=user_text[:600]),
                                      channel="background", max_tokens=120)
    c = parse(reply)
    if not c:
        return ""
    day, tag = c["when"][:10] or now.date().isoformat(), ""
    db = getattr(core.jobs, "db", None)
    if c["when"] and db and db.execute(  # said twice in other words: two "call the workshop" at 14:00
            "SELECT 1 FROM jobs WHERE enabled=1 AND kind='at' AND json_extract(spec, '$.at') = ?",
            (c["when"][:16],)).fetchone():
        logger.info("commitment already has a reminder at {}: {}", c["when"], c["what"])
        return ""
    saved = f"follow-up ({day}): {c['what']}"
    if "T" in c["when"] and datetime.fromisoformat(c["when"]) > now:  # a time: a reminder then, wherever they are
        ok, out = await core.jobs.schedule(f"Remind the user (notify): {c['what']}", "at", at=c["when"])
        saved += f"; reminder {c['when'][11:16] if ok else 'not set: ' + out}"
        if m := re.search(r"\(job (\w+)\)", out) if ok else None:
            tag = f" [job {m[1]}]"  # the scheduler closes this follow-up when the reminder goes out
    await memory.memory_add("loops", f"({day}) {c['what']}{tag}")
    logger.info("commitment caught: {}", saved)
    from ah import flow

    flow.emit("agent", "commitments", saved)
    return saved
