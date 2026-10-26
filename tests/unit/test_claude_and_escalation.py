"""ask_claude runs on the subscription token only and always asks; an urgent unanswered message becomes a call."""
import asyncio
import json
import time
import types

from ah.agent import claude_code, desk, initiative
from ah.config import Config


def test_ask_claude_uses_the_subscription_token_never_api_credits(monkeypatch, tmp_path):
    cfg = Config()
    cfg.paths.workspace = str(tmp_path)
    seen = {}

    class Proc:
        async def communicate(self):
            return json.dumps({"is_error": False, "result": "42"}).encode(), b""

    async def spawn(*args, **kw):
        seen.update(args=args, env=kw["env"], cwd=kw["cwd"])
        return Proc()

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-paid")  # must never reach the CLI: it would bill API credits
    monkeypatch.setattr(claude_code, "executable", lambda p: "claude.exe")
    monkeypatch.setattr(claude_code.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(claude_code.config, "secret", lambda k: "")
    assert not asyncio.run(claude_code.ask(cfg, "hi"))[0]  # no token: refuses, says how to connect
    monkeypatch.setattr(claude_code.config, "secret", lambda k: "oauth-token" if k == "CLAUDE_CODE_OAUTH_TOKEN" else "")
    assert asyncio.run(claude_code.ask(cfg, "what is 6x7", files=True)) == (True, "42")
    assert seen["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth-token" and "ANTHROPIC_API_KEY" not in seen["env"]
    assert "--permission-mode" in seen["args"] and "acceptEdits" in seen["args"] and "--model" in seen["args"]
    tool = claude_code.tools(types.SimpleNamespace(cfg=cfg))[0]
    assert tool.risk == "outbound" and tool.meta["always_ask"] and "voice" not in tool.channels
    assert "subscription" in tool.describe({"task": "x"})


def test_urgent_unanswered_message_becomes_a_call(monkeypatch):
    calls = []

    async def call_owner(core, reason, via="telegram"):
        calls.append(reason)
        return True, "Calling"

    monkeypatch.setattr(desk, "call_owner", call_owner)
    db = types.SimpleNamespace(execute=lambda *a: types.SimpleNamespace(fetchone=lambda: None))
    core = types.SimpleNamespace(cfg=Config(), agent=types.SimpleNamespace(db=db))
    ini = initiative.Initiative(core)
    monkeypatch.setattr(initiative, "paused", lambda now=None: False)

    monkeypatch.setattr(desk, "presence", lambda core: {"at_pc": True})
    assert asyncio.run(ini.escalate("storm", time.time(), wait_s=0)) == "back at the PC" and not calls
    monkeypatch.setattr(desk, "presence", lambda core: {"at_pc": False})
    monkeypatch.setattr(ini, "answered", lambda a, b: True)
    assert asyncio.run(ini.escalate("storm", time.time(), wait_s=0)) == "answered" and not calls
    monkeypatch.setattr(ini, "answered", lambda a, b: False)
    assert asyncio.run(ini.escalate("A thunderstorm is coming.", time.time(), wait_s=0)) == "called"
    assert "A thunderstorm is coming." in calls[0]
