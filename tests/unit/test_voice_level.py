"""Voice evening-out (quiet clones like Lucy's brought up, loud ones down, no clipping), saving what she says,
"send it to my Telegram/Discord", and "leave the call"."""
import asyncio
import types

import numpy as np

from ah.config import Config
from ah.speech import tts_engine as te


class Fake(te.TTSEngine):
    name, sample_rate, languages = "fake", 24000, {"en"}

    def __init__(self, amp):
        self.amp = amp

    async def stream(self, text, lang):
        t = np.arange(2400) / 24000
        for _ in range(10):
            yield (self.amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def facade(amp, cfg=None, pid="lucy"):
    t = object.__new__(te.TTS)
    t.cfg, t.persona_id, t.levels = cfg or Config(), pid, {}
    t.engines, t.primary, t.fallback, t.live, t.on_demand = {"fake": Fake(amp)}, "fake", "fake", "fake", ""
    return t


def rms_out(t) -> float:
    async def go():
        return np.concatenate([c async for c in t.engine_for("en-US").stream("hi", "en-US")])
    a = asyncio.run(go())
    assert float(np.max(np.abs(a))) <= 0.98 + 1e-6  # never clips
    return float(np.sqrt(np.mean(a[2400:] ** 2)))  # after the first chunk set the level


def test_quiet_and_loud_voices_come_out_alike():
    quiet, loud = rms_out(facade(0.02)), rms_out(facade(0.5))  # Lucy's quiet clip vs a hot one
    assert abs(quiet - 0.08) < 0.01 and abs(loud - 0.08) < 0.03
    off = Config()
    off.tts.normalize = False
    assert abs(rms_out(facade(0.02, off)) - 0.02 / np.sqrt(2)) < 0.002  # untouched when turned off
    t = facade(0.02)
    assert t.engine_for("en-US").name == "fake" and t.engine_for("en-US").sample_rate == 24000  # still the engine


def test_save_audio_writes_wav_and_text(tmp_path):
    cfg = Config()
    cfg.tts.save_audio, cfg.general.data_dir = True, str(tmp_path)
    rms_out(facade(0.1, cfg, "cc"))
    wavs = list(tmp_path.glob("tts/*/*-cc-fake.wav"))
    assert len(wavs) == 1 and wavs[0].with_suffix(".txt").read_text("utf-8") == "hi"


def test_orb_resting_states_and_discord():
    """The orb's new states: discord (not "muted") in a call; gaming / quiet / away / idle when nothing happens."""
    from ah.voice.session import VoiceSession
    v = object.__new__(VoiceSession)
    v.cfg, v.room, v.muted, v.in_discord, v.approving, v.working = Config(), None, False, False, False, False
    v.agent_state, v.user_speaking, v.profile = "idle", False, "desk"
    v.cfg.companion.quiet_hours = ""  # never quiet
    v.away = lambda: False
    assert v._resting_state() == "idle"
    v.away = lambda: True
    assert v._resting_state() == "away"
    v.profile = "game"
    assert v._resting_state() == "gaming"  # gaming wins over away
    v.profile, v.cfg.companion.quiet_hours = "desk", "0-24"
    assert v._resting_state() == "quiet"


def test_console_follows_the_voice_state_like_the_floating_sphere():
    """The console isn't in the LiveKit room: listening/talking reach it on the live bus, once per change."""
    from ah.voice.session import VoiceSession
    v = object.__new__(VoiceSession)
    v.cfg, v.room, v.muted, v.in_discord, v.approving, v.working = Config(), None, False, False, False, False
    v.agent_state, v.user_speaking, v.profile = "idle", False, "desk"
    v.cfg.companion.quiet_hours = ""
    v.away = lambda: False
    bus = []
    v.publish = lambda kind, **d: bus.append((kind, d))
    v._set_state(user="speaking")
    v._set_state(user="speaking")  # no change: not published again
    v._set_state(agent="speaking", user="silent")
    v.event("emotion", name="happy", intensity=1)
    assert bus == [("voice_state", {"state": "listening"}), ("voice_state", {"state": "speaking"}),
                   ("voice_event", {"event": "emotion", "name": "happy", "intensity": 1})]


def test_mic_off_for_a_game_clears_a_half_heard_turn():
    """The game's sound started a turn, the unload cut the mic mid-word: "speaking" stayed, and the unload line
    queued for the desk waited for silence forever."""
    from ah.voice.session import VoiceSession
    v = object.__new__(VoiceSession)
    v.cfg, v.room, v.session, v.muted, v.in_discord, v.approving, v.working = Config(), None, None, False, False, False, False
    v.agent_state, v.user_speaking, v.profile, v.unloaded, v._muted_by_unload = "idle", True, "game", False, False
    v.cfg.companion.quiet_hours = ""
    v.away = lambda: False
    v.publish = None
    v.set_mic(unloaded=True)
    assert not v.user_speaking  # the queued line can be spoken now


def test_cpu_voices_stay_on_during_a_game():
    t = object.__new__(te.TTS)
    for live, cpu in (("pocket", True), ("kokoro", True), ("fishspeech", False), ("cosyvoice", False)):
        t.live = live
        assert t.cpu_live() is cpu, live


def test_send_to_me_and_leave_the_call():
    from ah.agent import desk
    from ah.channels.discord_bot import LEAVE
    sent = []

    class Tg:
        def ready(self): return True
        async def send_owner(self, text, voice=False, silent=False): sent.append(("telegram", text, voice))

    class Dc:
        async def dm_owner(self, text): sent.append(("discord", text)); return True

    core = types.SimpleNamespace(telegram=Tg(), discord=Dc(), cfg=Config(), voice=None, profile="desk")
    tool = next(t for t in desk.tools(core) if t.name == "send_to_me")
    assert {"discord_voice", "voice", "telegram"} <= tool.channels  # also from inside a call
    assert asyncio.run(tool.fn("the list", "telegram", False))[0] and asyncio.run(tool.fn("the link", "discord", False))[0]
    assert sent == [("telegram", "the list", False), ("discord", "the link")]
    for t in ("BT, leave the call", "you can leave the discord channel", "disconnect from voice", "Pode sair",
              "sai da call", "desconecta do discord", "You can go."):
        assert LEAVE.search(t), t
    for t in ("I'll leave it to you", "Can you call my mom", "leave a note", "sair para jantar"):
        assert not LEAVE.search(t), t


def test_game_unload_keeps_a_cpu_voice_and_says_why(monkeypatch):
    """2026-10-30: every Cyberpunk unload muted the desk (Pocket counted as a GPU voice), cutting off its own line."""
    from ah.agent import desk, rank
    from ah.main import Core
    from ah.speech import tts_engine as te
    c = object.__new__(Core)
    c.cfg, c.unloaded_for, c.game, c.llm_status = Config(), "", "Cyberpunk 2077", "loaded"
    c.runtime = types.SimpleNamespace(kind="lmstudio")
    c.events = types.SimpleNamespace(publish=lambda *a, **k: None)
    c.agent = types.SimpleNamespace(persona=types.SimpleNamespace(id="p", name="P", phrases={}))
    calls, said = [], []
    engines = object.__new__(te.TTS)
    engines.live = "pocket"
    c.voice = types.SimpleNamespace(set_mic=lambda **k: calls.append(k), engines=engines, session=object(), muted=False,
                                    asr=types.SimpleNamespace(unload=lambda: None), say_proactive=said.append)
    monkeypatch.setattr(rank, "stop", lambda: None)
    monkeypatch.setattr(desk, "presence", lambda core: {"at_pc": True})
    monkeypatch.setattr("ah.agent.phrases.say", lambda *a, **k: "Entering lowest budget mode.")
    asyncio.run(c.unload_models("you're playing Cyberpunk 2077"))
    assert said == ["Entering lowest budget mode."]
    assert calls == [{"unloaded": True}]  # no speaker_off: the line isn't cut off and the desk isn't muted
