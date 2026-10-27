"""The board (Settings → Board): tasks per project in kanban columns, the agent's and the user's, kept in the agent's
own database. The agent plans goal work on it (add, split, move, block, ask, complete), its background work shows up
as cards that close themselves, and the user sees and moves the same cards in Settings. A project is a goal in a
few words (GOALS.md); cards without one are loose tasks.

Columns: backlog (someday) → todo (next) → doing → waiting (on the user, or blocked) → done, plus dropped.
"""
from __future__ import annotations

import re
import time

from loguru import logger
from pydantic import BaseModel, Field

from ah import flow
from ah.agent.tools import Tool

STATUSES = ("backlog", "todo", "doing", "waiting", "done", "dropped")
FIELDS = ("title", "project", "notes", "status", "owner", "due", "priority", "parent", "blocked_by", "artifact")
TAG = re.compile(r"\[card (\d+)\]")  # in a background task's text: the card it works on (jobs closes it)


def cid(x) -> int:
    """"T12", "12" or 12 → 12."""
    m = re.search(r"\d+", str(x))
    if not m:
        raise ValueError(f"not a card id: {x!r}")
    return int(m[0])


class Board:
    def __init__(self, core):
        self.core, self.db = core, core.agent.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS cards(id INTEGER PRIMARY KEY, title TEXT, project TEXT DEFAULT '',
            notes TEXT DEFAULT '', status TEXT DEFAULT 'todo', owner TEXT DEFAULT 'agent', due TEXT DEFAULT '',
            priority INTEGER DEFAULT 2, parent INTEGER, blocked_by INTEGER, artifact TEXT DEFAULT '',
            created REAL, updated REAL, done_at REAL)""")

    # --- store ----------------------------------------------------------------------------------------------------
    def _changed(self, what: str) -> None:
        flow.emit("tools", "board", what)
        if events := getattr(self.core, "events", None):
            events.publish("board", what=what)

    def add(self, title: str, project: str = "", notes: str = "", status: str = "todo", owner: str = "agent",
            due: str = "", priority: int = 2, parent=None, blocked_by=None) -> int:
        if status not in STATUSES:
            raise ValueError(f"status is one of {', '.join(STATUSES)}")
        now = time.time()
        n = self.db.execute(
            "INSERT INTO cards(title, project, notes, status, owner, due, priority, parent, blocked_by, created, updated)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (title.strip()[:200], project.strip()[:60], notes.strip()[:4000], status, owner, due, int(priority),
             cid(parent) if parent else None, cid(blocked_by) if blocked_by else None, now, now)).lastrowid
        logger.info("board: T{} added ({}, {}): {}", n, project or "no project", status, title[:80])
        self._changed(f"T{n} added")
        return n

    def get(self, n) -> dict | None:
        r = self.db.execute("SELECT * FROM cards WHERE id=?", (cid(n),)).fetchone()
        if not r:
            return None
        cols = [c[0] for c in self.db.execute("SELECT * FROM cards LIMIT 0").description]
        return dict(zip(cols, r))

    def update(self, n, **f) -> str:
        """Change any of FIELDS. "" when done, else why not. A finished child that was the last open one finishes
        its parent; finishing a card frees what it blocked."""
        card = self.get(n)
        if not card:
            return f"No card T{cid(n)}."
        f = {k: v for k, v in f.items() if k in FIELDS and v is not None}
        if "status" in f and f["status"] not in STATUSES:
            return f"status is one of {', '.join(STATUSES)}"
        for k in ("parent", "blocked_by"):
            if k in f:
                f[k] = cid(f[k]) if f[k] not in ("", 0, "0") else None
        if not f:
            return "Nothing to change."
        f["updated"] = time.time()
        if f.get("status") == "done":
            f["done_at"] = f["updated"]
        self.db.execute(f"UPDATE cards SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), card["id"]))
        if f.get("status") == "done":
            self.db.execute("UPDATE cards SET blocked_by=NULL, status=CASE status WHEN 'waiting' THEN 'todo' ELSE status "
                            "END WHERE blocked_by=? AND owner='agent'", (card["id"],))
            if card["parent"] and not self.db.execute(
                    "SELECT 1 FROM cards WHERE parent=? AND status NOT IN ('done','dropped')", (card["parent"],)).fetchone():
                self.update(card["parent"], status="done")
        self._changed(f"T{card['id']} {f.get('status', 'updated')}")
        return ""

    def split(self, n, parts: list[str]) -> list[int]:
        """Children for a card too big for one go; the card stays as their parent and finishes with the last one."""
        card = self.get(n)
        if not card:
            raise ValueError(f"No card T{cid(n)}.")
        kids = [self.add(p, card["project"], status="todo", owner=card["owner"], priority=card["priority"],
                         parent=card["id"]) for p in parts if p.strip()]
        if card["status"] in ("backlog", "todo"):
            self.update(card["id"], status="doing")  # its parts are now the plan
        return kids

    def cards(self, project: str | None = None, status: str | None = None, open_only: bool = False) -> list[dict]:
        q, args = "SELECT id FROM cards WHERE 1=1", []
        if project:
            q, args = q + " AND lower(project)=lower(?)", [*args, project]
        if status:
            q, args = q + " AND status=?", [*args, status]
        if open_only:
            q += " AND status NOT IN ('done','dropped')"
        rows = self.db.execute(q + " ORDER BY priority, COALESCE(NULLIF(due,''),'9999'), id", args).fetchall()
        return [self.get(r[0]) for r in rows]

    def summary(self) -> str:
        """The board in one line for the Now note: what's in progress, what waits on the user, what's next."""
        try:
            open_ = self.cards(open_only=True)
        except Exception:
            return ""
        if not open_:
            return ""
        show = lambda cs: "; ".join(f"T{c['id']} {c['title'][:50]}" + (f" ({c['project']})" if c["project"] else "")  # noqa: E731
                                    for c in cs[:3])
        bits = []
        if doing := [c for c in open_ if c["status"] == "doing"]:
            bits.append("doing " + show(doing))
        if waiting := [c for c in open_ if c["status"] == "waiting"]:
            bits.append("waiting on them or blocked " + show(waiting))
        if todo := [c for c in open_ if c["status"] == "todo"]:
            bits.append("next " + show(todo))
        return "Your board (task_list for all): " + " | ".join(bits) + "."

    # --- tools ----------------------------------------------------------------------------------------------------
    def tools(self) -> list[Tool]:
        def line(c: dict) -> str:
            extra = [x for x in (c["project"] and f"project {c['project']}", c["owner"] == "user" and "theirs",
                                 c["due"] and f"due {c['due']}", c["parent"] and f"part of T{c['parent']}",
                                 c["blocked_by"] and f"blocked by T{c['blocked_by']}",
                                 c["artifact"] and f"result {c['artifact']}") if x]
            return f"T{c['id']} [{c['status']}] p{c['priority']} {c['title']}" + (f" ({', '.join(extra)})" if extra else "")

        async def task_add(title: str, project: str = "", notes: str = "", status: str = "todo", owner: str = "agent",
                           due: str = "", priority: int = 2, parent: str = "", blocked_by: str = "") -> tuple[bool, str]:
            try:
                n = self.add(title, project, notes, status, owner, due, priority, parent or None, blocked_by or None)
            except ValueError as e:
                return False, str(e)
            return True, f"Added T{n}."

        async def task_update(id: str, title: str | None = None, project: str | None = None, notes: str | None = None,
                              status: str | None = None, owner: str | None = None, due: str | None = None,
                              priority: int | None = None, parent: str | None = None,
                              blocked_by: str | None = None) -> tuple[bool, str]:
            err = self.update(id, title=title, project=project, notes=notes, status=status, owner=owner, due=due,
                              priority=priority, parent=parent, blocked_by=blocked_by)
            return (False, err) if err else (True, f"T{cid(id)} updated.")

        async def task_split(id: str, parts: list[str]) -> tuple[bool, str]:
            try:
                kids = self.split(id, parts)
            except ValueError as e:
                return False, str(e)
            return True, f"T{cid(id)} split into " + ", ".join(f"T{k}" for k in kids) + "."

        async def task_done(id: str, result: str, artifact: str = "") -> tuple[bool, str]:
            card = self.get(id)
            if not card:
                return False, f"No card T{cid(id)}."
            notes = (card["notes"] + f"\nDone: {result.strip()}").strip()
            err = self.update(id, status="done", notes=notes, artifact=artifact or None)
            return (False, err) if err else (True, f"T{card['id']} done.")

        async def task_ask(id: str, question: str) -> tuple[bool, str]:
            """Their input is needed: the card waits on them and they get the question."""
            card = self.get(id)
            if not card:
                return False, f"No card T{cid(id)}."
            self.update(id, status="waiting", owner="user", notes=(card["notes"] + f"\nAsked: {question.strip()}").strip())
            from ah.agent.desk import message_owner

            how = await message_owner(self.core, f"About \"{card['title']}\" (T{card['id']}): {question.strip()}")
            return True, f"T{card['id']} waits on them; asked via {how or 'nothing (no channel reached them; it shows on the board)'}."

        async def task_list(project: str = "", status: str = "", include_done: bool = False) -> str:
            cs = self.cards(project or None, status or None, open_only=not include_done and not status)
            if not cs:
                return "No cards." if project or status else "The board is empty."
            projects = sorted({c["project"] for c in cs if c["project"]})
            head = f"Projects: {', '.join(projects)}\n" if projects and not project else ""
            return head + "\n".join(line(c) for c in cs[:60])

        return [
            Tool("task_add", "Add a card to the board: a task in a project (a goal in a few words), for you (owner "
                 "agent) or for them (owner user). Status backlog (someday), todo (next), doing, waiting.",
                 task_add, TaskAdd, risk="write", summary=lambda a: f"add task '{a.get('title')}'"),
            Tool("task_update", "Change a card: move it (status backlog/todo/doing/waiting/done/dropped), rename it, "
                 "change project, owner (agent or user), due date, priority (1 high to 3 low), notes, make it part of "
                 "another card (parent) or blocked by one (blocked_by).", task_update, TaskUpdate, risk="write",
                 summary=lambda a: f"update T{a.get('id')}"),
            Tool("task_split", "Split a card that's too big for one go into smaller cards; it stays as their parent "
                 "and finishes when the last one does.", task_split, TaskSplit, risk="write",
                 summary=lambda a: f"split T{a.get('id')}"),
            Tool("task_done", "Complete a card with what came of it, and the file it produced if any.", task_done,
                 TaskDone, risk="write", summary=lambda a: f"complete T{a.get('id')}"),
            Tool("task_ask", "You need their input or decision to go on with a card: it waits on them and they get "
                 "the question.", task_ask, TaskAsk, risk="write", summary=lambda a: f"ask about T{a.get('id')}"),
            Tool("task_list", "The board: open cards (or a project's, a status, or include done), with projects.",
                 task_list, TaskList),
        ]


class TaskAdd(BaseModel):
    title: str = Field(description="What to do, short and concrete")
    project: str = Field("", description="The goal it serves, in a few words, the same each time (e.g. AHP)")
    notes: str = ""
    status: str = Field("todo", description="backlog, todo, doing or waiting")
    owner: str = Field("agent", description="agent: you do it; user: they do it")
    due: str = Field("", description="YYYY-MM-DD if there is one")
    priority: int = Field(2, ge=1, le=3, description="1 high, 2 normal, 3 low")
    parent: str = Field("", description="The card it's part of, e.g. T4")
    blocked_by: str = Field("", description="The card that has to be done first, e.g. T3")


class TaskUpdate(BaseModel):
    id: str = Field(description="The card, e.g. T12")
    title: str | None = None
    project: str | None = None
    notes: str | None = Field(None, description="Replaces the notes; keep what still matters")
    status: str | None = Field(None, description="backlog, todo, doing, waiting, done or dropped")
    owner: str | None = Field(None, description="agent or user")
    due: str | None = None
    priority: int | None = Field(None, ge=1, le=3)
    parent: str | None = None
    blocked_by: str | None = Field(None, description="A card id, or empty to unblock")


class TaskSplit(BaseModel):
    id: str
    parts: list[str] = Field(description="The smaller tasks, in order")


class TaskDone(BaseModel):
    id: str
    result: str = Field(description="What came of it, in a sentence")
    artifact: str = Field("", description="The file it produced, e.g. projects/ahp/2026-10-26 vps.md")


class TaskAsk(BaseModel):
    id: str
    question: str = Field(description="Exactly what you need from them")


class TaskList(BaseModel):
    project: str = ""
    status: str = ""
    include_done: bool = False
