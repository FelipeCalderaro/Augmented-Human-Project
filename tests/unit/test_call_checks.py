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


def test_unanswered_approval_calls_then_is_rejected(monkeypatch):
    """5 min unanswered: a call (its own work too). 5 more: rejected. Here 0.2 s stands for 5 min (Windows timers
    tick every ~15 ms, so the gaps are wide)."""
    calls = []

    async def call_owner(core, reason, via="telegram"):
        calls.append(reason)
        return True, "Calling"
    from ah.agent import desk
    monkeypatch.setattr(desk, "call_owner", call_owner)

    async def go(answer_after):
        core = object.__new__(main.Core)
        core.cfg = types.SimpleNamespace(autonomy=types.SimpleNamespace(call_if_unanswered_min=0.2 / 60))
        fut = asyncio.get_running_loop().create_future()
        core.agent = types.SimpleNamespace(approvals={"a1": types.SimpleNamespace(future=fut, tool="start_process")},
                                           resolve=lambda aid, yes: fut.set_result(yes))
        core.voice = None
        ub = types.SimpleNamespace(in_call=False, pending=None)
        if answer_after is not None:
            asyncio.get_running_loop().call_later(answer_after, lambda: fut.done() or fut.set_result(True))
        doing = "(On your own initiative, because: disk almost full.) check the D: drive"
        await core._escalate({"id": "a1", "summary": "start process: dir D:", "doing": doing}, ub)
        await asyncio.sleep(0)  # the call task runs
        return ub.pending, fut.result()
    assert asyncio.run(go(0.05)) == (None, True) and calls == []  # answered in time: no call
    pend, yes = asyncio.run(go(0.3))  # answered after the call: its yes counts
    assert pend["id"] == "a1" and yes and len(calls) == 1 and "start process" in calls[0]
    pend, yes = asyncio.run(go(None))  # never answered: called, then rejected
    assert not yes and len(calls) == 2
