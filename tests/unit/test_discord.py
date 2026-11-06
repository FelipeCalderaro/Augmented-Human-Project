import numpy as np

from ah.channels.discord_bot import FRAME, SILENCE, SUMMARY, QueueSource, addressed, to_asr


def test_addressed():
    assert addressed("Ayre, what's the time?", "Ayre", [], False)
    assert addressed("hey air what's up", "Ayre", ["air"], False)  # a known mis-hearing
    assert not addressed("the airplane is late", "Ayre", ["air"], False)  # whole words only
    assert not addressed("what's the time?", "Ayre", [], False)
    assert addressed("and tomorrow?", "Ayre", [], True)  # follow-up right after her reply


def test_summary_request():
    assert SUMMARY.search("can you summarize this?") and SUMMARY.search("faz um resumo")
    assert not SUMMARY.search("what's up")


def test_to_asr_rates():
    stereo48 = np.zeros((48000, 2), np.float32)  # 1 s of Discord audio
    assert to_asr(stereo48, 48000).shape == (16000,)
    assert to_asr(np.zeros(44100, np.float32), 44100).shape == (16000,)


def test_queue_source_frames():
    src = QueueSource()
    assert src.read() == SILENCE  # nothing synthesized yet: keep the clock going
    src.put(b"\1" * (FRAME + 10))
    src.end()
    assert src.read() == b"\1" * FRAME
    assert src.read() == b"\1" * 10 + b"\0" * (FRAME - 10)  # the tail, padded to a frame
    assert src.read() == b""  # done


def test_reply_without_name_label():
    import types

    from ah.channels.discord_bot import DiscordBot

    bot = types.SimpleNamespace(core=types.SimpleNamespace(persona=types.SimpleNamespace(name="Ayre", name_aliases=["air"])))
    strip = lambda t: DiscordBot.without_name(bot, t)
    assert strip("Ayre: Hi there!") == "Hi there!"
    assert strip("**Ayre:** Hi there!") == "Hi there!"
    assert strip("Ayre, you asked me something") == "Ayre, you asked me something"  # not a label: kept
    assert strip("Hello: the plan") == "Hello: the plan"


def test_spoken_name_from_handle():
    import types

    from ah.channels.discord_bot import spoken_name
    u = lambda name, global_name=None: types.SimpleNamespace(name=name, global_name=global_name, display_name=None)
    assert spoken_name(u("felipe.calderaro")) == "felipe calderaro"
    assert spoken_name(u("BigBoss_77")) == "Big Boss"
    assert spoken_name(u("xX_Volk_Xx")) == "Volk"
    assert spoken_name(u("macragge")) == "macragge"
    assert spoken_name(u("✨ana✨")) == "ana"
    assert spoken_name(u("1234", global_name="Bruno")) == "Bruno"  # nothing sayable left: global name
    assert spoken_name(u("")) == "there"
    member = lambda nick, global_name=None: types.SimpleNamespace(name="volk_1987", global_name=global_name, nick=nick)
    assert spoken_name(member("⚔️ Leinad_Sil ⚔️", "Daniel")) == "Leinad Sil"  # server nickname first
    assert spoken_name(member(None, "Daniel S.")) == "Daniel S"  # no nickname here: their global name
    assert spoken_name(member("🔥🔥")) == "volk"  # nickname with nothing sayable: the handle


def call_bot(members, greet=True):
    import types

    from ah.channels.discord_bot import DiscordBot
    from ah.config import Config
    cfg = Config()
    cfg.discord.greet_newcomers, cfg.discord.owner_id = greet, "1"
    channel = types.SimpleNamespace(name="General", members=members)
    bot = object.__new__(DiscordBot)
    bot.core, bot._greeted = types.SimpleNamespace(cfg=cfg), {}  # bot.cfg reads core.cfg.discord
    bot.vc = types.SimpleNamespace(channel=channel, is_connected=lambda: True)
    return bot, channel


def person(uid, name, bot=False):
    import types
    return types.SimpleNamespace(id=uid, name=name, global_name=None, display_name=None, bot=bot)


def test_roster_and_newcomers():
    import types

    owner, ana, music = person(1, "felipe.calderaro"), person(2, "ana_b"), person(3, "Rythm", bot=True)
    bot, ch = call_bot([owner, ana, music])
    assert bot.roster() == ["felipe calderaro (your user)", "ana b"]  # bots left out, owner marked
    state = lambda c: types.SimpleNamespace(channel=c)
    elsewhere = types.SimpleNamespace(name="AFK")
    assert bot.newcomer(ana, state(None), state(ch))  # joined
    assert not bot.newcomer(ana, state(None), state(ch))  # rejoined right away: not greeted twice
    assert bot.newcomer(person(4, "bruno"), state(elsewhere), state(ch))  # moved in from another channel
    assert not bot.newcomer(owner, state(ch), state(ch))  # muted/unmuted: same channel
    assert not bot.newcomer(music, state(None), state(ch))  # bots aren't greeted
    assert not bot.newcomer(person(5, "carla"), state(ch), state(None))  # left
    off, ch2 = call_bot([], greet=False)
    assert not off.newcomer(person(6, "dani"), state(None), state(ch2))


def test_only_speech_that_could_be_for_her_is_recognised_in_full():
    """88% of the speech recognised in calls was others chatting; it ran on the CPU all call long."""
    import types

    bot, _ = call_bot([])
    bot.follow, bot._spoke_at = (0, 0.0), -1e9
    bot.core.cfg.discord.followup_s, bot.core.cfg.discord.reply_window_s = 8, 6
    bot.core.agent = types.SimpleNamespace(persona=types.SimpleNamespace(name="Ayre", name_aliases=["Aira"]))
    now = 1000.0
    assert bot.whole_needed(1, now)  # the owner, always
    assert not bot.whole_needed(2, now)  # someone else, chatting: only the start
    bot.follow = (2, now - 3)
    assert bot.whole_needed(2, now) and not bot.whole_needed(3, now)  # in a follow-up with her: all of it
    bot.follow, bot._spoke_at = (0, 0.0), now - 2
    assert bot.whole_needed(3, now)  # right after she spoke: an answer needs no name
    bot._spoke_at = -1e9
    bot.set_away(True)
    assert bot.whole_needed(3, now)  # the owner is away: their name can come anywhere
    assert bot.names_her("Ayre, what time is it?") and bot.names_her("aira you there")
    assert not bot.names_her("we should play another round")


def test_barge_in_stops_her_voice_but_keeps_listening():
    """py-cord's vc.stop() also stopped the audio reader: after the first barge-in she heard nothing more."""
    import types

    from ah.channels.discord_bot import stop_playing
    events = []
    vc = types.SimpleNamespace(_player=types.SimpleNamespace(stop=lambda: events.append("player")),
                               _reader=types.SimpleNamespace(stop=lambda: events.append("reader")),
                               stop=lambda: events.append("vc.stop"))
    stop_playing(vc)
    assert events == ["player"]  # the reader (her hearing) is untouched
    stop_playing(types.SimpleNamespace(_player=None))  # nothing playing: no error


def test_away_mode_switches_and_who_counts_as_calling_for_the_owner():
    from ah.channels.discord_bot import AWAY_OFF, AWAY_ON, calls_for
    assert all(AWAY_ON.search(s) for s in ("Mark me as away", "BT, mark me away please", "I'm going away for a bit",
                                           "me marca como ausente", "vou ficar ausente"))
    assert not any(AWAY_ON.search(s) for s in ("he's away", "throw it away", "I'm back"))
    assert all(AWAY_OFF.search(s) for s in ("I'm back", "mark me as back", "voltei"))
    names = {"Felipe", "prometeus", "felipe calderaro"}
    assert all(calls_for(s, names) for s in ("Felipe?", "cadê o Prometeus", "Felípe, you there?", "hey felipe calderaro"))
    assert not any(calls_for(s, names) for s in ("felipetas are cool", "what's up everyone", "promete que vem"))


def test_away_tells_callers_once_and_passes_the_message_on():
    import asyncio
    import types

    owner, ana = person(1, "prometeus"), person(2, "ana_b")
    bot, ch = call_bot([owner, ana], greet=False)
    bot.core.cfg.general.user_name = "Felipe"
    ch.guild = types.SimpleNamespace(get_member=lambda uid: owner if uid == 1 else None)
    said, sent = [], []

    async def say_in_call(text):
        said.append(text)

    async def notify(text, urgency="normal"):
        sent.append(text)
    bot.say_in_call, bot.core.notify = say_in_call, notify
    assert bot.owner_names() >= {"Felipe", "prometeus"}
    bot.set_away(True)
    state = lambda c: types.SimpleNamespace(channel=c)
    assert bot.newcomer(person(4, "bruno"), state(None), state(ch))  # told even with greetings off
    assert asyncio.run(bot.tell_away(2, "ana b", "Felipe, are you coming tonight?"))
    assert not asyncio.run(bot.tell_away(2, "ana b", "Felipe?"))  # again within 2 min: not repeated
    assert said == ["Felipe is away right now, ana b. I'll let them know you called."]
    assert sent == ['ana b called for you in the Discord call #General: "Felipe, are you coming tonight?"']
    bot.set_away(False)
    assert not bot.newcomer(person(5, "carla"), state(None), state(ch))  # back, greetings off: no greeting


def test_a_shared_location_reaches_the_agent_with_where_and_how_long(monkeypatch):
    import asyncio
    import types

    from ah.agent import phone, senses
    from ah.channels import telegram
    monkeypatch.setattr(phone, "load", lambda: {"lat": -23.5, "lon": -46.6, "place": "away"})

    async def address(lat, lon):
        return "Av. Paulista, 1000, São Paulo"
    monkeypatch.setattr(senses, "address", address)
    asked = []

    async def ask_agent(core, text, approve, react=None):
        asked.append(text)
        return "You're on Paulista; the dentist is 12 min from here."
    monkeypatch.setattr(telegram, "ask_agent", ask_agent)
    core = types.SimpleNamespace(cfg=types.SimpleNamespace(phone=types.SimpleNamespace(home="")))
    out = asyncio.run(telegram.location_turn(core, 60, None))
    assert out.startswith("You're on Paulista") and "live location for the next 60 min" in asked[0]
    assert "Av. Paulista" in asked[0] and "No home is set" in asked[0]


def test_a_live_location_is_followed_and_only_spoken_up_when_it_matters(monkeypatch):
    import asyncio
    import time
    import types

    from ah.agent import phone, senses
    from ah.channels import telegram
    pos = {"lat": -23.5600, "lon": -46.6500, "place": "away"}
    monkeypatch.setattr(phone, "load", lambda: dict(pos))

    async def address(lat, lon):
        return "somewhere"
    monkeypatch.setattr(senses, "address", address)
    answers, asked, sent = ["Started.", "You're at work, 5 min early.", "SKIP", "Rain here in 20 min."], [], []

    async def ask_agent(core, text, approve, react=None):
        asked.append(text)
        return answers.pop(0)
    monkeypatch.setattr(telegram, "ask_agent", ask_agent)

    async def send(t):
        sent.append(t)
    ph = types.SimpleNamespace(home="x", live_move_km=1.0, live_every_min=10)  # Settings → Phone location
    core = types.SimpleNamespace(cfg=types.SimpleNamespace(phone=ph))
    t0 = time.time()
    asyncio.run(telegram.location_turn(core, 60, None))
    assert "live location for the next 60 min" in asked[0] and "keep it on" in asked[0]
    move = lambda **kw: (pos.update(kw), asyncio.run(telegram.live_moved(core, None, send, now=t0 + kw.pop("_dt"))))[1]  # noqa: E731
    assert move(lat=-23.5605, _dt=60) == ""  # 50 m, a minute later: nothing
    assert move(place="work", _dt=120).startswith("You're at work")  # arrived: at once
    assert move(lat=-23.60, _dt=400) == ""  # 4.5 km but only 5 min since: not yet
    ph.live_move_km = 50  # set higher in Settings: even 5 km later on doesn't ask
    assert move(lat=-23.605, _dt=850) == "" and len(asked) == 2
    ph.live_move_km = 1.0
    assert move(lat=-23.61, _dt=900) == ""  # past 1 km and 10 min: asked, the agent said SKIP
    assert move(lat=-23.66, _dt=1600).startswith("Rain")  # asked again, and it matters
    assert move(place="home", _dt=4000) == ""  # the hour is over: no longer followed
    assert sent == ["You're at work, 5 min early.", "Rain here in 20 min."] and len(asked) == 4
    # Extended to another hour in Telegram (an edit, not a new share): the update's own end time follows it again.
    pos.update(place="away")
    asyncio.run(telegram.live_moved(core, None, send, now=t0 + 4100, until=t0 + 7700))
    assert telegram.LIVE["until"] == t0 + 7700
    answers.append("Welcome home.")
    assert move(place="home", _dt=4200) == "Welcome home." and len(asked) == 5  # arriving reacts again
    from ah.agent.initiative import _live_said
    assert _live_said("home", t0 + 4300) and not _live_said("home", t0 + 4600)  # the loop doesn't say it twice


def test_newcomer_greeting_is_spoken(monkeypatch):
    import asyncio

    from ah.channels import discord_bot
    from ah.voice import session

    ana = person(2, "ana_b")
    bot, ch = call_bot([ana])
    bot.cfg.newcomer_greeting = "Hi {who}, welcome to {channel}."
    import types
    bot.core.agent = types.SimpleNamespace(persona=types.SimpleNamespace(name="BT"))  # a set line: no LLM call
    bot.reply_lock, said = asyncio.Lock(), []

    async def speak(pieces, lang):
        said.extend([p async for p in pieces])
    bot._speak = speak
    real_sleep = asyncio.sleep
    monkeypatch.setattr(discord_bot.asyncio, "sleep", lambda s: real_sleep(0))
    monkeypatch.setattr(session, "_default_language", lambda cfg: "en-US")
    asyncio.run(bot._greet_newcomer(ana))
    assert said == ["Hi ana b, welcome to General."]
    ch.members.clear()  # left before the greeting: say nothing
    said.clear()
    asyncio.run(bot._greet_newcomer(ana))
    assert said == []


def test_discord_message_tool(monkeypatch):
    """ "Greet Ana on Discord for me" from Telegram: found by name, said in her call or sent as a DM, and always
    asked first (it speaks for the user)."""
    import asyncio
    import types

    ana = person(2, "ana_b")
    ana.voice = None
    sent, said = [], []

    async def dm(text):
        sent.append(text)
    ana.send = dm
    bot, ch = call_bot([ana])
    async def query_members(query, limit):
        return []  # Discord's search finds nobody else
    guild = types.SimpleNamespace(voice_channels=[ch], members=[ana], query_members=query_members)
    bot.bot = types.SimpleNamespace(guilds=[guild])
    bot.status = "ready"

    async def say(text):
        said.append(text)
    bot.say_in_call = say
    tool = bot.message_tool()
    assert tool.risk_for({}) == "outbound" and "discord" not in tool.channels  # guests can't use it
    ok, msg = asyncio.run(tool.fn("Ana", "Hi Ana, Felipe says hello!", "message"))
    assert ok and sent == ["Hi Ana, Felipe says hello!"]
    ok, msg = asyncio.run(tool.fn("ana", "Hello", "voice"))
    assert not ok and "isn't in a voice call" in msg  # no call: suggests a message instead
    ana.voice = types.SimpleNamespace(channel=ch)  # in the call the bot is in
    ok, msg = asyncio.run(tool.fn("ana b", "Welcome, Ana!", "voice"))
    assert ok and said == ["Welcome, Ana!"]
    ok, msg = asyncio.run(tool.fn("zorro", "x", "message"))
    assert not ok and "can't find" in msg


def test_bt_portuguese_aliases():
    import tomllib

    from ah.config import ROOT
    from ah.voice.addressing import loose_address, vocative
    f = ROOT / "data" / "personas" / "bt7274" / "persona.toml"  # the real file (tests otherwise use a temp DATA)
    if not f.exists():
        import pytest
        pytest.skip("no BT-7274 persona in this checkout")
    bt = tomllib.loads(f.read_text("utf-8"))
    hit = lambda t: vocative(t, bt["name"], bt["name_aliases"]) or loose_address(t, bt["name"], bt["name_aliases"])
    for text in ("Bê tê, qual é o plano?", "be te me ajuda", "Bete, liga a luz", "oi vê tê", "BT, status report",
                 "Titã, me ajuda aqui", "Titan, what's next", "BT 7274, relatório", "bê tê sete dois sete quatro, oi"):
        assert hit(text), text
    for text in ("Titanfall 2 is great", "Titanic was long", "But I think so"):
        assert not hit(text), text


def test_fire_keeper_aliases():
    import tomllib

    import pytest

    from ah.config import ROOT
    from ah.voice.addressing import loose_address, vocative
    f = ROOT / "data" / "personas" / "firekeeper" / "persona.toml"
    if not f.exists():
        pytest.skip("no Fire Keeper persona in this checkout")
    p = tomllib.loads(f.read_text("utf-8"))
    hit = lambda t: vocative(t, p["name"], p["name_aliases"]) or loose_address(t, p["name"], p["name_aliases"])
    for t in ("Fire Keeper, how are you", "Keeper, what should I do", "Guardiã do fogo, me ajuda", "Maiden, are you there"):
        assert hit(t), t
    for t in ("Keep it down please", "Keeping busy today", "Guarda isso pra mim", "Fire is hot"):
        assert not hit(t), t


def test_new_personas_load_and_are_called_only_by_name():
    """C.C., Tanya, Lena, Lucy: each loads from its real files, answers to its names in English and Portuguese,
    and short names don't match everyday words (the 0.8 rule for short names)."""
    import tomllib

    import pytest

    from ah.config import ROOT
    from ah.voice.addressing import loose_address, vocative
    cases = {
        "cc": (["C.C., what do you want", "CC, are you there", "Cê cê, me ajuda"], ["I see, that's fine", "See you later"]),
        "tanya": (["Tanya, report", "Tânia, o que acha", "Major Degurechaff, status"], ["Thank you so much", "Tanto faz"]),
        "lena": (["Lena, what's the plan", "Vladilena, are you there", "Handler One, status"],
                 ["Lean on me", "Lend me that", "Linha de chegada", "Line it up", "Learn this"]),
        "lucy": (["Lucy, check this", "Lúci, me ajuda", "Lucyna, are you there"], ["Lucky me", "Lucro alto", "Juicy burger"]),
    }
    for pid, (yes, no) in cases.items():
        d = ROOT / "data" / "personas" / pid
        if not d.exists():
            pytest.skip(f"no {pid} persona in this checkout")
        p = tomllib.loads((d / "persona.toml").read_text("utf-8"))
        assert (d / "SOUL.md").read_text("utf-8").count("{user_name}") >= 3 and p["voice_style"]["intensity"]
        hit = lambda t: vocative(t, p["name"], p["name_aliases"]) or loose_address(t, p["name"], p["name_aliases"])
        for t in yes:
            assert hit(t), (pid, t)
        for t in no:
            assert not hit(t), (pid, t)


def test_lilith_aliases():
    from ah.voice.addressing import loose_address, vocative
    al = ["lillith", "lilite", "lílite"]
    hit = lambda t: vocative(t, "Lilith", al) or loose_address(t, "Lilith", al)
    for t in ("Lilith, what do you think", "Lilit tell me", "Lílite, me ajuda", "Lillith are you there"):
        assert hit(t), t
    for t in ("Little by little", "Light the fire", "Lista de compras", "Lili, vem cá", "Literally nothing"):
        assert not hit(t), t


def test_reply_to_her_last_turn_from_anyone():
    """volk: "BT how are you?" / BT: "Fully operational, Pilot." / leinadsil: "Que bom, e o que você pode fazer?"
    The third turn is to BT although nobody says his name."""
    from ah.channels.discord_bot import answers_me
    others = ["prometeusvolk", "ana b", "ana"]
    yes = lambda t, since=2.0, turns=0: answers_me(t, others, since, turns, 8.0)
    assert yes("Que bom, e o que você pode fazer?")
    assert yes("and what can you do")  # no punctuation from the recognizer
    assert yes("E como funciona isso", turns=1)  # the second turn since she spoke still counts
    assert not yes("Que bom, e o que você pode fazer?", since=12.0)  # too long after her
    assert not yes("o que você acha", turns=2)  # the talk has moved on between the others
    assert not yes("Ana, você viu isso?")  # said to someone else, by name
    assert not yes("Nice")  # a reaction, not a turn to answer
    assert not yes("vou pegar água")  # "I'll get water": no you/question cue
    assert not yes("o que você pode fazer", since=-1.0)  # started while she was still talking


def test_barge_in_in_calls():
    """Regression: talking over her in a Discord call never stopped her. The person she's answering (or the
    owner) talking for >= bargein.min_speech_ms, and still talking, stops her; others and a short "mm" don't."""
    import threading

    from ah.channels.discord_bot import DiscordBot
    bot, _ = call_bot([])
    bot.lock, bot.follow = threading.Lock(), (2, 0.0)  # she's answering user 2; the owner is "1"
    now = 100.0
    # An entry is what _on_pcm records: [user, chunks, last packet, started at]. This test once had the two times
    # the other way round, matching a bug that read them swapped, so it passed while barge-in never fired.
    bot.speech = {2: [person(2, "ana"), [], now - 0.05, now - 0.6]}
    assert bot.barge_in_by(now) == "ana"
    bot.speech = {2: [person(2, "ana"), [], now - 0.05, now - 0.2]}  # "mm": too short
    assert bot.barge_in_by(now) is None
    bot.speech = {2: [person(2, "ana"), [], now - 0.8, now - 2.0]}  # stopped talking already
    assert bot.barge_in_by(now) is None
    bot.speech = {3: [person(3, "bruno"), [], now - 0.05, now - 2.0]}  # someone else chatting
    assert bot.barge_in_by(now) is None
    bot.speech = {1: [person(1, "volk"), [], now, now - 0.7]}  # the owner always can
    assert bot.barge_in_by(now) == "volk"
    # And the layout really is what the receive thread writes: a fresh entry, then a packet 0.6 s later.
    bot.speech, bot._last_speaker_end = {}, {}
    bot.cfg.max_speakers, bot.cfg.end_of_speech_ms, bot._group_conversation_until = 4, 500, 0.0
    import time as _t
    bot._on_pcm(person(1, "volk"), b"\x00" * 10)
    bot.speech[1][3] -= 0.6  # it started 0.6 s ago
    bot._on_pcm(person(1, "volk"), b"\x00" * 10)
    assert bot.barge_in_by(_t.monotonic()) == "volk"


def test_barged_reply_stops_and_closes():
    import asyncio
    import types

    from ah.channels.discord_bot import DiscordBot
    played, closed = [], []

    class Engine:
        sample_rate = 24000

        async def stream(self, text, lang):
            for _ in range(5):
                yield np.zeros(2400, np.float32)

    bot, _ = call_bot([])
    bot.core.voice = types.SimpleNamespace(engines=types.SimpleNamespace(engine_for=lambda l, live=False: Engine()))
    bot.lock, bot._barged, bot.speech = __import__("threading").Lock(), False, {}
    bot._spoke_at, bot._turns_since_spoke = 0.0, 0
    bot.vc = types.SimpleNamespace(is_connected=lambda: True, is_playing=lambda: bool(played),
                                   play=lambda src: played.append(src))

    async def pieces():
        try:
            yield "First sentence here. "
            bot._barged = True  # the user talked over her during the first sentence
            yield "Second sentence that must never be spoken. "
        finally:
            closed.append(1)
    asyncio.run(bot._speak(pieces()))
    assert closed == [1] and len(played) == 1  # the run was closed; playback never restarted


def test_call_replies_speak_the_output_language():
    """Regression: asked in Portuguese, BT's English reply went to the Portuguese voice (a Portuguese accent)."""
    import asyncio
    import types

    from ah.channels.discord_bot import DiscordBot
    from ah.config import Config
    picked = []

    class Stop(Exception):
        pass

    def engine_for(lang, live=False):
        picked.append(lang)
        raise Stop
    cfg = Config()
    bot = object.__new__(DiscordBot)
    bot.core = types.SimpleNamespace(cfg=cfg, voice=types.SimpleNamespace(engines=types.SimpleNamespace(engine_for=engine_for)))
    bot.vc = types.SimpleNamespace(is_connected=lambda: True)

    async def nothing():
        yield ""
    for spoken in ("pt-BR", "en-US", "ja-JP"):
        try:
            asyncio.run(bot._speak(nothing(), spoken))
        except Stop:
            pass
    assert picked == [cfg.general.reply_language] * 3


def test_discord_and_voice_notes_detect_language():
    """Regression: with Settings language fixed to English, Portuguese in a Discord call came back empty."""
    import inspect

    from ah.channels import discord_bot
    from ah.speech import notes
    import re
    calls = re.findall(r"asr\.transcribe, (\w+), (\w+)\)", inspect.getsource(discord_bot))
    assert len(calls) >= 3 and all(auto == "True" for _, auto in calls), calls  # every call: language detected
    assert "asr.transcribe, pcm, True" in inspect.getsource(notes.transcribe)


def test_desk_tools_not_on_discord():
    import types

    from ah.agent.core import Agent
    from ah.agent.tools import Tool

    async def join():
        return "joined"

    t = Tool("discord_join_call", "Join", join, risk="write")
    from ah.config import Config
    agent = types.SimpleNamespace(tools={t.name: t}, hub=None, cfg=Config())
    names = lambda ch: [s["function"]["name"] for s in Agent.tool_schemas(agent, ch)]
    assert names("voice") == names("text") == ["discord_join_call"]
    assert names("discord") == [] == names("discord_voice")  # untrusted channels never get desk tools

