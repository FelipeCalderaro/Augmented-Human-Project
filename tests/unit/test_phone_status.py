"""Phone status from an automation app (Automate): parsed loosely, each expiring on its own clock, and acted on."""
import asyncio
import time
import types

from ah.agent import context, desk, phone
from ah.config import Config


def test_status_fields_parse_and_expire_separately(monkeypatch, tmp_path):
    monkeypatch.setattr(phone, "FILE", tmp_path / "phone.json")
    cfg = Config()
    alarm_ms = int((time.time() + 8 * 3600) * 1000)  # Automate gives milliseconds
    phone.update(cfg, {"dnd": "on", "in_call": "true", "earbuds": 1, "screen_on": "off",
                       "foreground_app": "Maps", "next_alarm": alarm_ms, "junk": "x"}, "automate")
    st = phone.state(cfg)
    assert (st["dnd"], st["in_call"], st["earbuds"], st["screen_on"], st["foreground_app"]) == (True, True, True, False, "Maps")
    assert st["next_alarm"] == time.strftime("%Y-%m-%d %H:%M", time.localtime(alarm_ms / 1000))
    assert "lat" not in phone.load() and "ts" not in phone.load()  # a status report is not a location
    later = time.time() + 4 * 3600  # 4 h on, no new report: the call is over, Do Not Disturb still believed
    st = phone.state(cfg, now=later)
    assert "in_call" not in st and st["dnd"] and "foreground_app" not in st
    phone.update(cfg, {"in_call": "maybe", "next_alarm": 0, "foreground_app": ""}, "automate")  # junk, cleared
    st = phone.state(cfg)
    assert st["in_call"] is True and "next_alarm" not in st and "foreground_app" not in st
    assert "next_alarm" not in phone.state(cfg, now=time.time() + 9 * 3600)


def test_status_shapes_what_the_agent_does(monkeypatch, tmp_path):
    monkeypatch.setattr(phone, "FILE", tmp_path / "phone.json")
    cfg = Config()
    phone.update(cfg, {"in_call": True, "earbuds": True, "dnd": True}, "automate")
    lines = " ".join(context.senses_lines(types.SimpleNamespace(cfg=cfg), phone.state(cfg), time.time()))
    assert "on a phone call" in lines and "Do Not Disturb on" in lines and "earbuds in" in lines
    core = types.SimpleNamespace(cfg=cfg, userbot=types.SimpleNamespace(ready=lambda: True), discord=None)
    ok, why = asyncio.run(desk.call_owner(core, "urgent"))
    assert not ok and "another phone call" in why  # never rings them mid-call

    from ah.agent.initiative import Initiative
    db = types.SimpleNamespace(execute=lambda *a: types.SimpleNamespace(fetchone=lambda: (0,)))
    ini = Initiative(types.SimpleNamespace(cfg=cfg, agent=types.SimpleNamespace(db=db), voice=None, profile="desk"))
    monkeypatch.setattr("ah.agent.initiative.paused", lambda now=None: False)
    cfg.companion.quiet_hours = ""
    assert ini.blocked(time.time(), urgent=True) == "on a phone call"
    phone.update(cfg, {"in_call": False}, "automate")
    assert ini.blocked(time.time(), urgent=False) == "do not disturb"
    assert ini.blocked(time.time(), urgent=True) == ""  # urgent gets through Do Not Disturb


def test_probably_asleep_from_night_charging(monkeypatch, tmp_path):
    monkeypatch.setattr(phone, "FILE", tmp_path / "phone.json")
    cfg = Config()
    phone.update(cfg, {"_type": "location", "lat": -1.4, "lon": -48.4, "bs": 2}, "owntracks")  # charging
    phone.update(cfg, {"screen_on": False}, "automate")
    night = time.mktime(time.localtime()[:3] + (2, 30, 0, 0, 0, -1))
    lines = " ".join(context.senses_lines(types.SimpleNamespace(cfg=cfg), phone.state(cfg, night), night))
    assert "probably asleep" in lines
    # typing at the PC at 06:50, phone still on the charger: awake, whatever the phone says
    lines = " ".join(context.senses_lines(types.SimpleNamespace(cfg=cfg), phone.state(cfg, night), night, at_pc=True))
    assert "probably asleep" not in lines


def test_pc_sleep_ends_the_at_the_pc_stretch():
    """Windows suspended overnight: the evening's "at the PC" must not run on into the morning."""
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, value TEXT, data TEXT)")
    context.record(db, "pc", "active", now=1000.0)
    assert not context.slept_through(db, 2000.0, 2031.0)  # a normal 30 s tick
    assert context.slept_through(db, 2000.0, 2000.0 + 8 * 3600)
    assert context.last(db, "pc") == (2000.0, "away")  # away from when it went to sleep
    assert context.record(db, "pc", "active", now=2000.0 + 8 * 3600)  # back at the PC: a fresh stretch, from now
