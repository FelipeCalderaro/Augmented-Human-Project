"""The flow bus behind Settings → Flow: bounded, published live, never breaks the caller, fed by the real paths."""
import asyncio
import types

from ah import flow
from ah.agent import context


def test_flow_bus_keeps_the_latest_and_publishes(monkeypatch):
    got = []
    monkeypatch.setattr(flow, "RECENT", flow.deque(maxlen=3))
    flow.connect(lambda kind, **ev: got.append((kind, ev["src"], ev["dst"])))
    for i in range(5):
        flow.emit(f"sense:s{i}", "context", "x" * 500)
    assert len(flow.RECENT) == 3 and flow.RECENT[-1]["src"] == "sense:s4" and len(flow.RECENT[-1]["what"]) == 160
    assert got[-1] == ("flow", "sense:s4", "context")

    def broken(kind, **ev):
        raise RuntimeError("viewer gone")
    flow.connect(broken)
    flow.emit("agent", "tools", "x")  # must not raise: the watched system never breaks for its watcher
    flow.connect(None)


def test_no_thinking_while_gaming_unless_asked():
    from ah.agent.core import Agent
    from ah.config import Config
    from ah.persona import Persona
    cfg = Config()
    a = Agent(cfg, None, Persona(id="t", name="T", soul="s"))
    think = lambda ch: a.request("s", ch, "hi", [{"role": "user", "content": "hi"}])["chat_template_kwargs"]  # noqa: E731
    assert think("telegram") == {} and think("voice") == {"enable_thinking": False}  # desk: thinks (not voice)
    a.gaming = lambda: True
    assert think("telegram") == {"enable_thinking": False}  # a game shares the GPU: lighter replies
    cfg.games.think_while_gaming = True
    assert think("telegram") == {}


def test_sense_refresh_reports_into_the_flow(monkeypatch):
    seen = []
    monkeypatch.setattr(flow, "emit", lambda src, dst, what="", ok=True: seen.append((src, dst, ok)))

    async def _weather(core): return "2 alerts"
    async def _money(core): raise RuntimeError("401")
    core = types.SimpleNamespace()
    asyncio.run(context.refresh(core, _weather))
    asyncio.run(context.refresh(core, _money))
    assert seen == [("sense:weather", "context", True), ("sense:money", "context", False)]
