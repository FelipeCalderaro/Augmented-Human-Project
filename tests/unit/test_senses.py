"""The senses added for Jarvis: travel time and "time to leave", new anime episodes, PC health, phone extras
(notifications, car, screen time), watch HRV against a baseline, air quality, and the Discord call."""
import asyncio
import time
import types

from ah.agent import context, phone, senses, weather
from ah.config import Config


def test_new_episodes_between_polls():
    before = [{"id": 1, "title": "Frieren", "next_ep": 12, "next_at": 0}, {"id": 2, "title": "X", "next_ep": 3}]
    after = [{"id": 1, "title": "Frieren", "next_ep": 13, "next_at": 0}, {"id": 2, "title": "X", "next_ep": 3},
             {"id": 3, "title": "New", "next_ep": 1}]
    assert senses.new_episodes(before, after) == ["Frieren episode 12 is out"]


def test_downloads_finished_but_not_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(senses, "DOWNLOADS", tmp_path)
    (tmp_path / "game.zip").write_bytes(b"x")
    (tmp_path / "movie.mkv.crdownload").write_bytes(b"x")
    assert senses.pc_health()["downloaded"] == ["game.zip"]


def test_travel_time_and_leave_now(monkeypatch):
    async def geocode(place):
        return (-23.5, -46.6)

    async def drive(a, b):
        return 25
    monkeypatch.setattr(senses, "geocode", geocode)
    monkeypatch.setattr(senses, "drive_minutes", drive)
    now = time.time()
    start = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now + 3000))
    ev = [{"id": "e1", "title": "Volleyball", "start": start[:-2] + ":" + start[-2:], "location": "Gym X"}]
    t = asyncio.run(senses.travel(ev, (-23.6, -46.7), now))
    assert t["minutes"] == 25 and abs(t["leave"] - (now + 3000 - 35 * 60)) < 2
    core = types.SimpleNamespace(travel=t)
    assert "leave by" in context.senses_lines(core, {}, now)[0]
    assert asyncio.run(senses.travel(ev, None, now)) is None  # no location: no guess


def test_phone_extras_and_hrv(tmp_path, monkeypatch):
    monkeypatch.setattr(phone, "FILE", tmp_path / "phone.json")
    cfg = Config()
    phone.update(cfg, {"car": True}, "macrodroid")
    phone.update(cfg, {"screen_time_min": 240}, "macrodroid")
    phone.update(cfg, {"notification": {"app": "WhatsApp", "title": "Laya: are you coming?"}}, "macrodroid")
    st = phone.state(cfg)
    assert st["car"] and st["activity"] == "driving" and st["screen_time_min"] == 240
    assert st["notifications"][-1]["title"] == "Laya: are you coming?"
    day = time.strftime("%Y-%m-%d")
    for v in (60, 60, 60):  # a baseline around 60 ms, then a much lower reading
        phone.update(cfg, {"app_version": "1", "heart_rate_variability": [{"rmssd_millis": v, "time": f"{day}T08:00:00Z"}]}, "hc")
    phone.update(cfg, {"app_version": "1", "heart_rate_variability": [{"avg": 30, "time": f"{day}T09:00:00Z"}]}, "hc")
    lines = context.senses_lines(types.SimpleNamespace(), phone.state(cfg), time.time())
    assert any("well below their usual" in line for line in lines)
    assert any("connected to the car" in line for line in lines) and any("4 h 0 min" in line for line in lines)


def test_air_quality_alert():
    out = weather.analyze({"current": {"weather_code": 0}, "air": {"current": {"us_aqi": 152}}})
    assert "air quality 152" in out["summary"] and any("poor air quality" in a for a in out["alerts"])


def test_mail_lines():
    core = types.SimpleNamespace(mail=[{"id": "1", "from": "Boss", "subject": "Report due"}])
    assert context.senses_lines(core, {}, time.time()) == ["Unread email: Boss: Report due."]


def test_discord_call_rings_then_speaks_when_they_join():
    from ah.channels.discord_bot import DiscordBot

    b = DiscordBot.__new__(DiscordBot)
    said, dms, joined = [], [], []
    ch = types.SimpleNamespace(name="General", jump_url="https://discord.com/channels/1/2", guild=types.SimpleNamespace(name="Home"))
    b.status, b.calling, b.vc = "ready", "", None
    b.core = types.SimpleNamespace(cfg=types.SimpleNamespace(discord=types.SimpleNamespace(owner_id="42", call_channel="")),
                                   persona=types.SimpleNamespace(name="BT"), telegram=None)
    b.owner_call = lambda: None
    b._call_channel = lambda: ch

    async def join(c):
        joined.append(c.name)

    async def dm(text):
        dms.append(text)
        return True

    async def say(text):
        said.append(text)
    b.join, b.dm_owner, b._say_now = join, dm, say

    async def ring():
        out = await b.call_owner("Your volleyball starts in 20 min.", wait_s=0.05)
        assert b.calling == "Your volleyball starts in 20 min."  # waiting for them to pick up
        await asyncio.sleep(0.15)
        return out
    out = asyncio.run(ring())
    assert joined == ["General"] and "calling you" in dms[0] and ch.jump_url in dms[0]
    assert b.calling == "" and "Calling them" in out  # unanswered: given up after wait_s


def test_steam_watch_tells_when_a_friend_starts_a_game_and_learns_it(tmp_path, monkeypatch):
    """"Tell me when Kairan joins a game": not on first sight (already playing), not for staying in it; their
    play becomes a habit signal. And a Health Connect night lands in the log at its real times, once."""
    import asyncio
    import sqlite3
    import types

    from ah.agent import context, steam
    monkeypatch.setattr(steam, "WATCH", tmp_path / "w.json")
    steam._save([{"id": "7", "name": "Kairan", "game": "counter", "once": False}])
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, value TEXT, data TEXT)")
    told = []

    async def notify(text, urgency="normal"):
        told.append(text)
    core = types.SimpleNamespace(agent=types.SimpleNamespace(db=db), notify=notify)

    def see(game, state="online"):
        core.friends = [{"id": "7", "name": "Kairan", "game": game, "state": state, "last_seen": 0}]
        v = steam.status(core.friends[0])
        if context.record(db, "friend:Kairan", v):
            asyncio.run(context.friend_alert(core, "Kairan", v))
    see("Counter-Strike 2")  # first sight, already playing
    see("")
    see("Counter-Strike 2")
    see("Counter-Strike 2")  # still playing: no repeat
    see("Dota 2")  # not the game watched
    assert told == ["Kairan just started playing Counter-Strike 2 on Steam."]
    assert context.say("friend:Kairan", "Dota 2") == "Kairan playing Dota 2"
    assert context.record_night(db, {"woke": "2026-10-26 07:30", "slept_h": 7.5})
    assert not context.record_night(db, {"woke": "2026-10-26 07:30", "slept_h": 7.5})  # once
    rows = db.execute("SELECT value, time(ts, 'unixepoch', 'localtime') FROM events WHERE kind='sleep' ORDER BY ts").fetchall()
    assert rows == [("asleep", "00:00:00"), ("awake", "07:30:00")]
