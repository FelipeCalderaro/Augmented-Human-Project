"""Sub-second replies: live conversation speaks with tts.live_engine, voice notes with tts.engine; two GPU
engines are never loaded together; the first piece may end at a comma, later ones are whole sentences."""
from ah.config import Config
from ah.persona import Persona
from ah.speech import tts_engine
from ah.speech.chunker import ClauseChunker


class Fake(tts_engine.TTSEngine):
    languages, sample_rate = {"en"}, 24000

    def __init__(self, cfg, persona):
        pass


def engines(monkeypatch, engine, live):
    loaded = []
    for name, gpu in (("kokoro", False), ("pocket", False), ("indextts2", True), ("chatterbox", True)):
        cls = type(name, (Fake,), {"name": name, "slow_start": gpu})
        monkeypatch.setitem(tts_engine.ENGINES, name, cls)
    monkeypatch.setattr(tts_engine, "free_sidecars", lambda keep: loaded.append(sorted(keep)))
    monkeypatch.setattr(tts_engine.threading, "Thread", lambda target, args=(), name="", **k: type(
        "T", (), {"start": lambda self: None if name == "tts-idle" else target(*args)})())  # loads run inline
    cfg = Config()
    cfg.tts.engine, cfg.tts.live_engine = engine, live
    return tts_engine.TTS(cfg, Persona(id="p", name="P", soul="x")), loaded


def test_live_and_quality_engines(monkeypatch):
    t, freed = engines(monkeypatch, "indextts2", "pocket")
    assert "indextts2" not in t.engines  # a GPU main engine waits for its first use
    t.describe()
    assert "indextts2" not in t.engines  # Settings looking doesn't load it
    assert t.engine_for("en-US").name == "pocket"  # first voice note: the live voice while it loads...
    assert t.engine_for("en-US").name == "indextts2"  # ...then the main engine
    assert t.engine_for("en-US", live=True).name == "pocket"
    assert freed == [["", "kokoro", "pocket"]]  # every other sidecar stops, the on-demand one's leftover too
    assert not t.unload_if_idle()  # just used
    assert t.unload_if_idle(now=t.used["indextts2"] + 11 * 60) and "indextts2" not in t.engines  # 10 min idle


def test_two_gpu_engines_become_one(monkeypatch):
    t, _ = engines(monkeypatch, "indextts2", "chatterbox")
    assert set(t.engines) == {"chatterbox", "kokoro"}
    assert t.engine_for("en-US").name == t.engine_for("en-US", live=True).name == "chatterbox"


def test_first_piece_may_end_at_a_comma():
    c = ClauseChunker.live()
    out = c.push("Well, that is a really good question, and here is the long answer to it. Next one, short. ")
    assert out == ["Well, that is a really good question,", "and here is the long answer to it.",
                   "Next one, short."]
    assert ClauseChunker.live(False).push("Well, that is a really good question, and so on. ") == [
        "Well, that is a really good question, and so on."]
