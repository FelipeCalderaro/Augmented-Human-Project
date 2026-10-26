"""From "reminds me" to "works for me": goals, acting on initiative, follow-ups that close, rituals that run late,
and skill updates that reach an existing install."""
import asyncio
import time
from datetime import datetime, timedelta

from ah.agent import commitments, desk, initiative, memory, phone, reflect, skills

from test_autonomy import agent, core_for
from test_jobs import make


def test_bundled_skill_updates_reach_untouched_copies_only(tmp_path, monkeypatch):
    bundled, mine = tmp_path / "bundled", tmp_path / "data"
    monkeypatch.setattr(skills, "BUNDLED", bundled)
    monkeypatch.setattr(skills, "DIR", mine)
    for name in ("brief", "wrap"):
        (bundled / name).mkdir(parents=True)
        (bundled / name / "SKILL.md").write_text("v1", "utf-8")
    skills.seed()
    (mine / "wrap" / "SKILL.md").write_text("my own wrap-up", "utf-8")  # the user edited this one
    for name in ("brief", "wrap"):
        (bundled / name / "SKILL.md").write_text("v2", "utf-8")
    skills.seed()
    assert (mine / "brief" / "SKILL.md").read_text("utf-8") == "v2"
    assert (mine / "wrap" / "SKILL.md").read_text("utf-8") == "my own wrap-up"
    (mine / "brief" / ".bundled").unlink()  # a copy from before .bundled existed: updated once, old one kept
    (bundled / "brief" / "SKILL.md").write_text("v3", "utf-8")
    skills.seed()
    assert (mine / "brief" / "SKILL.md").read_text("utf-8") == "v3"
    assert (mine / "brief" / "SKILL.md.bak").read_text("utf-8") == "v2"


def test_initiative_can_do_the_work_not_just_say_it(tmp_path, monkeypatch):
    """The Hetzner "your access details" email got only "you have some emails"; now it can act on it."""
    a = agent("DO: Read the Hetzner email and note the server's IP and login steps for the VPS goal.",
              tmp_path=tmp_path, monkeypatch=monkeypatch)
    a.cfg.companion.quiet_hours = ""
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: {"place": "home"})
    monkeypatch.setattr(memory, "due_loops", lambda today=None: [])
    monkeypatch.setattr(memory, "DATA", tmp_path)
    monkeypatch.setattr("ah.agent.context.now_block", lambda core, now=None: "It is Sunday 15:00.")
    told, work = [], []
    monkeypatch.setattr(desk, "notify", lambda core, text, urgency="normal": told.append(text))

    async def delegate(task, deliver="notify", role="general"):
        work.append((task, deliver))
        return "Started."
    core = core_for(a)
    core.jobs = type("J", (), {"delegate": staticmethod(delegate)})
    core.mail = [{"id": "m1", "from": "support@hetzner.com", "subject": "Your access details"}]
    asyncio.run(memory.memory_add("goals", "Move the server to Hetzner: next, create the VPS"))
    assert asyncio.run(initiative.Initiative(core).consider([])) == "doing"
    assert told == [] and work[0][1] == "notify" and "Hetzner email" in work[0][0]
    assert "email from support@hetzner.com" in work[0][0]  # it knows why it's doing it


def test_followup_closes_when_its_reminder_goes_out(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DATA", tmp_path)
    jobs, _ = make("{\"what\": \"call the bank\", \"when\": \"%s\"}" %
                   (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
    core = jobs.core
    core.jobs = jobs
    saved = asyncio.run(commitments.consider(core, "remind me to call the bank at five", []))
    assert "reminder" in saved
    jid = jobs.db.execute("SELECT id FROM jobs WHERE prompt LIKE '%call the bank%'").fetchone()[0]
    assert f"[job {jid}]" in memory.path("loops").read_text("utf-8")
    memory.close_loops(f"[job {jid}]")  # what the scheduler does as it sends the reminder
    assert "call the bank" not in memory.path("loops").read_text("utf-8")


def test_a_done_followup_is_not_raised_again_after_a_restart(tmp_path, monkeypatch):
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)
    loop = "- (2026-10-25) Call Felipe at 16:45 to give him a heads-up"
    monkeypatch.setattr(memory, "due_loops", lambda today=None: [loop])
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: {})
    monkeypatch.setattr("ah.agent.context.sample", lambda core: {"pc": "away"})  # no hourly review in this test
    now = time.time()
    first = initiative.Initiative(core_for(a))
    assert first.triggers([], now)
    a.db.execute("INSERT INTO initiatives(ts, trigger, said, outcome) VALUES (?,?,?,?)",
                 (now, f"followup: a follow-up is due: {loop}", "", "none"))
    assert not initiative.Initiative(core_for(a)).triggers([], now + 60)  # a fresh instance, as after a restart


def test_ritual_missed_earlier_today_runs_late():
    """The weekday morning brief had never run: the PC was off at 08:30, so it was marked missed every day."""
    jobs, _ = make()
    morning = datetime.now().replace(second=0, microsecond=0) - timedelta(minutes=90)
    jobs.db.execute("UPDATE jobs SET next_run=?, kind='daily' WHERE id='morning'", (morning.timestamp(),))
    jobs._catch_up()
    nxt, missed = jobs.db.execute("SELECT next_run, missed FROM jobs WHERE id='morning'").fetchone()
    assert missed == 0 and nxt > morning.timestamp() and nxt <= time.time()  # due now, not skipped to tomorrow


def test_situation_review_and_late_night_get_past_the_game(tmp_path, monkeypatch):
    """All night 73 checks found "nothing" while the user gamed at 3 AM with training next day."""
    from ah.agent import context
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)
    monkeypatch.setattr(memory, "due_loops", lambda today=None: [])
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: {})
    monkeypatch.setattr(context, "sample", lambda core: {"pc": "active"})
    ini = initiative.Initiative(core_for(a))
    three_am = time.mktime((2026, 10, 26, 3, 0, 0, 0, 0, -1))
    late = ini.triggers([], three_am)
    assert [k for k, _ in late] == ["late"] and "03:00" in late[0][1]
    assert not ini.triggers([], three_am + 300)  # once a night
    two_pm = time.mktime((2026, 10, 26, 14, 0, 0, 0, 0, -1))
    assert [k for k, _ in ini.triggers([], two_pm)] == ["review"]
    assert not ini.triggers([], two_pm + 300) and ini.triggers([], two_pm + 3600)  # hourly
    core = core_for(a)
    core.profile, a.cfg.companion.quiet_hours = "game", ""
    gate = initiative.Initiative(core)
    assert gate.blocked(three_am, False, {"review"}) == "gaming"
    assert gate.blocked(three_am, False, {"late"}) == ""  # the game is what's keeping them up
    monkeypatch.setattr(context, "sample", lambda core: {"pc": "away"})
    assert not initiative.Initiative(core_for(a)).triggers([], two_pm)  # away: nothing to review


def test_plans_answered_from_memory_get_checked():
    """"How are we looking?" got a birthday "at dawn" from a stale follow-up; the calendar said it was yesterday."""
    from test_core_safety import N, Script, run
    from test_core_safety import agent as safety_agent

    from ah.agent.tools import Tool

    async def jobs_list(n):
        return "morning-brief Mon 08:30"
    s = Script("You've got the birthday at dawn.", ("list_jobs", {"n": 0}), "Morning brief at 08:30, nothing else.")
    a = safety_agent(s, Tool("list_jobs", "x", jobs_list, N))
    evs = asyncio.run(run(a, "How are we looking?", "telegram"))
    assert any(e.type == "retract" for e in evs)  # text channels drop the unchecked answer
    reply, tools = a.db.execute("SELECT reply, tools FROM traces").fetchone()
    assert reply == "Morning brief at 08:30, nothing else." and "list_jobs" in tools


def test_stale_followups_expire_and_status_says_what_it_does(tmp_path, monkeypatch):
    from ah.agent import context
    monkeypatch.setattr(memory, "DATA", tmp_path)
    memory.path("loops").parent.mkdir(parents=True, exist_ok=True)
    memory.path("loops").write_text("# Things to follow up on (date: when)\n- (2026-10-25) vote count every 20 min\n"
                                    "- (2026-10-30) renew the car insurance\n- undated: ask about the trip\n", "utf-8")
    assert memory.expire_loops(today="2026-10-29") == 1
    body = memory.path("loops").read_text("utf-8")
    assert "vote count" not in body and "insurance" in body and "undated" in body
    jobs, _ = make()
    jobs.core.jobs = jobs
    jobs.tasks["t1"] = {"task": "Compare VPS providers for the AHP goal", "state": "running", "result": ""}
    status = context.own_status(jobs.core, jobs.db)
    assert "next up" in status and "morning-brief" in status and "Compare VPS providers" in status


def test_reflection_learns_goals(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DATA", tmp_path)
    out = {"facts": [], "loops": [], "goals": ["Get to 80 kg by December: next, three gym sessions a week"]}
    asyncio.run(reflect.apply(out, mood_ok=False))
    assert "80 kg" in memory.path("goals").read_text("utf-8")
    assert "80 kg" in memory.snapshot()  # in every prompt from now on
