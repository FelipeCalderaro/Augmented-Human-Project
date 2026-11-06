"""Jarvis step 3+: the trust ledger (offer "always" after a clean record, never for destructive, off while paused),
recall over past conversations, the audit log, and the initiative loop (triggers, the gate, the model's call,
learning from what gets ignored)."""
import asyncio
import contextlib
import json
import time
import types

from pydantic import BaseModel

from ah.agent import desk, initiative, memory, phone
from ah.agent.core import Agent
from ah.agent.tools import Tool
from ah.config import Config
from ah.persona import Persona


def test_a_say_that_claims_an_action_is_never_sent():
    """2026-10-27: "I have deleted the newsletters from your inbox" and "I am clearing temporary cache", nothing done."""
    from ah.agent.core import CLAIM, STARTED
    claims = ("Your disk is full. I have deleted the latest email newsletters from your inbox to clear space.",
              "The D: drive is critically low on space; I am clearing temporary cache to free room.")
    fine = ("The D: drive is nearly full; you should archive or delete old files before it crashes.",
            "The weather is hot and UV levels are high, so be careful outside.")
    assert all(CLAIM.search(s) or STARTED.search(s) for s in claims)
    assert not any(CLAIM.search(s) or STARTED.search(s) for s in fine)


class Script:
    def __init__(self, *steps):
        self.steps = list(steps)

    async def stream_chat(self, body, read_timeout=None, source=None):
        step = self.steps.pop(0) if self.steps else "ok"
        if isinstance(step, tuple):
            yield {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "c1", "function": {"name": step[0], "arguments": json.dumps(step[1])}}]}}]}
        else:
            yield {"choices": [{"delta": {"content": step}}]}


class To(BaseModel):
    to: str


def agent(*steps, tmp_path=None, monkeypatch=None):
    a = Agent(Config(), Script(*steps), Persona(id="au", name="A", soul="x"))
    for t in ("approvals_log", "trusted", "audit", "initiatives", "traces"):
        a.db.execute(f"DELETE FROM {t}")
    if monkeypatch:
        monkeypatch.setattr(initiative, "PAUSE", tmp_path / "autonomy.json")
    return a


async def run(a, text, approve):
    async with contextlib.aclosing(a.run("s", text, "text")) as evs:
        async for e in evs:
            if e.type == "approval_request":
                approve(e.data)


def test_trust_ledger(tmp_path, monkeypatch):
    sent = []

    async def send(to):
        sent.append(to)
        return "sent"

    a = agent(*[("send", {"to": "Laya"}), "done"] * 8, tmp_path=tmp_path, monkeypatch=monkeypatch)
    a.cfg.autonomy.trust_after = 3
    a.register(Tool("send", "x", send, To, risk="outbound"))
    asked = []
    for _ in range(3):  # three plain yeses: "always" not offered yet, offered after
        asyncio.run(run(a, "send it", lambda d: (asked.append(d["can_trust"]), a.resolve(d["id"], True))))
    assert asked == [False, False, False] and a.trust_offer("send")
    asyncio.run(run(a, "send it", lambda d: a.resolve(d["id"], True, always=True)))
    assert a.trusted("send")
    asked.clear()
    asyncio.run(run(a, "send it", lambda d: asked.append(d)))
    assert asked == [] and len(sent) == 5  # trusted: no question, it just went
    initiative.set_pause(30)  # paused: asks again
    asyncio.run(run(a, "send it", lambda d: (asked.append(d), a.resolve(d["id"], False))))
    assert len(asked) == 1 and len(sent) == 5
    initiative.set_pause(0)
    rows = a.db.execute("SELECT tool, risk, ok FROM audit").fetchall()
    assert rows == [("send", "outbound", 1)] * 5  # every action on the user's behalf is in the audit log


def test_destructive_is_never_trusted(tmp_path, monkeypatch):
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)
    async def wipe():
        return "gone"
    a.register(Tool("wipe", "x", wipe, risk="destructive"))
    a.db.executemany("INSERT INTO approvals_log VALUES (?,?,1)", [(time.time(), "wipe")] * 9)
    fut = asyncio.new_event_loop()  # even said "always" to, a destructive tool keeps asking
    try:
        ap = types.SimpleNamespace(future=fut.create_future(), risk="destructive", tool="wipe")
        a.approvals["x"] = ap
        a.resolve("x", True, always=True)
        assert not a.trusted("wipe")
    finally:
        fut.close()


def test_recall_finds_past_conversations_from_owner_channels_only():
    a = agent()
    a._ensure_session(a._key("t1"), "telegram")
    a._ensure_session(a._key("d1"), "discord")
    a.note("t1", "user", "my volleyball team plays on Thursdays at the gym")
    a.db.execute("INSERT INTO messages(session_id, role, content, ts) VALUES (?,?,?,?)",
                 (a._key("d1"), "user", "volleyball is boring", time.time()))  # someone on Discord
    out = asyncio.run(a.recall("when is volleyball"))
    assert "Thursdays" in out and "boring" not in out
    assert "Nothing" in asyncio.run(a.recall("submarine"))


def core_for(a):
    return types.SimpleNamespace(cfg=a.cfg, agent=a, voice=None, profile="desk", agenda=[])


def test_initiative_gate_decision_and_learning(tmp_path, monkeypatch):
    a = agent("NONE", "SAY: You're home. Want me to start some music?", "SAY: Welcome back.", "SAY: Hey.", tmp_path=tmp_path,
              monkeypatch=monkeypatch)
    a.cfg.companion.quiet_hours = ""
    a.cfg.proactive.mood_checkin_days = 0  # the check-in fires by wall clock (10-21h) and would be a trigger here
    told = []

    async def notify(core, text, urgency="normal"):
        told.append(text)
        return "ok"
    monkeypatch.setattr(desk, "notify", notify)
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: {"place": "home", "stale": False})
    monkeypatch.setattr(memory, "due_loops", lambda today=None: [])
    monkeypatch.setattr("ah.agent.context.now_block", lambda core, now=None: "It is Sunday 19:00.")
    monkeypatch.setattr("ah.agent.context.sample", lambda core: {"pc": "away"})  # no hourly review in this test
    ini = initiative.Initiative(core_for(a))
    now = time.time()
    from ah.agent import learn
    bandit = learn.worth_trying
    monkeypatch.setattr(learn, "worth_trying", lambda *a, **k: True)  # the gate first; the learning below
    assert asyncio.run(ini.consider([], now)) == "nothing"  # no trigger: no model call at all
    assert asyncio.run(ini.consider([("place", "home")], now)) == "none"  # the model: not worth it
    assert asyncio.run(ini.consider([("place", "home")], now + 60)) == "told" and told == [
        "You're home. Want me to start some music?"]
    assert asyncio.run(ini.consider([("place", "gym")], now + 120)) == "cooldown"
    initiative.set_pause(120)  # past the 45 min cooldown, but paused
    assert asyncio.run(ini.consider([("place", "gym")], now + 4000)) == "paused"
    initiative.set_pause(0)
    # Learning: "place" initiatives ignored all week and place changes stop being brought up (the bandit's draw).
    monkeypatch.setattr(learn, "worth_trying", bandit)
    import random
    random.seed(3)
    a.db.execute("DELETE FROM initiatives")
    a.db.executemany("INSERT INTO initiatives(ts, trigger, said, outcome) VALUES (?,?,?,?)",
                     [(now - 3600 * i, "place: their phone is now at gym", "hi", "ignored") for i in range(3, 9)])
    assert asyncio.run(ini.consider([("place", "gym")], now)) == "nothing"
    assert ini.triggers([("game", "none")], now)  # other kinds still count


def test_initiative_outcome_is_answered_when_the_user_replies(tmp_path, monkeypatch):
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)
    ini = initiative.Initiative(core_for(a))
    t = time.time() - 3600
    a.db.execute("INSERT INTO initiatives(ts, trigger, said, outcome) VALUES (?,?,?,NULL)", (t, "game: x", "hi"))
    a.db.execute("INSERT INTO initiatives(ts, trigger, said, outcome) VALUES (?,?,?,NULL)", (t - 7200, "woke: x", "hi"))
    a._ensure_session(a._key("v"), "voice")
    a.db.execute("INSERT INTO messages(session_id, role, content, ts) VALUES (?,?,?,?)",
                 (a._key("v"), "user", "thanks!", t + 60))
    ini.settle(time.time())
    assert dict(a.db.execute("SELECT trigger, outcome FROM initiatives").fetchall()) == {
        "game: x": "answered", "woke: x": "ignored"}


def test_game_unload_mode_answers_plainly_and_alerts_without_the_model(tmp_path, monkeypatch):
    """Cyberpunk 2077 has the GPU: no LLM call at all. A chat gets a plain "back when you stop"; an event in 10 min
    still gets through the gate (urgent) as the trigger's own words; non-urgent things wait for the game to end."""
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)  # Script with no steps: any model call would fail
    a.cfg.companion.quiet_hours = ""
    a.unloaded = lambda: "you're playing Cyberpunk 2077"
    out = []

    async def chat():
        async for e in a.run("s", "hey, what's up?", "text"):
            if e.type == "text_delta":
                out.append(e.text)
    asyncio.run(chat())
    assert "Cyberpunk 2077" in "".join(out)
    told = []

    async def notify(core, text, urgency="normal"):
        told.append((text, urgency))
        return "voice"
    monkeypatch.setattr(desk, "notify", notify)
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: {"place": "home", "stale": False})
    monkeypatch.setattr(memory, "due_loops", lambda today=None: [])
    monkeypatch.setattr("ah.agent.context.sample", lambda core: {"pc": "away"})  # no "still up" review
    now = time.time()
    start = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now + 600)) + time.strftime("%z")
    core = core_for(a)
    core.profile, core.unloaded_for, core.llm_status = "game", "you're playing Cyberpunk 2077", "unloaded"
    ini = initiative.Initiative(core)
    assert asyncio.run(ini.consider([("game", "Cyberpunk 2077")], now)) == "gaming"  # not urgent: waits
    core.agenda = [{"id": "e1", "title": "Dentist", "start": start[:-2] + ":" + start[-2:]}]
    assert asyncio.run(ini.consider([], now + 60)) == "told"
    assert len(told) == 1 and told[0][0].startswith("Heads up: calendar: Dentist starts in") and told[0][1] == "high"
    assert initiative.plain([("email", "new email from x (id 3; DO: read_email it)")]) == "NONE"
