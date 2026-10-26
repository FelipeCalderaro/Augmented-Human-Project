"""Pocket emotion clips: <voice>.<emotion>.wav is cloned alongside the voice and spoken when the reply's
[[emotion]] tag asks for it; no clip for that emotion -> the plain voice."""
import asyncio
import threading
import types

import torch

from ah.speech import tts_engine
from ah.speech.tts_engine import PocketEngine, emotion_clips


class Model:
    has_voice_cloning, sample_rate = True, 24000

    def get_state_for_audio_prompt(self, src, truncate=False):
        return str(src)

    def generate_audio_stream(self, state, text, stop=None):
        self.used = state
        yield torch.zeros(10)


def test_emotion_clip_is_cloned_and_picked_by_the_tag(tmp_path, monkeypatch):
    import pocket_tts
    monkeypatch.setattr(pocket_tts, "export_model_state", lambda state, path: open(path, "w").close(), raising=False)
    monkeypatch.setattr(tts_engine, "reference_clip", lambda wav: wav)
    for name in ("sukuna.wav", "sukuna.serious.wav", "sukuna.bogus.wav", "other.sad.wav"):
        (tmp_path / name).write_bytes(b"RIFF")
    assert [e for e, _ in emotion_clips(tmp_path, "sukuna")] == ["serious"]

    eng = PocketEngine.__new__(PocketEngine)
    model = Model()
    eng.voices_dir, eng.models, eng.locks, eng.states, eng.voice_status = tmp_path, {"en": model}, {
        "en": threading.Lock()}, {}, {}
    eng.set_persona(types.SimpleNamespace(voice="sukuna", pocket_stock_voice="javert"))

    async def say(emotion):
        tts_engine.set_emotion(emotion)
        async for _ in eng.stream("hi", "en-US"):
            pass
        return model.used
    try:
        assert asyncio.run(say("serious")).endswith("sukuna.serious.wav")
        assert asyncio.run(say("sad")).endswith("sukuna.wav")  # no sad clip: the plain voice
    finally:
        tts_engine.set_emotion("neutral")
