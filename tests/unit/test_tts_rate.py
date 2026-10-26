"""Regression: Fish (44.1 kHz) loaded after the session fixed its rate at Kokoro's 24 kHz, and played in slow
motion. Whatever an engine's rate, one second of its audio must come out as one second at the output rate."""
import asyncio
import types

import numpy as np

from ah.voice.tts_plugin import PersonaTTS


class Engine:
    def __init__(self, rate):
        self.sample_rate, self.name = rate, f"fake{rate}"

    async def stream(self, text, lang):
        for _ in range(10):  # 1 s in 100 ms chunks
            yield np.zeros(self.sample_rate // 10, np.float32)


def seconds_out(rate: int) -> float:
    engines = types.SimpleNamespace(engine_for=lambda lang, live=False: Engine(rate), primary="fake", live="fake")
    t = object.__new__(PersonaTTS)
    t.engines = engines
    pushed = []
    emitter = types.SimpleNamespace(push=pushed.append)
    asyncio.run(PersonaTTS.speak(t, "hello", emitter, "en-US"))
    return sum(len(b) for b in pushed) / 2 / PersonaTTS.RATE


def test_every_engine_rate_plays_at_real_speed():
    for rate in (24000, 44100, 48000):
        assert abs(seconds_out(rate) - 1.0) < 0.02, rate
