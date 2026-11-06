"""Integrations working together: the Telegram account (login, profile, two-way calls), Steam, sense status in
Settings, the latest phone ping, one way to message or call the owner, secrets and the persona picture via the API."""
import asyncio
import time
import types

import numpy as np

from ah.agent import context, desk, phone, steam
from ah.channels import userbot
from ah.config import Config
from ah.persona import Persona

from test_api import AUTH, api  # noqa: F401  (the fixture)


# --- the Telegram account ----------------------------------------------------------------------------
def test_turns_end_after_silence_and_drop_clicks():
    t, loud, quiet = userbot.Turns(), np.full(4800, 0.1, np.float32), np.zeros(4800, np.float32)  # 100 ms each
    assert t.push(quiet) is None and not t.buf  # silence before speech isn't kept
    assert all(t.push(loud) is None for _ in range(5))  # 500 ms of speech
    assert all(t.push(quiet) is None for _ in range(5))  # 500 ms quiet: not yet over
    said = t.push(quiet)  # 600 ms: the end
    assert said is not None and said.size == 11 * 4800 and not t.buf
    t.push(loud)  # 100 ms: a click, under min_ms
    assert all(t.push(quiet) is None for _ in range(6))


class FakeTg:
    def __init__(self, username="old", need_password=False):
        self.sent, self.username, self.need_password, self.signed = [], username, need_password, []
        self.first_name = "Old"

    async def __call__(self, req):
        self.sent.append(type(req).__name__)
        if type(req).__name__ == "UpdateUsernameRequest":
            self.username = req.username
        if type(req).__name__ == "UpdateProfileRequest":
            self.first_name = req.first_name

    async def get_me(self):
        return types.SimpleNamespace(username=self.username, id=1, first_name=self.first_name, last_name=None)

    async def upload_file(self, path):
        return path

    async def send_code_request(self, phone):
        self.signed.append(("code", phone))

    async def sign_in(self, phone=None, code=None, password=None):
        from telethon.errors import SessionPasswordNeededError
        if code and self.need_password:
            raise SessionPasswordNeededError(request=None)
        self.signed.append(("in", code or password))

    def add_event_handler(self, *a):
        pass


def make_ub(tmp_path, monkeypatch, tg):
    monkeypatch.setattr(userbot, "DATA", tmp_path)
    monkeypatch.setattr(userbot, "client", lambda: tg)
    core = types.SimpleNamespace(cfg=Config(), persona=Persona(id="p", name="Ayre", description="x" * 100), voice=None)
    core.cfg.telegram.owner_id = "42"
    ub = userbot.Userbot(core)
    monkeypatch.setattr(ub, "_calls", lambda: asyncio.sleep(0))
    return ub


def test_profile_follows_the_persona(tmp_path, monkeypatch):
    from ah import persona as store
    monkeypatch.setattr(store, "PERSONAS", tmp_path / "personas")
    (tmp_path / "personas" / "p").mkdir(parents=True)
    tg = FakeTg()
    ub = make_ub(tmp_path, monkeypatch, tg)
    asyncio.run(ub.apply_persona(ub.core.persona))
    assert tg.sent == ["UpdateProfileRequest", "UpdateUsernameRequest"] and tg.username == "AugmentedHumanProject"
    assert ub.name == "Ayre" and ub.info()["name"] == "Ayre"  # read back from Telegram, shown in Settings
    (tmp_path / "personas" / "p" / "avatar.png").write_bytes(b"png")
    asyncio.run(ub.apply_persona(ub.core.persona))
    asyncio.run(ub.apply_persona(ub.core.persona))  # same picture: not uploaded again (rate limits)
    assert tg.sent[2:] == ["UpdateProfileRequest", "UploadProfilePhotoRequest", "UpdateProfileRequest"]


def test_login_from_settings_with_two_step_password(tmp_path, monkeypatch):
    tg = FakeTg(need_password=True)
    ub = make_ub(tmp_path, monkeypatch, tg)
    monkeypatch.setattr(ub, "apply_persona", lambda p: asyncio.sleep(0))
    assert asyncio.run(ub.send_code("+5591999999999")) == "code sent"
    assert asyncio.run(ub.sign_in("12345")) == "password needed"
    assert asyncio.run(ub.sign_in("", "pw")) == "ready" and ub.me == "@old"
    assert tg.signed == [("code", "+5591999999999"), ("in", "pw")]


def test_dm_does_what_the_bot_does(tmp_path, monkeypatch):
    """Parity with the bot: shared location, voice note in and out, approvals answered by message."""
    import contextlib
    import io

    from ah.channels import telegram
    tg, out, places, resolved = FakeTg(), [], [], []
    tg.action = lambda chat, kind: contextlib.nullcontext()
    tg.send_message = lambda chat, text, silent=False: asyncio.sleep(0, out.append(("msg", text)))
    tg.send_file = lambda chat, f, voice_note=False: asyncio.sleep(0, out.append(("voice", f.name)))
    ub = make_ub(tmp_path, monkeypatch, tg)
    ub.status, ub.core.voice = "ready", object()
    ub.core.agent = types.SimpleNamespace(resolve=lambda aid, yes, always=False: resolved.append((aid, yes)) or True)
    monkeypatch.setattr(userbot.phone, "update", lambda cfg, fix, src: places.append((fix, src)))
    monkeypatch.setattr(userbot.phone, "load", lambda: {"place": "at work"})
    monkeypatch.setattr(userbot.notes, "transcribe", lambda core, audio: asyncio.sleep(0, "what's next"))
    monkeypatch.setattr(userbot.notes, "synthesize", lambda core, text: asyncio.sleep(0, io.BytesIO(b"ogg")))
    monkeypatch.setattr(telegram, "ask_agent", lambda core, text, approve, react: asyncio.sleep(0, f"re: {text}"))

    def dm(text="", geo=None, voice=None, sender=42):
        async def reply(t): out.append(("reply", t))
        async def download(kind): return b"opus"
        return types.SimpleNamespace(sender_id=sender, chat_id=sender, id=7, raw_text=text, document=None,
                                     message=types.SimpleNamespace(geo=geo), voice=voice, audio=None,
                                     video_note=None, video=None, reply=reply, download_media=download)

    asyncio.run(ub._dm(dm(geo=types.SimpleNamespace(lat=-1.4, long=-48.5))))
    # The agent hears where they are and answers (it used to be a fixed "Got it: you're at work.").
    assert places == [({"lat": -1.4, "lon": -48.5}, "telegram")] and out[-1][1].startswith("re: (I just shared my location")
    assert "at work" in out[-1][1]
    asyncio.run(ub._dm(dm(voice=object())))
    assert out[-2:] == [("reply", "re: what's next"), ("voice", "reply.ogg")]  # a voice note gets one back
    asyncio.run(ub.ask({"id": "a1", "summary": "Delete the event?"}))
    assert out[-1][1].startswith("I need your OK to: Delete the event.")
    asyncio.run(ub._dm(dm("yes")))
    assert resolved == [("a1", True)] and out[-1] == ("reply", "Approved") and ub.asked is None
    asyncio.run(ub._dm(dm("hi", sender=9)))  # a stranger: ignored
    assert out[-1] == ("reply", "Approved")


def test_call_speaks_in_real_time_frames(tmp_path, monkeypatch):
    ub = make_ub(tmp_path, monkeypatch, FakeTg())
    frames = []

    class Engine:
        sample_rate = 24000

        async def stream(self, text, lang):
            yield np.zeros(2400, np.float32)  # 100 ms at 24 kHz

    async def send_frame(chat, device, data):
        frames.append((chat, len(data)))

    ub.core.voice = types.SimpleNamespace(engines=types.SimpleNamespace(engine_for=lambda lang, live: Engine()))
    ub.calls, ub.in_call = types.SimpleNamespace(send_frame=send_frame), True
    t0 = time.monotonic()
    asyncio.run(ub.say("Hello there."))
    assert frames == [(42, userbot.FRAME * 2)] * 10  # 100 ms at 48 kHz, 10 ms per frame, s16le
    assert time.monotonic() - t0 >= 0.09 and not ub.speaking  # played out before it listens again


def test_incoming_call_audio_is_counted_and_heard(tmp_path, monkeypatch):
    from pytgcalls.types import Device, Direction, Frame, StreamFrames
    ub = make_ub(tmp_path, monkeypatch, FakeTg())
    heard = []

    async def fake_heard(pcm, listen=None):
        heard.append(pcm.size)
    monkeypatch.setattr(ub, "_heard", fake_heard)

    def frames(level, n, chat=42, direction=Direction.INCOMING):
        pcm = (np.full(480, level) * 32767).astype("<i2").tobytes()  # 10 ms
        return StreamFrames(chat, direction, Device.MICROPHONE, [Frame(1, pcm, Frame.Info())] * n)

    async def go():
        await ub._update(None, frames(0.1, 50, chat=7))  # someone else's call: ignored
        await ub._update(None, frames(0.1, 50, direction=Direction.OUTGOING))
        await ub._update(None, frames(0.1, 50))  # 500 ms speech
        await ub._update(None, frames(0.0, 60))  # 600 ms silence: the end
        await asyncio.sleep(0)
    asyncio.run(go())
    assert heard == [110 * 480] and ub.rx["frames"] == 110 and ub.rx["outgoing"] == 1 and ub.rx["peak"] > 0.09
    ub._log_audio("test")  # the summary line doesn't fail on real counts


def test_slow_reply_gets_a_filler_and_a_hang_up_gets_a_message(tmp_path, monkeypatch):
    ub = make_ub(tmp_path, monkeypatch, FakeTg())
    ub.core.cfg.agent.filler_ms, ub.in_call = 100, True
    spoken, messages = [], []

    async def run(session, text, channel):
        await asyncio.sleep(0.3)  # slower than filler_ms
        yield types.SimpleNamespace(type="text_delta", text="It's sunny. ")
        ub.in_call = False  # they hang up mid-answer
        yield types.SimpleNamespace(type="text_delta", text="Bring water.")

    async def speak(pieces):
        async for p in pieces:
            if ub.in_call:
                spoken.append(p)

    async def send_owner(text):
        messages.append(text)
    ub.core.agent = types.SimpleNamespace(run=run)
    monkeypatch.setattr(ub, "_speak", speak)
    monkeypatch.setattr(ub, "send_owner", send_owner)
    asyncio.run(ub.reply("weather?"))
    assert spoken[0].strip() in ("Hmm.", "Right.", "Let me see.") and "It's sunny. " in spoken
    assert messages == ["It's sunny. Bring water."]


def test_streaming_recognition_downsamples_and_finishes_with_the_tail(monkeypatch):
    from ah.speech import asr as asr_mod
    pushed = []

    class Seg:
        def __init__(self, asr, lang): pass
        def push(self, x): pushed.append(x.size)
        def finalize(self): pushed.append("final")
        def hypothesis(self): return types.SimpleNamespace(text="hello there")

    monkeypatch.setattr(asr_mod, "Segment", Seg)

    async def go():
        listen = userbot.Listen(object())
        for _ in range(25):  # 250 ms of 48 kHz in 10 ms frames
            listen.feed(np.full(480, 0.1, np.float32))
            await asyncio.sleep(0)
        return await listen.finish()
    assert asyncio.run(go()) == "hello there"
    assert sum(n for n in pushed if n != "final") == 25 * 160 and pushed[-1] == "final"  # 16 kHz, nothing lost
    assert len(pushed) >= 3  # pushed in blocks while "talking", not all at the end


def test_barge_in_stops_it_and_keeps_their_words_and_echo_raises_the_bar(tmp_path, monkeypatch):
    ub = make_ub(tmp_path, monkeypatch, FakeTg())
    ub.core.voice = types.SimpleNamespace(asr=object())
    monkeypatch.setattr(userbot, "Listen", lambda asr: types.SimpleNamespace(feed=lambda p: None))
    ub.speaking, loud, echo = True, np.full(480, 0.2, np.float32), np.full(480, 0.02, np.float32)
    for _ in range(40):
        ub._while_speaking(echo, 0.02)  # its own echo: below the barge-in level
    assert not ub.barged
    for _ in range(50):
        ub._while_speaking(loud, 0.2)  # 500 ms of them talking over it
    assert ub.barged and ub.turns.buf  # stopped, and their words so far start their turn
    level = ub.barge_level
    ub.from_barge = True
    monkeypatch.setattr(ub, "reply", lambda *a, **k: asyncio.sleep(0))

    async def nothing(): return ""
    asyncio.run(ub._heard(np.zeros(4800, np.float32), types.SimpleNamespace(finish=nothing)))
    assert ub.barge_level == level * 1.5  # it was nothing: echo, so the next barge-in needs more


def test_its_own_echo_right_after_speaking_is_ignored(tmp_path, monkeypatch):
    from pytgcalls.types import Device, Direction, Frame, StreamFrames
    ub = make_ub(tmp_path, monkeypatch, FakeTg())
    ub.talk_until = time.monotonic() - 0.1  # it just stopped talking: within the echo tail
    loud = (np.full(480, 0.1) * 32767).astype("<i2").tobytes()
    asyncio.run(ub._update(None, StreamFrames(42, Direction.INCOMING, Device.MICROPHONE, [Frame(1, loud, Frame.Info())] * 30)))
    assert ub.rx["echo_tail"] == 30 and not ub.turns.buf


def test_approval_answered_by_voice_and_end_call_after_goodbye(tmp_path, monkeypatch):
    ub = make_ub(tmp_path, monkeypatch, FakeTg())
    resolved, hung = [], []
    ub.core.agent = types.SimpleNamespace(resolve=lambda aid, yes, always=False: resolved.append((aid, yes, always)) or True)
    monkeypatch.setattr(ub, "reply", lambda *a, **k: (_ for _ in ()).throw(AssertionError("not a new turn")))
    ub.pending = {"id": "a1", "summary": "Send the email to Ana", "can_trust": True}

    async def said(text):
        return text
    asyncio.run(ub._heard(np.zeros(4800, np.float32), types.SimpleNamespace(finish=lambda: said("Yes, always."))))
    assert resolved == [("a1", True, True)] and ub.pending is None

    async def hang_up():
        hung.append(1)
        ub.in_call = False
    monkeypatch.setattr(ub, "hang_up", hang_up)
    ub.in_call = False
    assert ub.end_call() == ""  # not in a call
    ub.in_call, ub.last_text = True, "Thanks, bye."  # they said goodbye: no need to ask first

    async def go():
        async with ub.reply_lock:  # a reply (the goodbye) is being spoken: wait for it
            assert ub.end_call().startswith("Hanging up") and not hung and ub.hang_up_after
        ub.end_call()  # nothing being said: now
        await asyncio.sleep(0)
    asyncio.run(go())
    assert hung


def test_privacy_blocked_call_says_how_to_fix_it(tmp_path, monkeypatch):
    ub = make_ub(tmp_path, monkeypatch, FakeTg())
    ub.status, ub.me, ub.calls = "ready", "@AugmentedHumanProject", object()
    ub.core.voice = object()

    class UserPrivacyRestrictedError(Exception):
        pass

    async def refused():
        raise UserPrivacyRestrictedError("The user's privacy settings do not allow you to do this")
    monkeypatch.setattr(ub, "_connect", refused)
    out = asyncio.run(ub.call_owner("hi"))
    assert "Privacy and Security → Calls → Always allow → add @AugmentedHumanProject" in out


def test_end_call_tool_picks_the_call_in_progress():
    left = []

    class Dc:
        def in_call(self): return True
        async def leave(self): left.append(1)

    core = types.SimpleNamespace(userbot=None, discord=Dc(), cfg=Config(), voice=None, telegram=None)
    tool = next(t for t in desk.tools(core) if t.name == "end_call")
    assert "discord_voice" in tool.channels
    assert asyncio.run(tool.fn()) == (True, "Left the Discord call.") and left == [1]
    core.discord = None
    assert not asyncio.run(tool.fn())[0]


# --- one way to reach the owner ----------------------------------------------------------------------
def test_message_and_call_fall_back_across_integrations():
    got = []

    class Ub:
        in_call = False

        def ready(self): return True
        async def send_owner(self, text, voice=False, silent=False): got.append(("ub", text)); return True
        async def call_owner(self, reason): return "The call didn't go through (timeout)."

    class Dc:
        async def dm_owner(self, text): got.append(("dc", text)); return True
        async def call_owner(self, reason): return "Calling on Discord."

    class Bot:
        def ready(self): return True
        async def send_owner(self, text, voice=False, silent=False): got.append(("bot", text))

    core = types.SimpleNamespace(telegram=Bot(), userbot=Ub(), discord=Dc())  # both up: the account is the main one
    assert asyncio.run(desk.message_owner(core, "hi")) == "Telegram, from the agent's own account"
    core.telegram = None
    # Calls: Telegram only; a failure is reported, not hidden behind a Discord call they didn't ask for
    assert asyncio.run(desk.call_owner(core, "urgent")) == (False, "The call didn't go through (timeout).")
    assert asyncio.run(desk.call_owner(core, "urgent", "discord")) == (True, "Calling on Discord.")
    core.userbot, core.discord = None, None
    assert asyncio.run(desk.message_owner(core, "hi")) == "" and not asyncio.run(desk.call_owner(core, "x"))[0]
    assert got == [("ub", "hi")]


def test_what_reaches_telegram_is_in_the_telegram_chat():
    """Regression: a job told them about the "STF extension"; asked about it on Telegram, the agent had no idea."""
    notes = []

    class Ub:
        def ready(self): return True
        async def send_owner(self, text, voice=False, silent=False): return True

    agent = types.SimpleNamespace(note=lambda sid, role, text, ch="voice": notes.append((sid.split(":")[0], role, text, ch)))
    core = types.SimpleNamespace(telegram=None, userbot=Ub(), discord=None, agent=agent)
    asyncio.run(desk.message_owner(core, "TSE paused results: STF extension"))
    assert notes == [("telegram", "assistant", "TSE paused results: STF extension", "telegram")]


def test_tunnel_check_names_the_port_on_a_502(monkeypatch):
    """Regression: hub.public_port 6421 (meant 4621): every webhook got Cloudflare's 502, Settings said nothing."""
    import aiohttp

    class Resp:
        status = 502
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass

    class Session:
        seen = []
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        def get(self, url, timeout=None): Session.seen.append(url); return Resp()

    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    cfg = Config()
    cfg.hub.public_url, cfg.hub.public_port = "https://t.example.com/phone", 6421
    core = types.SimpleNamespace(cfg=cfg)
    asyncio.run(context.refresh(core, context._tunnel))
    st = core.sense_status["tunnel"]
    assert not st["ok"] and "port 6421" in st["said"] and Session.seen == ["https://t.example.com/phone"]
    Resp.status = 401  # the hub answered (no token): reachable
    asyncio.run(context.refresh(core, context._tunnel))
    assert core.sense_status["tunnel"]["ok"]


# --- senses ------------------------------------------------------------------------------------------
def test_steam_friends_and_wishlist_sales(monkeypatch):
    monkeypatch.setattr(steam.config, "secret", lambda k: "key")
    monkeypatch.setattr(steam, "_names", {})

    async def get(s, url, **p):
        if "GetFriendList" in url:
            return {"friendslist": {"friends": [{"steamid": "1"}, {"steamid": "2"}]}}
        if "GetPlayerSummaries" in url:
            return {"response": {"players": [{"steamid": "1", "personaname": "Ana", "personastate": 1,
                                              "gameextrainfo": "Elden Ring"},
                                             {"steamid": "2", "personaname": "Bo", "personastate": 0, "lastlogoff": 5}]}}
        if "GetWishlist" in url:
            return {"response": {"items": [{"appid": 10}, {"appid": 20}, {"appid": 30}]}}
        if p.get("filters") == "price_overview":
            return {"10": {"success": True, "data": {"price_overview": {"discount_percent": 50, "final_formatted": "R$ 10"}}},
                    "20": {"success": True, "data": []},  # free game
                    "30": {"success": True, "data": {"price_overview": {"discount_percent": 0}}}}
        return {str(p["appids"]): {"data": {"name": "Hades"}}}

    monkeypatch.setattr(steam, "_get", get)
    me = "76561197960435530"
    assert asyncio.run(steam.friends(me)) == [
        {"id": "1", "name": "Ana", "game": "Elden Ring", "state": "online", "last_seen": 0}]
    assert [f["state"] for f in asyncio.run(steam.friends(me, everyone=True))] == ["online", "offline"]
    assert asyncio.run(steam.wishlist_sales(me, "br")) == [
        {"appid": 10, "discount": 50, "price": "R$ 10", "name": "Hades"}]


def test_steam_profile_name_resolves_to_steamid64(monkeypatch):
    monkeypatch.setattr(steam.config, "secret", lambda k: "key")
    monkeypatch.setattr(steam, "_ids", {})
    asked = []

    async def get(s, url, **p):
        asked.append(p["vanityurl"])
        return {"response": {"success": 1, "steamid": "76561197960435530"} if p["vanityurl"] == "Prometeus___"
                else {"success": 42}}
    monkeypatch.setattr(steam, "_get", get)
    for who in ("Prometeus___", "https://steamcommunity.com/id/Prometeus___/", "76561197960435530"):
        assert asyncio.run(steam.steamid64(None, who)) == "76561197960435530"
    assert asked == ["Prometeus___"]  # resolved once, then remembered; a number isn't looked up
    try:
        asyncio.run(steam.steamid64(None, "nobody"))
        raise AssertionError("expected an error")
    except ValueError as e:
        assert "SteamID64" in str(e)


def test_sense_errors_never_show_api_keys():
    import aiohttp
    core = types.SimpleNamespace()

    async def _friends(core):
        raise aiohttp.ClientResponseError(types.SimpleNamespace(real_url="https://x/?key=SECRET"), (), status=400,
                                          message="Bad Request")
    asyncio.run(context.refresh(core, _friends))
    assert "SECRET" not in core.sense_status["friends"]["said"] and "400" in core.sense_status["friends"]["said"]


def test_reach_line_lists_only_working_routes():
    up = types.SimpleNamespace(ready=lambda: True, calls=object(), in_call=False, status="ready")
    down = types.SimpleNamespace(ready=lambda: False, calls=None, in_call=False, status="error")
    core = types.SimpleNamespace(telegram=down, userbot=up, discord=None)
    line = context.reach_line(core)
    assert "your Telegram account" in line and "Telegram call to their phone" in line and "Telegram bot" not in line
    assert context.reach_line(types.SimpleNamespace(telegram=None, userbot=None, discord=None)) == ""


def test_awareness_explains_a_young_log_and_no_trust():
    from ah.agent.core import Agent
    from test_api import Script
    cfg = Config()
    agent = Agent(cfg, Script(), Persona(id="t", name="T", soul="s"))
    db = agent.db
    db.execute("DELETE FROM events")
    now = time.time()
    context.record(db, "pc", "active", now - 3600)
    context.record(db, "app", "Code", now - 1800)
    core = types.SimpleNamespace(cfg=cfg, agent=agent, initiative=types.SimpleNamespace(
        rounds=[(now - 60, "nothing"), (now - 30, "cooldown"), (now - 10, "told")]), voice=None, discord=None,
        profile="desk", game="")
    a = context.awareness(core, now)
    texts = " ".join(w["text"] for w in a["why"])
    assert "1 h old" in texts and "3 checks" in texts and "cooldown (1)" in texts
    assert {e["kind"] for e in a["timeline"]} == {"pc", "app"} and a["counts"] == {"pc": 1, "app": 1}


def test_sense_status_for_settings():
    core = types.SimpleNamespace()

    async def _money(core): return "2 accounts"
    async def _friends(core): raise RuntimeError("401 Unauthorized")
    async def _weather(core): return None  # off: no status

    for fn in (_money, _friends, _weather):
        asyncio.run(context.refresh(core, fn))
    s = core.sense_status
    assert s["money"]["ok"] and s["money"]["said"] == "2 accounts"
    assert not s["friends"]["ok"] and "401" in s["friends"]["said"] and "weather" not in s


def test_location_question_reads_the_latest_ping_even_when_stale(monkeypatch, tmp_path):
    from ah.agent import senses
    monkeypatch.setattr(phone, "FILE", tmp_path / "phone.json")
    cfg = Config()
    assert not asyncio.run(phone.last_ping(cfg))["known"]
    phone.update(cfg, {"_type": "location", "lat": -1.4, "lon": -48.4, "batt": 80}, "owntracks")

    async def address(lat, lon): return "Av. Nazaré, Belém"
    monkeypatch.setattr(senses, "address", address)
    p = asyncio.run(phone.last_ping(cfg, now=time.time() + 5 * 3600))  # 5 h old: state() would say unknown
    assert p["known"] and p["address"] == "Av. Nazaré, Belém" and p["minutes_ago"] == 300 and p["from"] == "owntracks"
    assert "phone_location" in {t.name for t in phone.tools(types.SimpleNamespace(cfg=cfg))}


# --- the API -----------------------------------------------------------------------------------------
def test_secrets_are_set_from_settings_only_for_known_keys(api, monkeypatch):  # noqa: F811
    from ah.api import server
    saved = {}
    monkeypatch.setattr(server.config, "set_secret", lambda k, v: saved.update({k: v}))

    async def t(c, core, _):
        started = []
        core.start_userbot = lambda: started.append(1)
        put = lambda k, v: c.put("/api/secret", json={"key": k, "value": v}, headers=AUTH)  # noqa: E731
        assert (await put("AH_API_TOKEN", "x")).status == 400  # not settable from here
        assert (await put("STEAM_API_KEY", "a b")).status == 400
        assert (await put("TELEGRAM_API_ID", "abc")).status == 400
        r = await put("TELEGRAM_API_ID", "123")
        assert r.status == 200 and not (await r.json())["restart"] and started == [1]
        assert (await (await put("DISCORD_BOT_TOKEN", "tok")).json())["restart"]
        assert saved == {"TELEGRAM_API_ID": "123", "DISCORD_BOT_TOKEN": "tok"}
        h = await (await c.get("/health", headers=AUTH)).json()
        assert h["secrets"]["STEAM_API_KEY"] is False and "senses" in h
        core.userbot = None
        assert (await c.post("/api/userbot/code", json={"phone": "+5591999999999"}, headers=AUTH)).status == 409
    api(t)


def test_persona_picture_upload(api, monkeypatch, tmp_path):  # noqa: F811
    from ah import persona as store
    monkeypatch.setattr(store, "PERSONAS", tmp_path / "personas")
    store.save(Persona(id="t", name="T", soul="s"))

    async def t(c, core, _):
        pushed = []
        core.push_profile = lambda p: pushed.append(p.id)
        assert (await c.put("/api/personas/t/avatar", data=b"GIF89a", headers=AUTH)).status == 400
        assert (await c.get("/api/personas/t/avatar", headers=AUTH)).status == 404
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 10
        assert (await c.put("/api/personas/t/avatar", data=png, headers=AUTH)).status == 200
        jpg = b"\xff\xd8\xff" + b"0" * 10
        assert (await c.put("/api/personas/t/avatar", data=jpg, headers=AUTH)).status == 200
        assert [p.name for p in (tmp_path / "personas" / "t").glob("avatar.*")] == ["avatar.jpg"]  # replaced
        assert await (await c.get("/api/personas/t/avatar", headers=AUTH)).read() == jpg
        assert pushed == ["t", "t"]  # the active persona: Discord and Telegram update now
    api(t)
