"""BR-05 through the bridge: the reply says the question and stops (Hold); after the owner's answer the rest of
the run continues as plain text, with the tool run only on a yes."""
import asyncio
import json

from ah.agent.core import Agent
from ah.agent.tools import Tool
from ah.config import Config
from ah.persona import Persona
from ah.voice.bridge_llm import AgentBridgeLLM, Hold


class Script:
    def __init__(self, *steps):
        self.steps = list(steps)

    async def stream_chat(self, body, read_timeout=None, source=None):
        step = self.steps.pop(0)
        if isinstance(step, str):
            yield {"choices": [{"delta": {"content": step}}]}
        else:
            yield {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "c1", "function": {"name": step[0], "arguments": json.dumps(step[1])}}]}}]}


class FakeVoice:
    lang, working, last_tool, phone_ask, t_commit = "en-US", False, "", None, 0.0
    committed = asyncio.Event()

    def __init__(self):
        self.held = []

    def gate(self):
        async def ok():
            return None
        return ok

    def away(self):
        return False

    def hold_approval(self, approval, rest):
        self.held.append((approval, rest))


def run_case(answer: bool):
    deleted = []

    async def delete(event_id: str):
        deleted.append(event_id)
        return "deleted"

    from pydantic import BaseModel

    class Args(BaseModel):
        event_id: str

    agent = Agent(Config(), Script(("delete_event", {"event_id": "e1"}), "All done."), Persona(id="v", name="V", soul="x"))
    agent.register(Tool("delete_event", "Delete", delete, Args, risk="destructive",
                        summary=lambda a: "Delete 'Dentist'"))
    voice = FakeVoice()
    bridge = AgentBridgeLLM(agent, "desktop-voice", voice=voice)

    async def main():
        said = []
        inner = bridge.pieces("delete the dentist", "r1")
        async for item in inner:
            if isinstance(item, Hold):
                approval = item.approval
                break
            said.append(item)
        agent.resolve(approval["id"], answer)  # what on_turn does with "yes" / "no"
        rest = [t async for t in bridge.continuation(inner)]
        return "".join(said), "".join(rest)

    said, rest = asyncio.run(asyncio.wait_for(main(), 5))
    return said, rest, deleted


def test_yes_runs_the_tool():
    said, rest, deleted = run_case(True)
    assert "I need your OK to: Delete 'Dentist'. This can't easily be undone. Yes or no?" in said
    assert deleted == ["e1"] and "All done." in rest


def test_no_skips_it():
    said, rest, deleted = run_case(False)
    assert deleted == [] and "All done." in rest


def test_filler_only_for_a_committed_turn_that_is_still_silent():
    """Sub-second replies: a committed turn with no text after agent.filler_ms gets a short "Hmm." first;
    a fast reply, or a preemptive run nobody committed to, gets none."""
    import time

    class Slow(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            await asyncio.sleep(self.delay)
            yield {"choices": [{"delta": {"content": "I am here."}}]}

    def said(delay, commit):
        llm = Slow()
        llm.delay = delay
        agent = Agent(Config(), llm, Persona(id="v", name="V", soul="x"))
        agent.cfg.agent.filler_ms = 200
        voice = FakeVoice()
        voice.committed = asyncio.Event()

        async def main():
            if commit:
                voice.committed.set()
                voice.t_commit = time.monotonic()
            return "".join([t async for t in AgentBridgeLLM(agent, "s", voice=voice).pieces("hi", "r")])
        return asyncio.run(asyncio.wait_for(main(), 5))

    from ah.voice.bridge_llm import FILLERS
    slow = said(0.5, commit=True)
    assert slow.endswith("I am here.") and any(slow.startswith(f + " ") for f in FILLERS["en"])
    assert said(0.05, commit=True) == "I am here."  # fast enough: no filler
    assert said(0.5, commit=False) == "I am here."  # preemptive, not committed: no filler


def test_an_empty_reply_asks_again_instead_of_silence():
    """Regression: a run cut at its token cap with nothing said left the user in silence ("it ignores me")."""
    from ah.voice.bridge_llm import EMPTY

    class Nothing(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            yield {"choices": [{"delta": {}, "finish_reason": "length"}]}

    agent = Agent(Config(), Nothing(), Persona(id="v", name="V", soul="x"))
    voice = FakeVoice()
    voice.committed = asyncio.Event()

    async def main():
        return "".join([t async for t in AgentBridgeLLM(agent, "s", voice=voice).pieces("check the latest", "r")])
    assert asyncio.run(asyncio.wait_for(main(), 5)) == EMPTY["en"]
