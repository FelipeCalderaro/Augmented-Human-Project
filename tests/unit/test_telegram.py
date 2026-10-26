"""Telegram channel without the network: who is answered, and approvals by button (TEL-01, TEL-04)."""
import asyncio
import types

from ah.agent.core import AgentEvent
from ah.channels.telegram import Telegram
from ah.config import Config


class FakeAgent:
    def __init__(self):
        self.resolved = []

    async def run(self, session, text, channel):
        yield AgentEvent("text_delta", f"echo: {text}")
        yield AgentEvent("done")

    def resolve(self, aid, yes, always=False):
        self.resolved.append((aid, yes) + (("always",) if always else ()))
        return True


def bot(owner=""):
    cfg = Config()
    cfg.telegram.owner_id = owner
    core = types.SimpleNamespace(cfg=cfg, agent=FakeAgent(), voice=None)
    t = Telegram(core, "token")
    t.sent = []

    async def call(method, data=None, timeout=30):
        t.sent.append((method, data))
        return {}

    t.call = call
    return t


def msg(sender, text):
    return {"message": {"from": {"id": sender}, "chat": {"id": sender}, "text": text}}


def test_first_contact_tells_the_user_their_id():
    t = bot()
    asyncio.run(t._handle(msg(42, "hi")))
    assert "42" in t.sent[0][1]["text"]


def test_only_the_owner_is_answered():
    t = bot(owner="42")
    asyncio.run(t._handle(msg(7, "hi")))
    assert t.sent == []  # a stranger: ignored
    asyncio.run(t._handle(msg(42, "hello")))
    assert ("sendMessage", {"chat_id": 42, "text": "echo: hello"}) in t.sent


def test_approval_buttons_only_count_for_the_owner():
    t = bot(owner="42")
    q = lambda who: {"callback_query": {"id": "q", "from": {"id": who}, "data": "ap:abc:y"}}
    asyncio.run(t._handle(q(7)))
    assert t.core.agent.resolved == []
    asyncio.run(t._handle(q(42)))
    assert t.core.agent.resolved == [("abc", True)]
    asyncio.run(t._handle({"callback_query": {"id": "q", "from": {"id": 42}, "data": "ap:def:a"}}))  # "Always"
    assert t.core.agent.resolved[-1] == ("def", True, "always")
