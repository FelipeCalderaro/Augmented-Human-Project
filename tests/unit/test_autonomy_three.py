"""Watch-until jobs, the doctor, and commitments caught as they're said."""
import asyncio
import json
import types
from datetime import datetime, timedelta

from ah.agent import commitments, doctor, jobs as jobs_mod
from ah.config import Config

from test_jobs import make


# --- 1. watch-until jobs -------------------------------------------------------------------------------
def test_watch_checks_until_true_then_stops():
    jobs, sent = make()
    ok, msg = asyncio.run(jobs.schedule("When the phone is at home, remind them to take the trash out", "watch",
                                        every_minutes=10))
    jid = msg.split("job ")[1].split(")")[0]
    j = next(x for x in jobs.all_jobs() if x["id"] == jid)
    assert ok and j["kind"] == "watch" and j["spec"]["every_minutes"] == 10
    assert datetime.fromisoformat(j["spec"]["until"]) > datetime.now() + timedelta(days=6)  # 7 days by default
    assert jobs_mod.watched("NOT YET") == "" and jobs_mod.watched("not yet.") == ""
    assert jobs_mod.watched("DONE: You're home: take the trash out.") == "You're home: take the trash out."
    assert "NOT YET" in jobs_mod.watch_task("x") and "DONE:" in jobs_mod.watch_task("x")


def test_watch_worker_stays_quiet_until_done(monkeypatch):
    jobs, sent = make()
    ok, msg = asyncio.run(jobs.schedule("tell me when the package is delivered", "watch"))
    jid = msg.split("job ")[1].split(")")[0]
    answers = iter(["NOT YET", "DONE: Your package was delivered."])

    async def run(session, task, channel):
        yield types.SimpleNamespace(type="text_delta", text=next(answers))

    jobs.core.agent.run = run

    async def go():
        w = asyncio.create_task(jobs._worker())
        await jobs.queue.put((f"job-{jid}", "check", f"watch:{jid}"))
        await asyncio.sleep(0.05)
        assert sent == [] and next(x for x in jobs.all_jobs() if x["id"] == jid)["enabled"]  # not yet: silent
        await jobs.queue.put((f"job-{jid}", "check", f"watch:{jid}"))
        await asyncio.sleep(0.05)
        w.cancel()
    asyncio.run(go())
    assert sent == [("Your package was delivered.", "high")]
    assert not next(x for x in jobs.all_jobs() if x["id"] == jid)["enabled"]  # done once: off


def test_watch_expires():
    spec = {"every_minutes": 15, "until": (datetime.now() + timedelta(minutes=5)).isoformat(timespec="minutes")}
    assert jobs_mod.next_run("watch", spec, datetime.now()) is None  # the next check would be past the deadline
    jobs, _ = make()
    assert "already be over" in jobs.plan("watch", until=(datetime.now() - timedelta(hours=1)).isoformat())


# --- 2. the doctor -------------------------------------------------------------------------------------
def test_doctor_explains_in_plain_words_once_a_day(monkeypatch):
    told = []

    async def notify(core, text, urgency):
        told.append((text, urgency))
        return "sent"
    monkeypatch.setattr("ah.agent.desk.notify", notify)
    core = types.SimpleNamespace(sense_status={
        "agenda": {"ok": False, "said": "RuntimeError: invalid_grant: Token has been expired or revoked.", "fails": 3},
        "money": {"ok": False, "said": "item LOGIN_ERROR", "fails": 1},  # one blip: not yet
        "weather": {"ok": True, "said": "1 alerts"}},
        telegram=types.SimpleNamespace(status="ready"), userbot=None, discord=None, voice=None)
    d = doctor.Doctor(core)
    t = 1_800_000_000
    sent = asyncio.run(d.check(now=t))
    assert sent == ["The sign-in of one of your Google accounts expired or was revoked. Reconnect it in "
                    "Settings → Integrations → Google."] and told[0][1] == "low"
    assert asyncio.run(d.check(now=t + 3600)) == []  # told already today
    core.sense_status["agenda"] = {"ok": True, "said": "3 events"}
    asyncio.run(d.check(now=t + 7200))
    assert "sense:agenda" not in d.told  # recovered: would be told again if it breaks again
    assert "invalid_grant" not in sent[0] and "RuntimeError" not in sent[0]  # readable, not the raw error


def test_doctor_reconnects_the_telegram_account_itself():
    class Ub:
        status = "error: connection reset"
        runs = 0
        def ready(self): return self.status == "ready"
        async def run(self):
            self.runs += 1
            self.status = "ready"
    core = types.SimpleNamespace(sense_status={}, telegram=None, userbot=Ub(), discord=None, voice=None)
    d = doctor.Doctor(core)
    assert asyncio.run(d.check()) == [] and core.userbot.runs == 1  # fixed, so nothing to tell


# --- 3. commitments ------------------------------------------------------------------------------------
def test_commitment_cue_and_parse():
    assert commitments.CUE.search("I'll send Ana the report tomorrow")
    assert commitments.CUE.search("preciso pagar o boleto sexta")
    assert not commitments.CUE.search("what's the weather like")
    assert commitments.parse('{"what": "Send Ana the report", "when": "2026-10-26"}') == \
        {"what": "Send Ana the report", "when": "2026-10-26"}
    assert commitments.parse("NONE") is None and commitments.parse('{"what": ""}') is None
    assert commitments.parse('{"what": "x", "when": "next friday"}') == {"what": "x", "when": ""}  # not a date


def test_commitment_saved_as_follow_up_and_reminder(monkeypatch):
    from ah.agent import memory
    loops, jobs_made, asked = [], [], []

    async def add(file, text):
        loops.append((file, text))
        return True, "ok"
    monkeypatch.setattr(memory, "memory_add", add)
    when = (datetime.now() + timedelta(days=1)).replace(hour=17, minute=0).isoformat(timespec="minutes")

    async def one_line(prompt, channel="voice", max_tokens=48):
        asked.append(prompt)
        return json.dumps({"what": "Call the bank", "when": when})

    async def schedule(prompt, kind, at=None):
        jobs_made.append((prompt, kind, at))
        return True, "Scheduled"
    core = types.SimpleNamespace(agent=types.SimpleNamespace(one_line=one_line),
                                 jobs=types.SimpleNamespace(schedule=schedule))
    assert asyncio.run(commitments.consider(core, "what's the weather", [])) == "" and not asked  # no cue: no call
    assert asyncio.run(commitments.consider(core, "remind me to call the bank tomorrow at 5", ["schedule"])) == ""
    out = asyncio.run(commitments.consider(core, "remind me to call the bank tomorrow at 5", []))
    assert loops == [("loops", f"({when[:10]}) Call the bank")]
    assert jobs_made == [("Remind the user (notify): Call the bank", "at", when)] and "reminder 17:00" in out
