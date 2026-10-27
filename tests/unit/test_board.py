"""The board: cards per project that the agent plans, splits, moves, asks about and completes; its background work
closes its own card; the user sees the same cards (and waiting approvals) in Settings."""
import asyncio
import types

from ah.agent import desk
from ah.agent.board import Board

from test_jobs import make


def board():
    jobs, sent = make("Compared three VPS plans; Hetzner CAX21 wins.")
    core = jobs.core
    core.jobs, core.board = jobs, Board(core)
    core.events = types.SimpleNamespace(published=[], publish=lambda kind, **kw: core.events.published.append(kind))
    return core, {t.name: t.fn for t in core.board.tools()}, sent


def test_cards_split_finish_parent_and_unblock():
    core, t, _ = board()
    b = core.board
    assert asyncio.run(t["task_add"]("Move AHP to a VPS", project="AHP", priority=1))[0]
    ok, out = asyncio.run(t["task_split"]("T1", ["Pick a plan", "Create the server", "Deploy ah-core"]))
    assert ok and out.endswith("T2, T3, T4.") and b.get(1)["status"] == "doing"  # its parts are the plan now
    asyncio.run(t["task_update"]("T4", blocked_by="T3", status="waiting"))
    asyncio.run(t["task_done"]("T2", "Hetzner CAX21", "projects/ahp/vps.md"))
    assert b.get(2)["artifact"] == "projects/ahp/vps.md" and "Done: Hetzner CAX21" in b.get(2)["notes"]
    asyncio.run(t["task_done"]("T3", "server up"))
    assert b.get(4)["status"] == "todo" and b.get(4)["blocked_by"] is None  # freed when its blocker finished
    asyncio.run(t["task_done"]("T4", "deployed"))
    assert b.get(1)["status"] == "done"  # the last part finished the parent
    assert not asyncio.run(t["task_update"]("T9", status="done"))[0]
    assert not asyncio.run(t["task_update"]("T1", status="someday"))[0]  # only real columns
    assert "board" in core.events.published  # Settings refreshes live


def test_asking_the_user_moves_the_card_to_waiting_and_messages_them(monkeypatch):
    core, t, _ = board()
    asked = []

    async def message_owner(core, text, voice=False, silent=False):
        asked.append(text)
        return "Telegram"
    monkeypatch.setattr(desk, "message_owner", message_owner)
    asyncio.run(t["task_add"]("Pick a VPS plan", project="AHP"))
    ok, out = asyncio.run(t["task_ask"]("T1", "Under $10 a month, or is 8 GB worth $12?"))
    card = core.board.get(1)
    assert ok and card["status"] == "waiting" and card["owner"] == "user" and "Asked:" in card["notes"]
    assert asked and "T1" in asked[0] and "$10" in asked[0]


def test_delegated_work_gets_a_card_that_closes_itself():
    core, t, sent = board()

    async def go():
        await core.jobs.delegate("(On your own initiative, because: a goal is due.) Compare VPS plans for AHP")
        assert core.board.get(1)["status"] == "doing"  # visible while it runs
        w = asyncio.create_task(core.jobs._worker())
        for _ in range(200):
            if core.board.get(1)["status"] == "done":
                break
            await asyncio.sleep(0.01)
        w.cancel()
    asyncio.run(go())
    card = core.board.get(1)
    assert card["title"].startswith("a goal is due.) Compare VPS") or "Compare VPS" in card["title"]
    assert card["status"] == "done" and "Hetzner CAX21 wins" in card["notes"]


def test_board_in_the_now_note_and_task_list():
    core, t, _ = board()
    asyncio.run(t["task_add"]("Pick a VPS plan", project="AHP", status="doing"))
    asyncio.run(t["task_add"]("Send the workshop the car photos", owner="user", status="waiting"))
    asyncio.run(t["task_add"]("Voice clip for Kana", project="Personas"))
    s = core.board.summary()
    assert "doing T1 Pick a VPS plan (AHP)" in s and "waiting on them or blocked T2" in s and "next T3" in s
    listing = asyncio.run(t["task_list"]())
    assert listing.startswith("Projects: AHP, Personas") and "T2 [waiting]" in listing and "theirs" in listing
    assert "T3" in asyncio.run(t["task_list"](project="personas")) and "T1" not in asyncio.run(t["task_list"](project="personas"))
