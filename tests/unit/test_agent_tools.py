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


def test_stop_ends_a_run_mid_stream_and_background_waits_for_voice():
    import time

    from ah.agent import llm_client

    class Long(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            self.bodies.append(body)
            for i in range(50):
                if i == 3:
                    a.stopped_at = time.perf_counter()  # the console's Stop, mid-reply
                yield {"choices": [{"delta": {"content": f"w{i} "}}]}

    a = agent_with(Long())
    evs = asyncio.run(collect(a.run("s", "talk", "text")))
    said = "".join(e.text for e in evs if e.type == "text_delta")
    assert said == "w0 w1 w2 " and evs[-1].type == "done"  # stopped, and what was said is kept

    async def race():
        order = []
        llm_client.speaking = 1
        waiting = asyncio.create_task(llm_client.LlamaClient("http://x")._yield_to_voice("background"))
        await asyncio.sleep(0.25)
        order.append("voice done")
        llm_client.speaking = 0
        await waiting
        order.append("background went")
        return order
    assert asyncio.run(race()) == ["voice done", "background went"]


def test_every_model_call_leads_with_the_reply_language():
    """Portuguese got Portuguese back: the rule sat after the persona, and complete() had no system prompt at all."""
    class Capture(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            self.bodies.append(body)
            yield {"choices": [{"delta": {"content": "ok"}}]}

    a = agent_with(Capture())
    a.cfg.general.reply_language, a.cfg.general.user_name = "en-US", "Felipe"
    for ch in ("voice", "text", "telegram", "discord_voice", "background"):
        assert a.system_prompt(ch).startswith("LANGUAGE: you only ever answer in English, no matter which language Felipe")
    asyncio.run(a.complete("summarise this"))
    asyncio.run(a.one_line("say hi"))
    assert all(b["messages"][0]["content"].startswith("LANGUAGE:") for b in a.llm.bodies)
    # and right before their message, where models weigh it most
    assert a.messages("s", "text", "Oi, tudo bem?")[-1]["content"].endswith("(Reply in English.)\nOi, tudo bem?")
    a.cfg.general.reply_language = "pt-BR"
    a._system.clear()
    assert "only ever answer in Brazilian Portuguese" in a.system_prompt("voice")
    # A persona's own "## Language" section won over the rule (2B: "Reply in the language Felipe used").
    a.persona.soul = ("You are T.\n\n## Language\nReply in the language {user_name} used.\n\n## Convictions\n"
                      "Keep promises.\n")
    a._system.clear()
    p = a.system_prompt("text")
    assert "Reply in the language" not in p and "Keep promises." in p and "You are T." in p


def test_mark_me_away_is_done_in_code_not_left_to_the_model():
    """16:22: "mark me as away" at the desk got "that requires administrative access" four times."""
    class Away(BaseModel):
        away: bool
    calls = []

    async def discord_away(away):
        calls.append(away)
        return f"marked {'away' if away else 'back'}."
    a = agent_with(Script("Nice, how was it?", "You're marked away.", "Welcome back."),
                   discord_away=Tool("discord_away", "x", discord_away, Away, risk="write"))
    asyncio.run(collect(a.run("s", "I'm back from lunch", "voice")))
    assert calls == []  # it wasn't on: nothing to switch off
    asyncio.run(collect(a.run("s", "join Discord and mark me as a way", "voice")))  # the recognizer's "a way"
    assert calls == [True] and "Already done for them" in a.llm.bodies[-1]["messages"][-1]["content"]
    asyncio.run(collect(a.run("s", "ok I'm back", "telegram")))
    assert calls == [True, False]


def test_asking_for_a_fresh_start_clears_the_history_before_the_model_sees_it():
    from ah.agent.core import FRESH
    a = agent_with(Script("Old answer.", "Fresh."))
    asyncio.run(collect(a.run("s", "make an animation of the anime", "telegram")))
    asyncio.run(collect(a.run("s", "No need, clean up your context", "telegram")))
    sent = a.llm.bodies[-1]["messages"]
    assert not any("animation" in str(m.get("content")) for m in sent)  # the old request is gone
    assert all(FRESH.search(s) for s in ("clear the context", "let's start over", "limpa o contexto", "fresh start"))
    assert not any(FRESH.search(s) for s in ("clear the calendar for tomorrow", "clean up my desktop", "reset my password"))


def test_clearing_survives_a_search_index_out_of_step():
    """2026-10-27: the index held 1,713 of 2,769 messages and every delete failed as "malformed"."""
    a = agent_with(Script("hi"))
    asyncio.run(collect(a.run("s", "hello there", "text")))
    a.db.execute("DROP TRIGGER messages_fts_add")  # messages written while nothing indexed them
    a.db.execute("INSERT INTO messages(session_id, role, content, ts, run_id) VALUES ('t:s', 'user', 'unindexed words', 1, 'x')")
    a.db.execute("INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', 1, 'something else')")
    a.new_session("s")  # must not raise
    assert a.db.execute("SELECT COUNT(*) FROM messages WHERE session_id='t:s'").fetchone()[0] == 0


def test_an_unparsable_cut_tool_call_is_retried_with_room_not_a_failed_run():
    """2026-10-27: a 5,000-character write_file argument, cut by the cap; llama-server answered 500 "Failed to parse
    tool call arguments" and the whole run died."""
    class Cut(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            self.bodies.append(body)
            if len(self.bodies) == 1:
                raise RuntimeError('llama-server 500: {"error":{"message":"Failed to parse tool call arguments as JSON"}}')
                yield  # an async generator
            yield {"choices": [{"delta": {"content": "Here it is."}}]}

    a = agent_with(Cut())
    evs = asyncio.run(collect(a.run("s", "write the report", "telegram")))
    assert evs[-1].type == "done" and a.llm.bodies[1]["max_tokens"] > a.llm.bodies[0]["max_tokens"]


def test_failed_tools_and_no_words_still_tell_the_user():
    async def render(n):
        raise RuntimeError("scene.py:20\nTypeError: next_to() got an unexpected keyword argument 'aligned'")

    a = agent_with(Script(("render", {"n": 1}), " ", " "), render=Tool("render", "x", render, Args, risk="write"))
    evs = asyncio.run(collect(a.run("s", "animate it", "telegram")))
    said = "".join(e.text for e in evs if e.type == "text_delta")
    assert said.strip().startswith("I couldn't finish that: render failed") and "aligned" in said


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
