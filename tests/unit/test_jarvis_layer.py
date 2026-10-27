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
    import pytest
    now = datetime.now().replace(second=0, microsecond=0)
    if now.hour < 2:  # "missed earlier today, past the grace period" can't exist yet just after midnight
        pytest.skip("needs the day to be at least 2 h old")
    morning = now - timedelta(minutes=90)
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


def test_background_work_survives_a_restart():
    from ah.agent.jobs import Jobs
    jobs, _ = make()
    asyncio.run(jobs.delegate("Compare VPS providers for the AHP goal"))
    restarted = Jobs(jobs.core)  # the same database, a fresh process
    assert restarted._resume() == 1 and "Compare VPS" in restarted.queue.get_nowait()[1]
    jobs.db.execute("UPDATE work SET ts = ts - 2 * 86400")
    assert restarted._resume() == 0  # a day old: dropped, not retried forever


def test_tunnel_address_keeps_only_the_origin_and_port_is_bounded():
    import pytest
    from pydantic import ValidationError

    from ah.config import Hub
    assert Hub(public_url="https://ahp.calderaro.dev/phone").public_url == "https://ahp.calderaro.dev"
    with pytest.raises(ValidationError):
        Hub(public_port=70000)


def test_trust_lapses_when_unused(tmp_path, monkeypatch):
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)
    a.db.execute("INSERT INTO trusted(tool, ts) VALUES ('send_to_me', ?)", (time.time(),))
    assert a.trusted("send_to_me")
    a.db.execute("UPDATE trusted SET ts=?", (time.time() - 31 * 86400,))
    assert not a.trusted("send_to_me")


def test_own_record_for_the_evening_review(tmp_path, monkeypatch):
    from ah.agent import harness
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)
    monkeypatch.setattr(harness, "pending", lambda: [])
    now = time.time()
    a.db.execute("INSERT INTO traces(run_id, session_id, channel, ts, user_text, reply, tools, flags) VALUES "
                 "('r1','s','telegram',?,'move my brief','','[{\"name\": \"edit_job\", \"ok\": false}]','tool_failed')",
                 (now,))
    a.db.execute("INSERT INTO initiatives(ts, trigger, said, outcome) VALUES (?, 'late: up', 'Go to sleep.', 'ignored')",
                 (now,))
    rec = harness.record(a.db)
    assert "tool_failed 1x" in rec and "edit_job" in rec and "Go to sleep." in rec


def test_claude_thinks_in_the_background_only_with_the_users_standing_yes():
    from ah.agent import claude_code
    from ah.config import Config
    cfg = Config()
    assert not claude_code.standing(cfg, "background", {"task": "plan"})  # off by default: asks, as before
    cfg.claude.think_in_background = True
    assert claude_code.standing(cfg, "background", {"task": "plan"})
    assert not claude_code.standing(cfg, "telegram", {"task": "plan"})  # in conversation it still asks
    assert not claude_code.standing(cfg, "background", {"task": "edit", "files": True})  # read-only
    claude_code.USES[time.strftime("%Y-%m-%d")] = cfg.claude.background_daily_max
    assert not claude_code.standing(cfg, "background", {"task": "plan"})  # budget spent
    claude_code.USES.clear()


def test_prep_before_events_and_goal_deadlines(tmp_path, monkeypatch):
    from ah.agent import context
    monkeypatch.setattr(memory, "DATA", tmp_path)
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: {})
    monkeypatch.setattr(context, "sample", lambda core: {"pc": "away"})
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)
    now = time.time()
    asyncio.run(memory.memory_add("goals", "[high] Move AHP to a VPS, under $10/month, by "
                                  + time.strftime("%Y-%m-%d", time.localtime(now + 2 * 86400)) + ": next, pick one"))
    core = core_for(a)
    core.agenda = [{"id": "e1", "title": "Dentist", "start": datetime.fromtimestamp(now + 2 * 3600).astimezone().isoformat()}]
    kinds = {k: t for k, t in initiative.Initiative(core).triggers([], now)}
    assert "Dentist" in kinds["prep"] and "VPS" in kinds["deadline"] and "2 days left" in kinds["deadline"]


def test_same_commitment_twice_gets_one_reminder(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DATA", tmp_path)
    at = (datetime.now() + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    jobs, _ = make('{"what": "call the workshop about the car", "when": "%s"}' % at,
                   '{"what": "call the workshop/shop about your car", "when": "%s"}' % at)
    jobs.core.jobs = jobs
    assert asyncio.run(commitments.consider(jobs.core, "remind me to call the workshop at two", []))
    assert asyncio.run(commitments.consider(jobs.core, "I'll call the shop about the car later", [])) == ""
    assert jobs.db.execute("SELECT COUNT(*) FROM jobs WHERE kind='at'").fetchone()[0] == 1


def test_status_names_job_ids():
    """"Move my morning brief" called edit_job("morning-brief") and made a duplicate: the status line had no ids."""
    from ah.agent import context
    jobs, _ = make()
    jobs.core.jobs = jobs
    assert "(job morning)" in context.own_status(jobs.core, jobs.db)


def test_empty_text_is_not_sent_to_a_voice_engine():
    """Pocket raised "Text prompt cannot be empty" for a chunk that was only a tag."""
    import types

    from ah.speech import tts_engine

    class Engine:
        name = "pocket"

        async def stream(self, text, lang):
            raise AssertionError("an engine was asked to say nothing")
            yield

    t = types.SimpleNamespace(cfg=types.SimpleNamespace(tts=types.SimpleNamespace(normalize=False)), persona_id="p")

    async def say():
        return [c async for c in tts_engine._Leveled(Engine(), t).stream("  ", "en-US")]
    assert asyncio.run(say()) == []


def test_a_utc_z_from_the_model_is_still_local_time():
    """The workshop call: the model sent 14:00Z, the event landed at 11:00 (GMT-3), the confirmation said 14:00."""
    from ah.agent import calendar
    local = datetime(2026, 10, 26, 14, 0).astimezone()
    for s in ("2026-10-26T14:00Z", "2026-10-26T14:00:00+00:00", "2026-10-26T14:00"):
        assert calendar.parse_local(s) == local
    assert calendar.parse_local("2026-10-26T14:00-05:00").hour == 14  # a real other offset is kept
    jobs, _ = make()
    kind, spec, nxt = jobs.plan("at", at="2099-10-26T14:00Z")
    assert spec["at"] == "2099-10-26T14:00" and nxt.hour == 14


def test_claims_of_fixing_or_checking_with_no_tool_get_a_second_chance():
    from ah.agent import core
    said = ["I am fixing the calendar entry right now.", "It is set for fourteen-hundred now.",
            "I have confirmed the calendar block is set correctly.", "I have checked the system again.",
            "I have rejoined the Discord voice channel.", "I am currently in the Discord voice channel."]
    for s in said:
        assert core.CLAIM.search(s) or core.VERIFIED.search(s), s
    assert not core.CLAIM.search("I just checked the calendar and it's at eleven.")  # true once list_events ran
    assert not core.CLAIM.search("I am on it.") and not core.CLAIM.search("I'm in the mood for music.")

    from test_core_safety import N, Script, run
    from test_core_safety import agent as safety_agent

    from ah.agent.tools import Tool

    async def events(n):
        return "Workshop Call 11:00"
    s = Script("I have confirmed the calendar block is set correctly.", ("list_events", {"n": 0}),
               "It's at 11:00, not 14:00.")
    a = safety_agent(s, Tool("list_events", "x", events, N), Tool("list_jobs", "x", events, N))
    asyncio.run(run(a, "Did you check it?", "voice"))
    reply, tools = a.db.execute("SELECT reply, tools FROM traces").fetchone()
    assert reply == "It's at 11:00, not 14:00." and "list_events" in tools


def test_no_false_no_tool_correction_after_tools_worked():
    """The 09:31 morning brief read the calendar and notified, was told "you called no tool", and answered
    "I already did check... don't give me that attitude", which went to the user."""
    from test_core_safety import N, Script, run
    from test_core_safety import agent as safety_agent

    from ah.agent.tools import Tool

    async def events(n):
        return "Workshop call 14:00"
    s = Script(("list_events", {"n": 0}), "I've checked your day: the workshop call at 14:00.")
    a = safety_agent(s, Tool("list_events", "x", events, N), Tool("list_jobs", "x", events, N))
    asyncio.run(run(a, "(Scheduled job) morning brief", "background"))
    reply, flags = a.db.execute("SELECT reply, flags FROM traces").fetchone()
    assert "claimed" not in flags and reply.endswith("14:00.")


def test_mail_sense_reads_recent_inbox_not_gmails_important_guess():
    """GitHub's "a third-party OAuth application was added" alert was unread in Updates, not marked important: the
    sense said "0 important unread" all day."""
    from ah.agent import senses
    asked = []

    class Cal:
        def accounts(self):
            return ["me@gmail.com"]

        async def _api(self, method, url, account, params=None):
            if isinstance(params, dict):
                asked.append(params["q"])
                return {"messages": [{"id": "m1"}]}
            return {"payload": {"headers": [{"name": "From", "value": "GitHub <noreply@github.com>"},
                                            {"name": "Subject", "value": "A third-party OAuth application was added"}]}}
    mail = asyncio.run(senses.important_mail(Cal()))
    assert "is:important" not in asked[0] and "in:inbox" in asked[0] and "-category:promotions" in asked[0]
    assert mail[0]["from"] == "GitHub" and "OAuth" in mail[0]["subject"]


def test_an_email_held_back_by_the_cooldown_comes_up_again(tmp_path, monkeypatch):
    from ah.agent import context
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)
    a.cfg.companion.quiet_hours = ""
    monkeypatch.setattr(memory, "due_loops", lambda today=None: [])
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: {})
    monkeypatch.setattr(context, "sample", lambda core: {"pc": "away"})
    core = core_for(a)
    core.mail = [{"id": "m1", "from": "GitHub", "subject": "A third-party OAuth application was added"}]
    ini = initiative.Initiative(core)
    now = time.time()
    a.db.execute("INSERT INTO initiatives(ts, trigger, said, outcome) VALUES (?, 'x', 'said earlier', 'answered')",
                 (now - 60,))  # inside the 45-min cooldown
    assert asyncio.run(ini.consider([("game", "none")], now)) == "cooldown"
    again = ini.triggers(ini.pending, now + 46 * 60)
    assert any(k == "email" for k, _ in again) and any(k == "game" for k, _ in again)


def test_voice_says_no_stale_ack_and_no_back_to_back_fillers():
    """A cancelled run left "a tool is running" set: the next reply opened "Checking your calendar." with no tool."""
    from test_voice_approval import FakeVoice
    from test_voice_approval import Script as VScript

    from ah.agent.core import Agent
    from ah.config import Config
    from ah.persona import Persona
    from ah.voice.bridge_llm import AgentBridgeLLM

    class Slow(VScript):
        async def stream_chat(self, body, read_timeout=None, source=None):
            await asyncio.sleep(0.4)
            async for ev in super().stream_chat(body, read_timeout):
                yield ev

    cfg = Config()
    cfg.agent.ack_delay_ms, cfg.agent.filler_ms = 100, 100
    agent = Agent(cfg, Slow("Sure.", "Okay."), Persona(id="v", name="V", soul="x"))  # "Done." alone is a claim now
    voice = FakeVoice()
    voice.working, voice.last_tool = True, "list_events"  # left over from a cancelled run
    voice.committed = asyncio.Event()
    voice.committed.set()
    bridge = AgentBridgeLLM(agent, "desktop-voice", voice=voice)

    async def reply(text):
        voice.t_commit = time.monotonic()
        return "".join([p async for p in bridge.pieces(text, f"r-{text}")])
    first = asyncio.run(reply("hello"))
    assert "Checking your calendar" not in first and first.split()[0] in ("Hmm.", "Right.", "Let", "Sure.")
    second = asyncio.run(reply("again"))
    assert second == "Okay."  # a filler 2 minutes ago: no second one


def test_reflection_learns_goals(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "DATA", tmp_path)
    out = {"facts": [], "loops": [], "goals": ["Get to 80 kg by December: next, three gym sessions a week"]}
    asyncio.run(reflect.apply(out, mood_ok=False))
    assert "80 kg" in memory.path("goals").read_text("utf-8")
    assert "80 kg" in memory.snapshot()  # in every prompt from now on


def test_background_work_spends_no_interruptions_and_the_phone_counts(tmp_path, monkeypatch):
    """By 14:00 eight DO: tasks had used the daily cap (nothing more all day) and, finishing after the 15-min answer
    window, read as "ignored" until their kinds were muted. And 1.7 h of sleep and 384 steps raised nothing."""
    from ah.agent import context
    a = agent(tmp_path=tmp_path, monkeypatch=monkeypatch)
    a.cfg.companion.quiet_hours = ""
    monkeypatch.setattr(memory, "due_loops", lambda today=None: [])
    monkeypatch.setattr(context, "sample", lambda core: {"pc": "away"})
    now = time.mktime((2026, 10, 26, 17, 30, 0, 0, 0, -1))
    for i in range(a.cfg.autonomy.daily_max):
        a.db.execute("INSERT INTO initiatives(ts, trigger, said, outcome) VALUES (?,?,?,?)",
                     (now - 4000 - i, "weather: rain", "DO: compare VPS providers", "delegated"))
    ini = initiative.Initiative(core_for(a))
    assert ini.blocked(now, False) == ""  # no cap, no cooldown from background work
    ini.settle(now)
    assert not ini._ignored_lately("weather", now)
    ph = {"place": "home", "slept_h": 1.7, "woke": "2026-10-26 11:51", "steps": 384, "health_ts": now - 600,
          "battery": 12, "charging": False}
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: ph)
    kinds = {k: t for k, t in ini.triggers([], now)}
    assert "1.7 h" in kinds["rest"] and "384" in kinds["move"] and "12%" in kinds["battery"]
    assert not ini.triggers([], now + 300)  # once a day


def test_initiative_says_only_a_say_or_do_answer_never_its_reasoning():
    """Mistral answered with its deliberation and it was read out loud at the PC."""
    from ah.agent.initiative import spoken
    assert spoken("SAY: Your timesheet is due at 15:30.") == "Your timesheet is due at 15:30."
    assert spoken("do: read_email abc and summarize") == "DO: read_email abc and summarize"
    assert spoken("NONE") == "" and spoken("")  == ""
    assert spoken("The user has already been reminded to fill out their timesheet; it would be noise to bring it up.") == ""


def test_initiative_work_that_failed_is_not_announced_and_low_notes_are_not_spoken(monkeypatch):
    import types as _types
    told, msgs = [], []
    voice = _types.SimpleNamespace(session=True, say_proactive=lambda t: told.append(t), muted=False)
    core = _types.SimpleNamespace(voice=voice, discord=None, userbot=None, profile="desk", telegram=None)
    monkeypatch.setattr(desk, "presence", lambda c: {"at_pc": True, "muted": False, "phone": {}})

    async def message(c, text, voice=False, silent=False):
        msgs.append((text, silent))
        return "Telegram"
    monkeypatch.setattr(desk, "message_owner", message)
    asyncio.run(desk._notify(core, "browseros-neo is down", "low"))
    asyncio.run(desk._notify(core, "Your call is in 5 minutes", "normal"))
    assert told == ["Your call is in 5 minutes"] and msgs == [("browseros-neo is down", True)]
