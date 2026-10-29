"""Memory (6.9.5): two Markdown files the user can open and edit, data/memory/USER.md (who they are, preferences,
people) and MEMORY.md (facts and ongoing context). The prompt carries a snapshot taken at session start (AG-08);
writes during a session reach the model as tool results.
"""
from __future__ import annotations

import re
import time
from typing import Literal

from pydantic import BaseModel, Field

from ah.agent.tools import Tool
from ah.config import DATA

# loops: ALV-02. goals: what the user is working towards; the morning plan and the evening review work against
# them, and initiative weighs what happens by them (a Jarvis plans for you, not just reminds).
FILES = {"user": "USER.md", "memory": "MEMORY.md", "loops": "LOOPS.md", "goals": "GOALS.md"}
MOOD_MAX_AGE_S = 12 * 3600  # ALV-04
# AG-16: never store secrets. # ponytail: pattern list, not a classifier; extend when something slips through.
SECRET = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*KEY"
    r"|\b(password|passwd|senha|pin|token|api[ _-]?key|secret)\b\s*(is|é|:|=)"
    r"|\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"                      # CPF
    r"|\b(?:\d[ -]?){13,19}\b"                              # card numbers
    r"|[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,})",  # bot tokens, JWTs
    re.I)


def path(which: str):
    return DATA / "memory" / FILES[which]


def snapshot() -> str:
    parts = [p.read_text("utf-8") for p in map(path, FILES) if p.exists()]
    m = DATA / "memory" / "MOOD.md"
    if m.exists() and time.time() - m.stat().st_mtime < MOOD_MAX_AGE_S:
        parts.append("# How you feel right now\n" + m.read_text("utf-8").strip())
    return "\n\n".join(parts)


LOOP = re.compile(r"^- \((\d{4}-\d{2}-\d{2})\) (.+)$|^- (.+)$")


def due_loops(today: str | None = None) -> list[str]:
    """ALV-03: open loops whose date has come (undated ones are due at once), as the exact lines in LOOPS.md. Not
    those tied to a scheduled job ("[job id]"): the job delivers it and closes them. One was raised anyway, 20 min
    early: "I will notify you at 12:43 to retrieve the invoice" (2026-10-27)."""
    today = today or time.strftime("%Y-%m-%d")
    p = path("loops")
    lines = p.read_text("utf-8").splitlines() if p.exists() else []
    return [ln for ln in lines if (m := LOOP.match(ln.strip())) and (m[1] or "") <= today and "[job " not in ln]


DUE = re.compile(r"\bby (\d{4}-\d{2}-\d{2})\b")


def goal_deadlines() -> list[tuple[str, str]]:
    """(goal, YYYY-MM-DD) for goals written with "by <date>"."""
    p = path("goals")
    lines = p.read_text("utf-8").splitlines() if p.exists() else []
    return [(ln.lstrip("- ").strip(), m[1]) for ln in lines if (m := DUE.search(ln))]


def expire_loops(days: int = 3, today: str | None = None) -> int:
    """Follow-ups more than `days` past their date go: if it still mattered, it was raised by then. (A done
    "vote count every 20 min" and a wrong "birthday at dawn" lingered and were brought up as current.)"""
    import datetime as dt

    cutoff = (dt.date.fromisoformat(today) if today else dt.date.today()) - dt.timedelta(days=days)
    p = path("loops")
    if not p.exists():
        return 0
    lines = p.read_text("utf-8").splitlines(True)
    keep = [ln for ln in lines if not ((m := LOOP.match(ln.strip())) and m[1] and m[1] < cutoff.isoformat())]
    if len(keep) != len(lines):
        p.write_text("".join(keep), "utf-8")
    return len(lines) - len(keep)


def close_loops(tag: str) -> None:
    """Drop the follow-ups carrying `tag` (commitments mark a follow-up with its reminder's "[job <id>]")."""
    p = path("loops")
    if p.exists():
        p.write_text("".join(ln for ln in p.read_text("utf-8").splitlines(True) if tag not in ln), "utf-8")


def drop_loop(line: str) -> None:
    p = path("loops")
    if p.exists():
        p.write_text("".join(ln for ln in p.read_text("utf-8").splitlines(True) if ln.rstrip("\n") != line), "utf-8")


class Read(BaseModel):
    file: Literal["user", "memory", "loops", "goals", "both"] = "both"


class Add(BaseModel):
    file: Literal["user", "memory", "loops", "goals"] = Field(
        description="user: about the user and the people in their life; memory: facts and ongoing context; "
                    "loops: something to follow up on later, written '(YYYY-MM-DD) what to ask or check', the date "
                    "being when to bring it up; goals: something the user is working towards, with its priority, "
                    "deadline and limits when known, and its next step ('[high] Move the server to Hetzner, under "
                    "$10/month, by 2026-11-01: next, create the VPS')")
    text: str = Field(description="One short fact, written so it still makes sense months later")


class Replace(BaseModel):
    old: str = Field(description="Exact text to change, as it appears in the file")
    new: str = Field(description="Replacement; empty to delete")


async def memory_read(file: str) -> str:
    files = list(FILES) if file == "both" else [file]
    return "\n\n".join(f"## {FILES[f]}\n{path(f).read_text('utf-8') if path(f).exists() else '(empty)'}" for f in files)


def _gist(s: str) -> str:
    """Words only, no date, no punctuation: "(2026-10-27) Follow up on: X." and "Follow up on X" are the same."""
    return " ".join(re.sub(r"[^\w\s]", " ", re.sub(r"^-?\s*\(\d{4}-\d{2}-\d{2}\)", "", s.strip()).lower()).split())


def _near_duplicate(text: str, body: str) -> bool:
    """The same thing reworded a little: reflection and commitments each wrote the same follow-up again, with a
    colon or a period more, and both were raised."""
    import difflib

    g = _gist(text)
    return any(difflib.SequenceMatcher(None, g, _gist(ln)).ratio() >= 0.85 for ln in body.splitlines() if ln.strip())


async def memory_add(file: str, text: str) -> tuple[bool, str]:
    text = " ".join(text.split())
    if SECRET.search(text):
        return False, "Not stored: it looks like a password, token or other secret, and those are never kept."
    p = path(file)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = p.read_text("utf-8") if p.exists() else {"loops": "# Things to follow up on (date: when)\n",
                                                     "goals": "# What the user is working towards\n"}.get(file, "")
    # Reworded repeats: follow-ups and goals (one goal was in GOALS.md four times). Not facts: "weighs 80 kg" →
    # "82 kg" is news, not a repeat; the daily tidy catches their repeats.
    if text.lower() in body.lower() or (file in ("loops", "goals") and _near_duplicate(text, body)):
        return True, "Already remembered."
    p.write_text(body.rstrip("\n") + f"\n- {text}\n", "utf-8")
    return True, f"Remembered in {FILES[file]}."


async def memory_replace(old: str, new: str) -> tuple[bool, str]:
    if new and SECRET.search(new):
        return False, "Not stored: it looks like a password, token or other secret."
    for f in FILES:
        p = path(f)
        body = p.read_text("utf-8") if p.exists() else ""
        if old and old in body:
            p.write_text(body.replace(old, new, 1), "utf-8")
            return True, f"Updated {FILES[f]}."
    return False, "That text isn't in memory; read it first and copy the exact words."


TOOLS = [
    Tool("memory_read", "Read what you remember about the user (user), ongoing facts (memory), follow-ups (loops) "
         "and their goals (goals).", memory_read, Read),
    Tool("memory_add", "Remember one new fact for later conversations. Never secrets.", memory_add, Add, risk="write"),
    Tool("memory_replace", "Correct or delete something you remember.", memory_replace, Replace, risk="write"),
]
