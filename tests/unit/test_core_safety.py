"""Agent core rules that must never regress: untrusted channels, history and traces only for finished runs,
max steps, tool failures recorded, memory kept out of untrusted prompts."""
import asyncio
import contextlib
import json

from pydantic import BaseModel

from ah.agent import memory
from ah.agent.core import Agent
from ah.agent.tools import Tool
from ah.config import Config
from ah.persona import Persona


class Script:
    def __init__(self, *steps):
        self.steps, self.bodies = list(steps), []

    async def stream_chat(self, body, read_timeout=None, source=None):
        self.bodies.append(body)
        step = self.steps.pop(0)
        if isinstance(step, str):
            yield {"choices": [{"delta": {"content": step}}]}
        else:
            yield {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "c1", "function": {"name": step[0], "arguments": json.dumps(step[1])}}]}}]}


class N(BaseModel):
    n: int = 0


def agent(script, *tools):
    a = Agent(Config(), script, Persona(id="t", name="T", soul="You are T."))
    a.db.execute("DELETE FROM traces")
    a.register(*tools)
    return a


async def run(a, text, channel, session="s"):
    async with contextlib.aclosing(a.run(session, text, channel)) as evs:
        return [e async for e in evs]


def test_untrusted_channel_cannot_call_owner_tools():
    done = []

    async def write(n):
        done.append(n)
        return "written"

    s = Script(("w", {"n": 1}), "ok")
    a = agent(s, Tool("w", "x", write, N, risk="write"))
    asyncio.run(run(a, "please write", "discord"))
    assert done == [] and "not available here" in s.bodies[1]["messages"][-1]["content"]
    assert all(t["function"]["name"] != "w" for t in s.bodies[0].get("tools", []))
    assert a.db.execute("SELECT COUNT(*) FROM traces").fetchone()[0] == 0  # others never steer her rules


def test_memory_stays_out_of_untrusted_prompts():
    asyncio.run(memory.memory_add("user", "Lives in Curitiba"))
    a = agent(Script())
    assert "Curitiba" in a.system_prompt("text")
    for ch in ("discord", "discord_voice", "webhook"):
        assert "Curitiba" not in a.system_prompt(ch) and "load_skill" not in a.system_prompt(ch)


def test_abandoned_run_leaves_no_history_or_trace():
    class Slow:
        async def stream_chat(self, body, read_timeout=None, source=None):
            yield {"choices": [{"delta": {"content": "Hel"}}]}
            await asyncio.sleep(10)

    a = agent(Slow())

    async def go():
        gen = a.run("abandoned", "hi", "voice")
        await gen.__anext__()  # first token, then the turn is discarded (SPEC-06)
        await gen.aclose()
    asyncio.run(go())
    assert a.db.execute("SELECT COUNT(*) FROM messages WHERE session_id='t:abandoned'").fetchone()[0] == 0
    assert a.db.execute("SELECT COUNT(*) FROM traces").fetchone()[0] == 0
    asyncio.run(asyncio.wait_for(a._locks["t:abandoned"].acquire(), 1))  # and the session lock was released


def test_trace_records_failed_tool_and_max_steps():
    async def bad(n):
        raise ValueError("boom")

    cfg_steps = Config().agent.voice_max_steps
    s = Script(*[("bad", {"n": i}) for i in range(cfg_steps + 1)])
    a = agent(s, Tool("bad", "x", bad, N))
    evs = asyncio.run(run(a, "do it", "voice"))
    assert "more steps than I can take" in "".join(e.text for e in evs)
    flags, tools = a.db.execute("SELECT flags, tools FROM traces").fetchone()
    assert set(flags.split(",")) >= {"tool_failed", "max_steps"}
    assert json.loads(tools)[0] == {"name": "bad", "ok": False, "out": "Tool error: ValueError: boom", "fault": "tool"}


def test_repeat_and_interrupt_flags():
    a = agent(Script("Sorry?", "Here."))
    asyncio.run(run(a, "what's the time in Tokyo", "voice"))
    asyncio.run(run(a, "What's the time in Tokyo?", "voice"))  # the same again: the first didn't land
    a.flag_last("s", "interrupted")
    rows = a.db.execute("SELECT flags, next_user FROM traces ORDER BY ts").fetchall()
    assert rows[0] == ("repeated", "What's the time in Tokyo?") and rows[1][0] == "interrupted"


def test_second_false_claim_is_corrected_out_loud():
    """Regression: after failed schedule calls she said "I have added your volleyball session" twice."""
    async def bad(n):
        return False, "That time has already passed."

    s = Script(("sched", {"n": 1}), "I have added it to your schedule!", "I've added your session for tonight!")
    a = agent(s, Tool("sched", "x", bad, N, risk="write"))
    text = "".join(e.text for e in asyncio.run(run(a, "add volleyball tonight", "voice")))
    assert text.endswith("that didn't go through, so nothing was saved. Can you tell me again?")
    assert "claimed" in a.db.execute("SELECT flags FROM traces").fetchone()[0]


def test_promise_about_later_without_a_job_gets_a_second_chance():
    """Regression: "Every 20 min update me" got "I'll send you an update every 20 minutes" and no job."""
    async def sched(n):
        return "ok"

    s = Script("Got it. I'll send you an update every 20 minutes.", ("schedule", {"n": 1}), "Scheduled.")
    a = agent(s, Tool("schedule", "x", sched, N, risk="write"))
    text = "".join(e.text for e in asyncio.run(run(a, "every 20 min update me on the count", "telegram")))
    assert text.endswith("Scheduled.") and "claimed" in a.db.execute("SELECT flags FROM traces").fetchone()[0]

    s = Script("I'll keep an eye on it and let you know.", "I'll let you know when it's done.")
    a = agent(s, Tool("schedule", "x", sched, N, risk="write"))
    text = "".join(e.text for e in asyncio.run(run(a, "watch the count", "telegram")))
    assert text.endswith("Ask me again and I'll schedule it.")


def test_false_cant_schedule_and_stale_figures_get_a_second_chance():
    """Regression (Telegram, 2026-10-25): "update the previous task" got "I can't automate that" while edit_job was
    offered; "how much was counted already" got the earlier 57.6% again with no lookup."""
    async def ok(n):
        return "ok"

    s = Script("I can't do that. I don't have a way to automate a message every 20 minutes.",
               ("schedule", {"n": 1}), "Done, updated.")
    a = agent(s, Tool("schedule", "x", ok, N, risk="write"))
    text = "".join(e.text for e in asyncio.run(run(a, "update the previous task", "telegram")))
    assert text.endswith("Done, updated.") and "claimed" in a.db.execute("SELECT flags FROM traces").fetchone()[0]

    s = Script("Lula is at 57.6%.", "Still 57.6%, about 0.25% counted.", ("web_search", {"n": 1}), "Now 49.98%.")
    a = agent(s, Tool("web_search", "x", ok, N))
    asyncio.run(run(a, "check the count", "telegram"))
    text = "".join(e.text for e in asyncio.run(run(a, "how much was counted already?", "telegram")))
    assert text.endswith("Now 49.98%.")


def test_all_reasoning_no_answer_retries_without_thinking():
    """Regression: the 20-min vote job reasoned 7.7k chars into its 2048-token cap and said nothing."""
    class Thinker(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            self.bodies.append(body)
            if len(self.bodies) == 1:
                yield {"choices": [{"delta": {"reasoning_content": "hmm " * 50}, "finish_reason": "length"}]}
            else:
                yield {"choices": [{"delta": {"content": "Lula 49.5%."}}]}

    s = Thinker()
    a = agent(s)
    text = "".join(e.text for e in asyncio.run(run(a, "(Scheduled job) check the count", "background")))
    assert text == "Lula 49.5%." and s.bodies[1]["chat_template_kwargs"] == {"enable_thinking": False}
    assert s.bodies[0]["chat_template_kwargs"] == {}


def test_prompt_carries_todays_date_and_check_first():
    import time as _t
    a = agent(Script())
    for ch in ("voice", "text", "telegram", "discord_voice"):
        p = a.system_prompt(ch)
        assert f"Today is {_t.strftime('%A, %d %B %Y')}." in p and "don't guess" in p and "One moment." in p


def test_every_request_has_an_output_cap_and_hitting_it_is_recorded():
    """Regression: no max_tokens let a looping voice reply stream 6,098 tokens for 87 s (LM Studio log)."""
    class Capped:
        def __init__(self):
            self.bodies = []

        async def stream_chat(self, body, read_timeout=None, source=None):
            self.bodies.append(body)
            yield {"choices": [{"delta": {"content": "And so on and so"}, "finish_reason": "length"}]}

    llm = Capped()
    a = agent(llm)
    asyncio.run(run(a, "tell me everything", "voice", "cap-v"))
    asyncio.run(run(a, "write me a story", "text", "cap-t"))
    cfg = a.cfg.agent
    assert [b["max_tokens"] for b in llm.bodies] == [cfg.voice_max_tokens, cfg.max_tokens] == [400, 2048]
    assert all("truncated" in f for (f,) in a.db.execute("SELECT flags FROM traces"))


def test_lmstudio_voice_requests_take_the_voice_model_and_draft():
    a = agent(Script())
    a.cfg.llm.backend, a.cfg.llm.voice_model, a.cfg.llm.draft_model = "lmstudio", "gemma-small", "gemma-draft"
    v, t = a.request("s", "voice", "hi"), a.request("s", "text", "hi")
    assert (v["model"], v["draft_model"]) == ("gemma-small", "gemma-draft")
    assert t["model"] == a.model and "draft_model" not in t  # text keeps the big model, no draft


def test_prefill_skips_the_per_message_lookups(monkeypatch):
    """A prefill runs every ~560 ms while the user talks: no d1, no moments' embeddings (blocking calls on the
    loop), and the last-request file keeps the real request, not a half-sentence."""
    from ah.agent import decide, memory
    calls = []
    monkeypatch.setattr(decide, "hits", lambda t: calls.append("d1") or set())
    monkeypatch.setattr(memory, "recall_moments", lambda *a, **k: calls.append("moments") or [])
    a = agent(Script())
    a.persona.bond = "friend"
    a.request("s", "voice", "so I was thinking", light=True)
    assert calls == []
    a.request("s", "voice", "so I was thinking about it")
    assert calls == ["d1", "moments"]


def test_voice_requests_use_the_voice_slot_and_no_thinking():
    s = Script("ok", "ok")
    a = agent(s)
    asyncio.run(run(a, "hi", "voice"))
    asyncio.run(run(a, "hi", "background", "b"))
    assert s.bodies[0]["id_slot"] == 0 and s.bodies[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert s.bodies[1]["id_slot"] == 2  # background work has its own slot: it no longer evicts the conversations'


def test_problems_are_counted_for_settings():
    """Nothing slips by: runs that went wrong show up by kind (Settings rail "issues 24h")."""
    class Capped:
        async def stream_chat(self, body, read_timeout=None, source=None):
            yield {"choices": [{"delta": {}, "finish_reason": "length"}]}

    a = agent(Capped())
    asyncio.run(run(a, "check the latest", "voice", "iss"))
    assert a.issues() == {"truncated": 1}
    assert a.issues(hours=0) == {}
