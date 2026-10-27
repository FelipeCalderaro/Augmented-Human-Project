"""An abandoned run must not keep its session locked (the next turn waited forever)."""
import asyncio
import contextlib

from ah.agent.core import Agent
from ah.config import Config
from ah.persona import Persona


class Slow:
    async def stream_chat(self, body, read_timeout=None, source=None):
        for word in ("one ", "two ", "three "):
            yield {"choices": [{"delta": {"content": word}}]}
            await asyncio.sleep(0.01)


def test_closed_run_releases_the_session():
    agent = Agent(Config(), Slow(), Persona(id="lock", name="L", soul="x"))

    async def main():
        async with contextlib.aclosing(agent.run("s", "hi", "text")) as events:
            async for ev in events:
                if ev.type == "text_delta":
                    break  # the consumer stops between two events, like a cancelled voice reply
        # the next run on the same session must start at once
        out = []
        async for ev in agent.run("s", "again", "text"):
            out.append(ev.type)
        return out

    assert "done" in asyncio.run(asyncio.wait_for(main(), 5))
