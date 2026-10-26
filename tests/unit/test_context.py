"""Jarvis step 1: the activity log keeps only changes, the Now block says what's true and since when, it
reaches trusted prompts only (never Discord: it carries the location), and a watch report never makes an old
location look fresh."""
import time
import types

from ah.agent import context, phone
from ah.agent.core import Agent
from ah.config import Config
from ah.persona import Persona


def core_at(monkeypatch, pc_idle_s=10, game="Titanfall 2", ph=None):
    a = Agent(Config(), None, Persona(id="n", name="N", soul="x"))
    a.db.execute("DELETE FROM events")
    a.cfg.general.user_name = "Felipe"
    a.cfg.senses.apps = a.cfg.senses.media = False  # not whatever is in front on the test machine
    core = types.SimpleNamespace(cfg=a.cfg, agent=a)
    from ah.agent import desk
    monkeypatch.setattr(desk, "presence", lambda c: {"at_pc": True, "last_input_s": pc_idle_s, "game": game})
    monkeypatch.setattr(phone, "state", lambda cfg, now=None: ph or {"place": "home", "stale": False,
                                                                      "activity": "still", "battery": 80})
    monkeypatch.setattr("ah.agent.memory.due_loops", lambda today=None: [])
    return core


def test_log_keeps_changes_only_and_now_says_since_when(monkeypatch):
    core = core_at(monkeypatch)
    db, t0 = core.agent.db, time.time() - 40 * 60
    assert context.record(db, "game", "Titanfall 2", now=t0)
    assert not context.record(db, "game", "Titanfall 2")  # same value: nothing new
    context.record(db, "pc", "active", now=t0)
    text = context.now_block(core)
    assert "Felipe is at the PC, using it (for 40 min)." in text and "Playing Titanfall 2 for 40 min." in text
    assert "Phone at home" in text and "battery 80%" in text
    # "on Friday" resolved by reading, not counting: the next 7 days with their dates
    friday = next(time.strftime("%Y-%m-%d", time.localtime(time.time() + d * 86400)) for d in range(1, 8)
                  if time.localtime(time.time() + d * 86400).tm_wday == 4)
    assert f"Fri {friday}" in text


def test_now_block_reaches_trusted_prompts_only(monkeypatch):
    core = core_at(monkeypatch)
    core.agent.context = lambda: context.now_block(core)
    for ch, expect in (("voice", True), ("text", True), ("telegram", True), ("discord", False),
                       ("discord_voice", False), ("webhook", False)):
        last = core.agent.messages("s", ch, "hi")[-1]["content"]
        assert last.startswith("[Now: ") == expect and last.endswith("hi"), ch


def test_watch_report_doesnt_refresh_location(tmp_path, monkeypatch):
    monkeypatch.setattr(phone, "FILE", tmp_path / "phone.json")
    cfg = Config()
    phone.update(cfg, {"place": "work"}, "test")
    s = phone.load()
    s["ts"] -= 10 * 3600  # the location is 10 h old
    phone.FILE.write_text(__import__("json").dumps(s), "utf-8")
    phone.update(cfg, {"heart_rate": 72, "steps": 5400, "sleeping": False}, "watch")
    st = phone.state(cfg)
    assert st["place"] == "unknown" and st["stale"]  # still stale
    assert st["heart_rate"] == 72 and st["steps"] == 5400  # but the watch data is fresh
    phone.update(cfg, {"heart_rate": 999}, "watch")  # out of range: dropped, the last good value stays
    assert phone.load()["heart_rate"] == 72


def test_routine_predicts_a_weekly_habit_and_not_noise(monkeypatch):
    """Step 2: five Thursdays at the gym from 19:00 make "phone at gym around 19:00 (Thursdays, 5/5)" on a sixth
    Thursday at 18:10; the same hour on other weekdays (home) predicts nothing new."""
    import datetime as dt
    core = core_at(monkeypatch)
    db = core.agent.db
    thu = dt.datetime(2026, 10, 29, 18, 10)  # a Thursday
    assert thu.weekday() == 3
    for w in range(5, 0, -1):
        for d in range(7, 0, -1):  # every evening at home from 17:00
            day = thu - dt.timedelta(weeks=w, days=d - 7)
            context.record(db, "place", "home", now=day.replace(hour=17, minute=0).timestamp())
            if day.weekday() == 3:
                context.record(db, "place", "gym", now=day.replace(hour=19, minute=0).timestamp())
                context.record(db, "place", "home", now=day.replace(hour=21, minute=30).timestamp())
    context.record(db, "place", "home", now=thu.replace(hour=17).timestamp())
    nxt = context.likely_next(db, {"place": "home"}, thu.timestamp())
    assert nxt == ["phone at gym around 19:00 (Thursdays, 5/5)"]
    wed = (thu - dt.timedelta(days=1)).timestamp()
    assert context.likely_next(db, {"place": "home"}, wed) == []  # Wednesdays: home, as now


def test_now_mentions_a_recent_workout_only():
    now = time.mktime((2026, 10, 25, 20, 0, 0, 0, 0, -1))
    w = {"type": "running", "min": 45, "km": 7.2, "end": "2026-10-25 18:05"}
    assert context._workout(w, now) == "last workout: running, 45 min, 7.2 km, ended 18:05"
    assert context._workout({**w, "end": "2026-10-24 18:05", "km": None}, now) == \
        "last workout: running, 45 min, ended yesterday 18:05"
    assert context._workout({**w, "end": "2026-10-20 18:05"}, now) == ""  # older: not "now" any more


def test_calendar_and_last_talk_lines():
    import datetime as dt
    now = dt.datetime(2026, 10, 25, 16, 30).timestamp()
    ev = lambda title, h, m, day=25: {"title": title, "start": dt.datetime(2026, 10, day, h, m).astimezone().isoformat()}
    out = context.upcoming([ev("Lunch", 12, 0), ev("Volleyball", 19, 0), ev("Call", 16, 50), ev("Dentist", 10, 0, 26)],
                           now)
    assert out == ["Volleyball at 19:00 (in 2.5 h)", "Call at 16:50 (in 20 min)", "Dentist tomorrow 10:00"]
