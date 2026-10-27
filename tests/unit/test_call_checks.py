"""Calls end only with the user's say-so (or a long silence); unanswered approvals become an urgent Telegram call."""
import asyncio
import types

from ah import main
from ah.channels.userbot import Userbot


def test_end_call_hangs_up_on_a_goodbye_and_otherwise_asks_first():
    ub = object.__new__(Userbot)
    ub.in_call, ub.confirm_hangup, ub.hang_up_after, ub.reply_lock = True, False, False, asyncio.Lock()
    ub.last_text = "ok, and what about tomorrow?"
    assert ub.end_call().startswith("Not hung up yet") and ub.confirm_hangup and not ub.hang_up_after
    ub.confirm_hangup, ub.last_text = False, "great, thanks, bye"

    async def go():
        ub.hang_up = lambda: asyncio.sleep(0)
        await ub.reply_lock.acquire()  # its goodbye is still being spoken: hang up after it
        return ub.end_call()
    assert asyncio.run(go()).startswith("Hanging up") and ub.hang_up_after


def test_unanswered_approval_calls_on_telegram_and_a_quick_answer_doesnt(monkeypatch):
    monkeypatch.setattr(main, "APPROVAL_ESCALATE_S", 0.05)
    calls = []

    async def call_owner(core, reason, via="telegram"):
        calls.append(reason)
        return True, "Calling"
    from ah.agent import desk
    monkeypatch.setattr(desk, "call_owner", call_owner)

    async def go(answer_after):
        core = object.__new__(main.Core)
        fut = asyncio.get_running_loop().create_future()
        core.agent = types.SimpleNamespace(approvals={"a1": types.SimpleNamespace(future=fut, tool="send_email")})
        core.voice = None
        ub = types.SimpleNamespace(in_call=False, pending=None)
        asyncio.get_running_loop().call_later(answer_after, fut.set_result, True)
        await core._escalate({"id": "a1", "summary": "I'm working on: the report. I need your OK to: send it"}, ub)
        return ub.pending
    assert asyncio.run(go(0.01)) is None and calls == []  # answered in time: no call
    assert asyncio.run(go(0.2))["id"] == "a1"  # its yes / no in the call answers it
    assert len(calls) == 1 and calls[0].startswith("Sorry to call, it's urgent") and "send it" in calls[0]
