"""Speech-to-speech testbed: MiniCPM-o's reply is spoken unless its first words are HANDOFF (then the agent
answers); a handoff, a barge-in or a failure restarts its conversation from the shared history."""
import asyncio
import base64
import json

import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestServer

from ah.persona import Persona
from ah.voice.s2s import S2S, decide, system_text


def test_decide():
    assert decide("HAND", False) is None  # can't tell yet
    assert decide("HANDOFF", False) == decide(" Handoff.", True) == decide("", True) == "handoff"
    assert decide("Hand", False) is None and decide("Hand me that", False) == "speak"  # a word, not HANDOFF
    assert decide("Hm.", True) == "speak"  # a short answer is still an answer


def test_system_text_has_character_rules_and_history():
    p = Persona(id="c", name="C.C.", soul="You are {name}, and {user_name} is your accomplice.")
    t = system_text(p, "Felipe", [("user", "hi"), ("assistant", "Pizza?")])
    assert "You are C.C., and Felipe is your accomplice." in t and "HANDOFF" in t
    assert t.endswith("Felipe: hi\nYou: Pizza?")


def fake_sidecar(lines):
    async def turn(request):
        seen.append(await request.json())
        resp = web.StreamResponse(headers={"Content-Type": "application/x-ndjson"})
        await resp.prepare(request)
        for text in lines:
            audio = base64.b64encode(np.full(480 * 3, 1000, "<i2").tobytes()).decode()
            await resp.write(json.dumps({"text": text, "audio": audio}).encode() + b"\n")
        await resp.write(b'{"done": true}\n')
        return resp

    seen = []
    app = web.Application()
    app.router.add_post("/turn", turn)
    return app, seen


def run_turn(lines):
    async def go():
        app, seen = fake_sidecar(lines)
        async with TestServer(app) as srv:
            s = S2S.__new__(S2S)
            s.url, s.reset, s.ready = str(srv.make_url("")).rstrip("/"), True, True
            reply = await s.turn(np.zeros(16000, np.float32), "sys", "clip.wav")
            frames = [f async for f in reply.frames()] if reply else []
            return reply, frames, seen, s.reset
    return asyncio.run(asyncio.wait_for(go(), 10))


def test_reply_is_spoken_and_conversation_kept():
    reply, frames, seen, reset = run_turn(["Pizza ", "again, accomplice?"])
    assert seen[0]["reset"] is True and seen[0]["system"] == "sys"
    assert reply.spoken_text() == "Pizza again, accomplice?"
    assert len(frames) == 6 and frames[0].sample_rate == 24000  # 2 pieces x 3 frames of 20 ms
    assert reset is False  # finished cleanly: the next turn continues the same conversation


def test_handoff_goes_to_the_agent():
    reply, frames, _, _ = run_turn(["HAND", "OFF"])
    assert reply is None


def test_router_sends_tool_turns_to_the_agent_first():
    """Regression: asked to HANDOFF by its prompt alone, it answered "what's on my calendar tomorrow?" with a
    made-up meeting."""
    from ah.voice.s2s import needs_agent
    for t in ("C.C., what's on my calendar tomorrow?", "remind me to call mom", "what time is it",
              "play some music", "manda uma mensagem pro Leinad", "check my anime list"):
        assert needs_agent(t), t
    for t in ("Hey C.C., honestly, what do you think about pizza with pineapple?", "how are you?",
              "tell me about yourself", "I'm tired today... no, I mean I'm just tired"):
        assert needs_agent(t) == ("today" in t), t  # "today" still goes to the agent: safe side


def test_recent_catches_up_after_an_id():
    from ah.agent.core import Agent
    from ah.config import Config
    a = Agent(Config(), None, Persona(id="r", name="R", soul="x"))
    a.db.execute("DELETE FROM messages WHERE session_id='r:s'")
    for role, text in (("user", "a"), ("assistant", "b"), ("user", "c")):
        a.note("s", role, text)
    rows = a.recent("s")
    assert [r[1:] for r in rows] == [("user", "a"), ("assistant", "b"), ("user", "c")]
    assert [r[2] for r in a.recent("s", after=rows[0][0])] == ["b", "c"]
