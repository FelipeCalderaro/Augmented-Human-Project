"""Memory (6.9.5): two Markdown files the user can open and edit, data/memory/USER.md (who they are, preferences,
people) and MEMORY.md (facts and ongoing context). The prompt carries a snapshot taken at session start (AG-08);
writes during a session reach the model as tool results.

Garbage collection, so the prompt carries what's true and still matters (2026-10-30: 28 facts, "volleyball match
today at 20:00" and "currently away at Rua João Balbi" five times, made a 9B model name a different workout in each
reply). Three proven designs, each in a few lines:
- Admission (Mem0, Chhikara et al. 2025, extraction then update): a fact that's only true for now is refused at the
  door, whatever the model was told; one that restates a stored fact replaces it (newest wins) instead of adding.
- Forgetting (MemoryBank, Zhong et al. 2023, Ebbinghaus curve): each fact has a retention R = exp(-t / (TAU*S)), t the
  days since it was last written or restated, S how often it was; restating it strengthens it.
- Paging (MemGPT, Packer et al. 2023, core vs archival memory): only the most retained facts that fit a fixed budget
  go into the prompt; the rest stay in the file, a memory_read away. Nothing is deleted, so a fact can't be lost
  to a bad score. Lines the user wrote by hand (no metadata) are always shown.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import math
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


# Only true for now: refused for user/memory (a follow-up with a date is a loop). Not dates or "at 09:00": a plan or a
# routine lasts. # ponytail: word list, not a classifier; add what slips through.
TRANSIENT = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|this (?:morning|afternoon|evening|week)|right now|currently|"
    r"current(?:ly)? (?:location|status)|at the moment|for now|about to|going to (?:bed|sleep)|"
    r"in \d+(?:[.,]\d+)? ?(?:h|hours?|min(?:ute)?s?)\b|marked (?:\w+ )?as away|away from (?:his|her|their|the) desk|"
    r"hoje|amanh[ãa]|ontem|agora|neste momento)\b", re.I)
BUDGET = {"user": 2000, "memory": 2000}  # prompt chars per file; MemGPT's core memory blocks default to 2000
TAU_DAYS = 14  # a fact said once is at R=0.37 after two weeks, said three times after six


def path(which: str):
    return DATA / "memory" / FILES[which]


def _meta_path():
    return path("memory").with_name("meta.json")


def _meta() -> dict:
    try:
        return json.loads(_meta_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _key(line: str) -> str:
    return hashlib.sha1(_gist(line).encode()).hexdigest()[:12]


def _touch(line: str, prev: str | None = None) -> None:
    """Written (or restated, as `prev` replaced by `line`): last seen now, one stronger."""
    m, now = _meta(), time.time()
    old = m.pop(_key(prev), None) if prev else m.get(_key(line))
    m[_key(line)] = {"t": old["t"] if old else now, "seen": now, "n": old["n"] + 1 if old else 1}
    _meta_path().write_text(json.dumps(m), "utf-8")


def retention(line: str, meta: dict, now: float) -> float:
    m = meta.get(_key(line))
    return math.inf if not m else math.exp(-(now - m["seen"]) / 86400 / (TAU_DAYS * m["n"]))


def _fit(which: str, text: str, meta: dict, now: float) -> str:
    """MemGPT paging: the facts with the highest retention that fit the budget, in file order."""
    lines = text.splitlines()
    facts = sorted((i for i, ln in enumerate(lines) if ln.startswith("- ") and ln[2:].strip()),
                   key=lambda i: -retention(lines[i], meta, now))
    room, shown = BUDGET[which], set()
    for i in facts:
        if retention(lines[i], meta, now) == math.inf:
            shown.add(i)  # the user's own words: shown, outside the budget
        elif len(lines[i]) < room:
            shown.add(i)
            room -= len(lines[i]) + 1
    hidden = len(facts) - len(shown)
    out = [ln for i, ln in enumerate(lines) if i in shown or not (ln.startswith("- ") and ln[2:].strip())]
    return "\n".join(out + ([f"({hidden} older notes not shown: memory_read has them.)"] if hidden else []))


def snapshot() -> str:
    meta, now = _meta(), time.time()
    parts = [_fit(f, p.read_text("utf-8"), meta, now) if f in BUDGET else p.read_text("utf-8")
             for f, p in ((f, path(f)) for f in FILES) if p.exists()]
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
        description="user: them and their people; memory: lasting facts; loops: '(YYYY-MM-DD) what to follow up', "
                    "dated when to raise it; goals: what they work towards, with its next step ('[high] Move the "
                    "server to Hetzner by 2026-11-01: next, create the VPS')")
    text: str = Field(description="One short fact, written so it still makes sense months later")


class Replace(BaseModel):
    old: str = Field(description="Exact text to change, as it appears in the file")
    new: str = Field(description="Replacement; empty to delete")


async def memory_read(file: str) -> str:
    files = list(FILES) if file == "both" else [file]
    return "\n\n".join(f"## {FILES[f]}\n{path(f).read_text('utf-8') if path(f).exists() else '(empty)'}" for f in files)


def log_change(op: str, file: str, text: str, old: str = "") -> None:
    """Every change to long-term memory, as an event (Mi-Memory 2026: auditable transitions): when a fact is wrong,
    changes.jsonl says which write put it there and what it replaced. Settings → Brain reads it."""
    p = DATA / "memory" / "changes.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), "op": op, "file": file, "text": text[:300], "old": old[:300]},
                           ensure_ascii=False) + "\n")


def _rejected() -> set[str]:
    return set(_meta().get("_rejected", []))


def _reject(line: str) -> None:
    """A fact removed or corrected stays rejected: reflection re-learned deleted facts from old conversations
    (DuduLove Memory's recall ledger). Exact gist only: "weighs 82 kg" must still replace a rejected "80 kg"."""
    m = _meta()
    m["_rejected"] = sorted(set(m.get("_rejected", [])) | {_gist(line)})[-500:]
    _meta_path().parent.mkdir(parents=True, exist_ok=True)
    _meta_path().write_text(json.dumps(m), "utf-8")


def _gist(s: str) -> str:
    """Words only, no date, no punctuation: "(2026-10-27) Follow up on: X." and "Follow up on X" are the same."""
    return " ".join(re.sub(r"[^\w\s]", " ", re.sub(r"^-?\s*\(\d{4}-\d{2}-\d{2}\)", "", s.strip()).lower()).split())


def _similar(text: str, body: str) -> str | None:
    """The line saying the same thing a little reworded: reflection and commitments each wrote the same follow-up
    again, with a colon or a period more, and both were raised."""
    g = _gist(text)
    lines = [ln for ln in body.splitlines() if ln.startswith("- ")]
    for ln in lines:
        if difflib.SequenceMatcher(None, g, _gist(ln)).ratio() >= 0.85:
            return ln
    return None


def _near_duplicate(text: str, body: str) -> bool:
    if _similar(text, body):
        return True
    from ah.agent import rank
    lines = [ln for ln in body.splitlines() if ln.strip()]
    if lines and rank.running():  # the embedding server is up (never started from here: it blocks for seconds)
        v = rank.embed([text, *lines[-200:]])
        return bool((v[1:] @ v[0]).max() >= 0.9)
    return False


# --- moments: what happened between the user and one persona ----------------------------------------------------
# Facts say who the user is; a friend also remembers what you went through together. Episodic memory, retrieved by
# recency, importance and relevance as Generative Agents do (Park et al. 2023); companion bots that recall shared
# history are rated warmer and more engaging (MemoryBank/SiliconFriend, Zhong et al. 2023). Per persona: Kana
# doesn't remember what you told 2B.
MOMENT_HALF_LIFE_DAYS = 30


def _moments_table(db) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS moments(persona TEXT, ts REAL, text TEXT, weight INTEGER, valence REAL DEFAULT 0)")
    if "valence" not in {r[1] for r in db.execute("PRAGMA table_info(moments)")}:
        db.execute("ALTER TABLE moments ADD COLUMN valence REAL DEFAULT 0")


def add_moment(db, persona: str, text: str, weight: int = 1, now: float | None = None, valence: float = 0.0) -> bool:
    text = " ".join(str(text).split())[:300]
    if not text or SECRET.search(text):
        return False
    _moments_table(db)
    body = "\n".join(f"- {t}" for (t,) in db.execute("SELECT text FROM moments WHERE persona=?", (persona,)))
    if _similar(text, body):
        return False
    db.execute("INSERT INTO moments(persona, ts, text, weight, valence) VALUES (?,?,?,?,?)",
               (persona, now or time.time(), text, max(1, min(3, int(weight))), max(-1.0, min(1.0, float(valence)))))
    return True


def recall_moments(db, persona: str, query: str, now: float | None = None, k: int = 3,
                   mood: float | None = None) -> list[str]:
    """The k moments with the highest recency + importance + relevance (each 0..1), newest last. With `mood` (the
    persona's valence now), moments of a matching feeling weigh up to 0.3 more: a sad message brings back the time
    they were comforted, not just the ones with the same words (Ombre-Brain's valence tags)."""
    _moments_table(db)
    now = now or time.time()
    rows = db.execute("SELECT ts, text, weight, valence FROM moments WHERE persona=? ORDER BY ts DESC LIMIT 300",
                      (persona,)).fetchall()
    if not rows:
        return []
    from ah.agent import rank
    if rank.running() and query.strip():
        v = rank.embed([query, *(t for _, t, _, _ in rows)])
        rel = [max(0.0, float(x)) for x in v[1:] @ v[0]]
    else:
        q = set(_gist(query).split()) - {"the", "a", "and", "i", "you", "to", "of", "it", "is", "my", "me"}
        rel = [len(q & set(_gist(t).split())) / (len(q) or 1) for _, t, _, _ in rows]
    fit = [0.0 if mood is None else 0.3 * (1 - abs((va or 0) - mood) / 2) for *_, va in rows]
    score = [0.5 ** ((now - ts) / 86400 / MOMENT_HALF_LIFE_DAYS) + w / 3 + r + f
             for (ts, _, w, _), r, f in zip(rows, rel, fit)]
    best = sorted(range(len(rows)), key=lambda i: -score[i])[:k]
    return [f"({time.strftime('%d %b', time.localtime(rows[i][0]))}) {rows[i][1]}" for i in sorted(best, key=lambda i: rows[i][0])]


NOT_NOW = ("Not kept: that's only true for now (today, where they are, what they're doing). If it's worth raising "
           "later, add it to loops with the date.")


async def memory_add(file: str, text: str) -> tuple[bool, str]:
    text = " ".join(text.split()).removeprefix("- ")
    if SECRET.search(text):
        return False, "Not stored: it looks like a password, token or other secret, and those are never kept."
    if file in BUDGET and TRANSIENT.search(text):
        return True, NOT_NOW
    if _gist(text) in _rejected():
        return False, "Not stored: this was removed or corrected before, so it stays out unless the user says it again."
    p = path(file)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = p.read_text("utf-8") if p.exists() else {"loops": "# Things to follow up on (date: when)\n",
                                                     "goals": "# What the user is working towards\n"}.get(file, "")
    if file in BUDGET:
        # Mem0's update: a restated fact replaces the old line ("weighs 80 kg" → "82 kg" is news, the newest wins)
        # and counts as one more mention, so it's remembered longer.
        if old := next((ln for ln in body.splitlines() if ln[2:].lower() == text.lower()), None) or _similar(text, body):
            if old[2:] != text:
                p.write_text(body.replace(old, f"- {text}", 1), "utf-8")
                log_change("update", file, text, old)
            _touch(f"- {text}", old)
            return True, "Already remembered." if old[2:].lower() == text.lower() else f"Updated in {FILES[file]}."
    # Reworded repeats of follow-ups and goals (one goal was in GOALS.md four times).
    elif text.lower() in body.lower() or _near_duplicate(text, body):
        return True, "Already remembered."
    p.write_text(body.rstrip("\n") + f"\n- {text}\n", "utf-8")
    log_change("add", file, text)
    if file in BUDGET:
        _touch(f"- {text}")
    return True, f"Remembered in {FILES[file]}."


async def memory_replace(old: str, new: str) -> tuple[bool, str]:
    if new and SECRET.search(new):
        return False, "Not stored: it looks like a password, token or other secret."
    for f in FILES:
        p = path(f)
        body = p.read_text("utf-8") if p.exists() else ""
        if old and old in body:
            if new and f in BUDGET and TRANSIENT.search(new):
                return True, NOT_NOW
            p.write_text(body.replace(old, new, 1), "utf-8")
            line = next((ln for ln in body.splitlines() if old.strip() in ln), "")  # old may carry its newline
            log_change("replace" if new else "delete", f, new, line or old)
            if f in BUDGET and line.startswith("- "):
                if not new or _gist(line.replace(old, new, 1)) != _gist(line):  # a typo fix isn't a rejection
                    _reject(line)
                if new:
                    _touch(line.replace(old, new, 1), line)
            return True, f"Updated {FILES[f]}."
    return False, "That text isn't in memory; read it first and copy the exact words."


TOOLS = [
    Tool("memory_read", "Read what you remember about the user (user), ongoing facts (memory), follow-ups (loops) "
         "and their goals (goals).", memory_read, Read),
    Tool("memory_add", "Remember one new fact for later conversations: only what stays true (not today's plans, "
         "where they are or what they're doing now). Never secrets.", memory_add, Add, risk="write"),
    Tool("memory_replace", "Correct or delete something you remember.", memory_replace, Replace, risk="write"),
]
