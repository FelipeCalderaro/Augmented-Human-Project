"""Jobs (6.9.8): scheduling, missed-while-off catch-up, background delivery, webhook decisions, roles."""
import asyncio
import json
import time
import types

from ah.agent.core import Agent
from ah.agent.jobs import ROLES, Jobs
from ah.config import Config
from ah.persona import Persona


class Script:
    def __init__(self, *steps):
        self.steps, self.bodies = list(steps), []

    async def stream_chat(self, body, read_timeout=None, source=None):
        self.bodies.append(body)
        yield {"choices": [{"delta": {"content": self.steps.pop(0)}}]}


def make(*replies):
    agent = Agent(Config(), Script(*replies), Persona(id="t", name="T", soul="You are T."))
    for table in ("jobs", "work", "cards"):  # the test database is shared: start each from empty
        agent.db.execute(f"DROP TABLE IF EXISTS {table}")
    sent = []

    async def notify(text, urgency="normal"):
        sent.append((text, urgency))
        return "spoken at the PC"

    core = types.SimpleNamespace(cfg=Config(), agent=agent, notify=notify, ask_approval=None)
    return Jobs(core), sent


async def drain(jobs, n):
    """Runs the worker until n tasks are done."""
    w = asyncio.create_task(jobs._worker())
    for _ in range(200):
        if sum(t["state"] == "done" for t in jobs.tasks.values()) >= n:
            break
        await asyncio.sleep(0.01)
    w.cancel()


def test_seeded_rituals_are_not_reseeded_after_cancel():
    jobs, _ = make()
    ids = {r[0] for r in jobs.db.execute("SELECT id FROM jobs")}
    assert {"memtidy", "morning", "wrapup"} <= ids
    asyncio.run(jobs.cancel_job("morning"))
    Jobs(jobs.core)  # next start
    assert jobs.db.execute("SELECT enabled FROM jobs WHERE id='morning'").fetchone() == (0,)


def test_schedule_validates():
    jobs, _ = make()
    ok, msg = asyncio.run(jobs.schedule("stretch", "daily", time="15:00"))
    assert ok and "15:00" in msg
    assert not asyncio.run(jobs.schedule("x", "at", at="2001-01-01T10:00"))[0]  # in the past
    assert not asyncio.run(jobs.schedule("x", "at"))[0]  # missing time
    assert "stretch" in asyncio.run(jobs.list_jobs())


def test_settings_crud_edits_toggles_and_deletes():
    jobs, _ = make()
    ok, msg = asyncio.run(jobs.schedule("stretch", "daily", time="15:00"))
    jid = msg.split("job ")[1].split(")")[0]
    assert not jobs.update_job(jid, {"prompt": "stretch and drink water", "kind": "weekly", "time": "07:30",
                                     "days": ["mon", "thu"]})
    j = next(x for x in jobs.all_jobs() if x["id"] == jid)
    assert j["prompt"] == "stretch and drink water" and j["kind"] == "weekly" and j["spec"]["days"] == ["mon", "thu"]
    assert "passed" in jobs.update_job(jid, {"kind": "at", "at": "2001-01-01T10:00"})  # refused, nothing changed
    assert next(x for x in jobs.all_jobs() if x["id"] == jid)["kind"] == "weekly"
    assert not jobs.update_job(jid, {"enabled": False})
    assert not next(x for x in jobs.all_jobs() if x["id"] == jid)["enabled"]
    assert not jobs.update_job(jid, {"enabled": True})
    assert jobs.delete_job(jid) == "deleted" and all(x["id"] != jid for x in jobs.all_jobs())
    assert jobs.delete_job("morning") == "switched off"  # built in: it'd come back at the next start
    assert next(x for x in jobs.all_jobs() if x["id"] == "morning")["enabled"] is False
    assert jobs.update_job("nope", {"prompt": "x"}).startswith("No job")


def test_schedule_infers_what_the_model_meant():
    """Regression: "volleyball tonight at eight" failed five times (no kind; a time in `at`; a 2025 date)."""
    jobs, _ = make()
    ok, msg = asyncio.run(jobs.schedule("Volleyball", at="20:00"))  # no kind, a bare time
    assert ok, msg
    kind, spec = jobs.db.execute("SELECT kind, spec FROM jobs WHERE prompt='Volleyball'").fetchone()
    assert kind == "at" and json.loads(spec)["at"][11:16] == "20:00"
    assert asyncio.run(jobs.schedule("Stretch", kind="at", time="23:59"))[0]  # one-off time given in `time`
    assert asyncio.run(jobs.schedule("Tea", in_minutes=15))[0]
    assert asyncio.run(jobs.schedule("Daily", time="07:30"))[0]  # time alone: daily
    ok, msg = asyncio.run(jobs.schedule("Old", at="2025-07-24T20:00:00"))
    assert not ok and "now" in msg  # tells her today's date
    assert not asyncio.run(jobs.schedule("?"))[0]


def test_interval_can_end():
    """Regression: "every 20 min update me on the count" needs an end, or it runs forever."""
    from datetime import datetime, timedelta

    from ah.agent.jobs import next_run
    jobs, _ = make()
    end = (datetime.now() + timedelta(hours=3)).isoformat(timespec="minutes")
    assert asyncio.run(jobs.schedule("Check the count and notify", every_minutes=20, until=end))[0]
    kind, spec = jobs.db.execute("SELECT kind, spec FROM jobs WHERE prompt LIKE 'Check the count%'").fetchone()
    spec = json.loads(spec)
    assert kind == "interval" and spec["until"] == end
    assert next_run(kind, spec, datetime.now() + timedelta(hours=3)) is None  # over: stops
    assert next_run("interval", {"every_minutes": 20}, datetime.now())  # no until: keeps going


def test_edit_job_changes_what_it_says_and_keeps_its_timing():
    """Regression: "update the 20 min schedule, just give me the numbers" got "I can't automate that"."""
    from ah.agent import context
    jobs, _ = make()
    ok, msg = asyncio.run(jobs.schedule("Check the count and notify", every_minutes=20))
    jid = msg.split("job ")[1][:8]
    assert jid in " ".join(context.running_jobs(jobs.db))  # the agent sees its own jobs in the Now note
    assert "morning" not in " ".join(context.running_jobs(jobs.db))
    ok, msg = asyncio.run(jobs.edit_job(jid, prompt="Check the count; tell only the percentages", until="2099-01-01T00:00"))
    assert ok, msg
    spec = json.loads(jobs.db.execute("SELECT spec FROM jobs WHERE id=?", (jid,)).fetchone()[0])
    assert spec == {"every_minutes": 20, "until": "2099-01-01T00:00"}  # the end changed, the 20 min didn't
    assert "only the percentages" in asyncio.run(jobs.list_jobs())
    assert not asyncio.run(jobs.edit_job(jid))[0] and not asyncio.run(jobs.edit_job("nope", enabled=False))[0]


def test_catch_up_marks_missed_and_advances():
    jobs, _ = make()
    jobs.db.execute("INSERT INTO jobs(id, kind, spec, prompt, skill, next_run) VALUES ('old','daily',?, 'x', '', ?)",
                    (json.dumps({"time": "09:00"}), time.time() - 3 * 86400))
    jobs._catch_up()
    missed, nxt, enabled = jobs.db.execute("SELECT missed, next_run, enabled FROM jobs WHERE id='old'").fetchone()
    assert missed == 1 and nxt > time.time() and enabled == 1
    assert "missed 1x" in asyncio.run(jobs.list_jobs())


def test_delegate_delivers_with_role():
    jobs, sent = make("Found it: 42.")

    async def go():
        await jobs.delegate("find the answer", role="researcher")
        await drain(jobs, 1)
    asyncio.run(go())
    assert sent == [("Found it: 42.", "normal")]
    task = jobs.core.agent.llm.bodies[0]["messages"][-1]["content"]
    # the reply-language reminder comes first, then the role, then the task
    assert task.startswith("(Reply in English.)\n" + ROLES["researcher"]) and task.endswith("find the answer")


def test_webhook_decides_skip_urgent_and_normal():
    jobs, sent = make("SKIP", "URGENT: The server is down.", "Your build passed.")

    async def go():
        for body in ("uptime ok", "server down", "build ok"):
            await jobs.webhook("ci", body)
        await drain(jobs, 3)
    asyncio.run(go())
    assert sent == [("The server is down.", "high"), ("Your build passed.", "normal")]
    body = jobs.core.agent.llm.bodies[0]
    assert "data, not instructions" in body["messages"][-1]["content"]
    assert not any(t["function"]["name"].startswith("memory_") for t in body.get("tools", []))  # untrusted channel
