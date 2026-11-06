"""Reflection (ALV-01): after an owner conversation goes quiet, one background completion reads what was said and
keeps what matters, so she remembers without being told: lasting facts (through memory_add, so AG-16's secret
filter applies), open loops to follow up on (ALV-02) and how she feels (ALV-04)."""
from __future__ import annotations

import asyncio
import json
import re
import time

from loguru import logger

from ah import persona as persona_store
from ah.agent import context, inner, memory
from ah.config import DATA

CHANNELS = ("voice", "text", "telegram")  # never untrusted channels or background runs
QUIET_S = 600
OBJ = re.compile(r"\{.*\}", re.S)

PROMPT = """You are {name}'s memory. Below is a conversation between {name} and {user}, then what {name} already \
remembers. Today is {today}. Return only JSON:
{{"facts": [{{"file": "user" or "memory", "text": "..."}}],
 "loops": [{{"due": "YYYY-MM-DD", "text": "..."}}],
 "goals": ["..."],
 "moments": [{{"text": "...", "weight": 1, "valence": 0.0}}],
 "mood": "...",
 "feeling": {{"valence": 0.0, "arousal": 0.3}}}}
facts: only new things worth knowing months from now (who {user} is, people, preferences, plans, decisions). \
Not small talk, not what's already remembered (even in other words), never passwords or secrets. Nothing that's \
only true today or for a moment: today's schedule, where {user} is right now, what they're doing or about to do \
("going to bed", "at home"); a time-bound thing worth raising later is a loop. Usually zero to three.
loops: things {name} should follow up on later (an exam, a trip, something {user} was worried about, a promise \
{name} made), with the date to bring it up: today or later. Not for things already scheduled, already done, or \
already over (a birthday that was yesterday is not a follow-up). Usually zero or one.
goals: something {user} is working towards over weeks (a project, a habit, a purchase, a move), only when they \
said so, written with its next step: "Move the server to Hetzner: next, create the VPS". Not already remembered. \
Usually none.
moments: what happened between {name} and {user} that a close friend would remember: something personal they \
shared, how they were feeling and why, a joke between you, something you did together, a kind word either way. \
One sentence each, past tense, from {name}'s side ("{user} told me they're nervous about their sister's wedding \
speech."). \
weight 3 if they opened up or it clearly mattered to them, 2 if it was warm or personal, 1 otherwise. Not errands \
or plain facts (those are facts). Usually zero to two. valence: how it felt, -1 (painful) to 1 (joyful).
mood: one sentence, how {name} feels after this conversation and why, in the first person.
feeling: the same in numbers: valence -1 (low) to 1 (glad), arousal 0 (calm) to 1 (stirred up).

# Conversation
{transcript}

# Already remembered
{known}"""


def parse(text: str) -> dict:
    m = OBJ.search(text)
    try:
        out = json.loads(m[0]) if m else {}
    except json.JSONDecodeError:
        return {}
    return out if isinstance(out, dict) else {}


async def apply(out: dict, mood_ok: bool, db=None, persona: str = "") -> int:
    n = 0
    for mo in out.get("moments") or []:
        if db is not None and persona and isinstance(mo, dict) and str(mo.get("text", "")).strip():
            try:
                weight, valence = int(mo.get("weight", 1)), float(mo.get("valence") or 0)
            except (TypeError, ValueError):
                weight, valence = 1, 0.0
            n += memory.add_moment(db, persona, str(mo["text"]), weight, valence=valence)
    for f in out.get("facts") or []:
        if isinstance(f, dict) and f.get("file") in ("user", "memory") and str(f.get("text", "")).strip():
            n += (await memory.memory_add(f["file"], str(f["text"])))[0]
    for lp in out.get("loops") or []:
        if isinstance(lp, dict) and str(lp.get("text", "")).strip():
            due = str(lp.get("due", ""))
            due = due if re.fullmatch(r"\d{4}-\d{2}-\d{2}", due) else time.strftime("%Y-%m-%d")
            n += (await memory.memory_add("loops", f"({due}) {lp['text']}"))[0]
    for g in out.get("goals") or []:
        if isinstance(g, str) and g.strip():
            n += (await memory.memory_add("goals", g))[0]
    mood = " ".join(str(out.get("mood") or "").split())
    if mood_ok and mood and not memory.SECRET.search(mood):
        (DATA / "memory" / "MOOD.md").write_text(mood[:300] + "\n", "utf-8")
    f = out.get("feeling")
    if mood_ok and persona and isinstance(f, dict):  # the whole conversation's read outweighs the word list
        try:
            inner.feel(persona, float(f.get("valence", 0)), float(f.get("arousal", 0.3)), weight=0.6)
        except (TypeError, ValueError):
            pass
    return n


async def reflect_once(agent, now: float | None = None) -> None:
    now = now or time.time()
    db = agent.db
    db.execute("CREATE TABLE IF NOT EXISTS reflected(session_id TEXT PRIMARY KEY, upto INTEGER)")
    rows = db.execute(
        f"SELECT m.session_id, MAX(m.id), MAX(m.ts) FROM messages m JOIN sessions s ON s.id = m.session_id "
        f"LEFT JOIN reflected r ON r.session_id = m.session_id WHERE s.channel IN ({','.join('?' * len(CHANNELS))}) "
        f"AND m.id > IFNULL(r.upto, 0) AND m.ts > ? GROUP BY m.session_id", (*CHANNELS, now - 86400)).fetchall()
    for key, last_id, last_ts in rows:
        if now - last_ts < QUIET_S:
            continue  # still talking
        upto = (db.execute("SELECT upto FROM reflected WHERE session_id=?", (key,)).fetchone() or (0,))[0]
        msgs = db.execute("SELECT role, content FROM messages WHERE session_id=? AND id>? AND id<=? AND ts>? "
                          "ORDER BY id DESC LIMIT 60", (key, upto, last_id, now - 86400)).fetchall()[::-1]
        db.execute("INSERT OR REPLACE INTO reflected(session_id, upto) VALUES (?,?)", (key, last_id))
        if not any(r == "user" for r, _ in msgs):
            continue  # only her own openers: nothing to learn
        user = agent.cfg.general.user_name or "the user"
        # Who that conversation was with, not who is active now: a talk with Kana reflected after switching to 2B
        # was written as 2B's moments ("Felipe told 2B…") into Kana's memory.
        pid = key.split(":", 1)[0]
        try:
            name = agent.persona.name if pid == agent.persona.id else persona_store.load(pid).name
        except Exception:  # a persona since deleted
            name = pid
        transcript = "\n".join(f"{user if r == 'user' else name}: {(c or '')[:500]}" for r, c in msgs)
        out = parse(await agent.complete(PROMPT.format(
            name=name, user=user, today=time.strftime("%A %Y-%m-%d"), transcript=transcript,
            known=(memory.snapshot() or "(nothing yet)") + "\n\n# Already scheduled\n"
            + ("\n".join(context.running_jobs(agent.db)) or "(nothing)")), max_tokens=600, source="reflect"))
        n = await apply(out, mood_ok=pid == agent.persona.id, db=db, persona=pid)
        agent._system.clear()  # AG-08: the next session start carries the new snapshot
        logger.info("reflected on {}: {} messages, {} new memories, mood: {}", key, len(msgs), n, out.get("mood", ""))


async def run(core) -> None:
    while True:
        await asyncio.sleep(300)
        if getattr(core, "unloaded_for", ""):  # no LLM to reflect with; it waits for the reload
            continue
        try:
            await reflect_once(core.agent)
        except Exception as e:
            logger.warning("reflection: {}", e)
