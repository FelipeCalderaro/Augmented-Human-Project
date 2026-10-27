"""The run loop with a scripted model: approvals, the commit gate, the claimed-action check, validation."""
import asyncio
import json
from datetime import datetime, timedelta

from pydantic import BaseModel

from ah.agent import memory
from ah.agent.calendar import free_slots
from ah.agent.core import Agent
from ah.agent.jobs import next_run
from ah.agent.tools import Tool
from ah.config import Config
from ah.persona import Persona


class Script:
    """Stands in for the LLM client: each call to stream_chat plays the next scripted step."""

    def __init__(self, *steps):
        self.steps, self.bodies = list(steps), []

    async def stream_chat(self, body, read_timeout=None, source=None):
        self.bodies.append(body)
        step = self.steps.pop(0)
        if isinstance(step, str):
            yield {"choices": [{"delta": {"content": step}}]}
        else:
            name, args = step
            yield {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "c1", "function": {"name": name, "arguments": json.dumps(args)}}]}}]}


class Args(BaseModel):
    n: int


def agent_with(script, **tools) -> Agent:
    a = Agent(Config(), script, Persona(id="t", name="T", soul="You are T."))
    a.register(*tools.values())
    return a


async def collect(gen, on_approval=None):
    out = []
    async for ev in gen:
        out.append(ev)
        if ev.type == "approval_request" and on_approval:
            on_approval(ev.data)
    return out


def test_destructive_waits_for_approval():
    calls = []

    async def boom(n):
        calls.append(n)
        return "boom-ran"

    for answer in (True, False):
        calls.clear()
        script = Script(("boom", {"n": 1}), "ok")
        a = agent_with(script, boom=Tool("boom", "x", boom, Args, risk="destructive"))
        evs = asyncio.run(collect(a.run("s", "go", "text"), lambda d: a.resolve(d["id"], answer)))
        assert [e.type for e in evs].count("approval_request") == 1
        assert calls == ([1] if answer else [])
        tool_result = script.bodies[1]["messages"][-1]["content"]
        assert ("boom-ran" in tool_result) == answer


def test_gate_runs_before_side_effects_only():
    gated = []

    async def gate():
        gated.append(1)

    async def write(n):
        return "written"

    async def read(n):
        return "read"

    a = agent_with(Script(("r", {"n": 1}), ("w", {"n": 2}), "ok"),
                   r=Tool("r", "x", read, Args), w=Tool("w", "x", write, Args, risk="write"))
    asyncio.run(collect(a.run("s", "go", "text", gate=gate)))
    assert gated == [1]  # the read tool didn't wait; the write did


def test_claim_without_tool_is_challenged_once():
    async def join():
        return "joined"

    script = Script("I will join your Discord channel now.", ("join_call", {}), "Joined.")
    a = agent_with(script, j=Tool("join_call", "x", join, risk="write"))
    evs = asyncio.run(collect(a.run("s", "join discord", "voice")))
    assert any(e.type == "tool_completed" and e.data["ok"] for e in evs)
    assert any("System note" in (m.get("content") or "") for m in script.bodies[1]["messages"])


def test_invalid_args_go_back_to_the_model():
    async def f(n):
        return "x"

    script = Script(("f", {"n": "not a number"}), "sorry")
    a = agent_with(script, f=Tool("f", "x", f, Args))
    asyncio.run(collect(a.run("s", "go", "text")))
    assert "Invalid arguments" in script.bodies[1]["messages"][-1]["content"]


def test_memory_rejects_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DATA", tmp_path)
    ok, _ = asyncio.run(memory.memory_add("memory", "my password is hunter2"))
    assert not ok
    ok, _ = asyncio.run(memory.memory_add("user", "Likes green tea"))
    assert ok and "green tea" in (tmp_path / "memory" / "USER.md").read_text("utf-8")


def test_next_run():
    t = datetime(2026, 10, 19, 10, 0)  # a Monday
    assert next_run("daily", {"time": "09:00"}, t) == datetime(2026, 10, 20, 9, 0)
    assert next_run("weekdays", {"time": "09:00"}, datetime(2026, 10, 23, 10, 0)) == datetime(2026, 10, 26, 9, 0)
    assert next_run("weekly", {"time": "18:30", "days": ["thu"]}, t) == datetime(2026, 10, 22, 18, 30)
    assert next_run("monthly", {"time": "08:00", "day": 1}, t) == datetime(2026, 11, 1, 8, 0)
    assert next_run("interval", {"every_minutes": 30}, t) == t + timedelta(minutes=30)
    assert next_run("at", {"at": "2026-10-19T09:00"}, t) is None  # already passed


def test_free_slots():
    d = lambda h: datetime(2026, 10, 20, h).astimezone()
    busy = [(d(10), d(11)), (d(13), d(15))]
    assert free_slots(busy, d(9), d(17), 60) == [(d(9), d(10)), (d(11), d(13)), (d(15), d(17))]
    assert free_slots(busy, d(9), d(17), 150) == []  # no gap is 2.5 h long
