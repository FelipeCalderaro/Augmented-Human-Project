"""PersonaTTS: LiveKit streaming TTS over our engines (6.12), in the active persona's voice, chunked by ClauseChunker (6.10).

LLM tokens arrive via push_text; each completed sentence is normalized (CHK-04) and synthesized at once, and
every generated audio chunk is pushed downstream immediately in 20 ms frames (AUD-05, TTS-10). session.say()
with a plain string (greetings, notify, phrases) goes through the same sentence-by-sentence path.

The language of each reply comes from the reply's own first sentence (or the fixed system language), never
from what the user said: an English reply sent to the Portuguese voice model came out garbled (TTS-04).
"""
from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np
from livekit import rtc
from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions, tts, utils
from loguru import logger

from ah.speech.chunker import ClauseChunker, normalize
from ah.speech.tts_engine import TTS as Engines


class PersonaTTS(tts.TTS):
    RATE = 48000  # LiveKit's own rate. Fixed: engines differ (Kokoro/Pocket 24 kHz, Fish 44.1 kHz) and a GPU engine
    # loads after the session starts; audio pushed at the wrong rate played in slow motion.

    def __init__(self, engines: Engines, lang: Callable[[str], str], split_clauses: bool = False,
                 first_clause: bool = True):
        super().__init__(capabilities=tts.TTSCapabilities(streaming=True), sample_rate=self.RATE, num_channels=1)
        self.engines = engines
        self.lang = lang  # text -> BCP-47 language of that text (or the fixed system language)
        self.chunker = ClauseChunker if split_clauses else lambda: ClauseChunker.live(first_clause)

    @property
    def model(self) -> str:
        return self.engines.live

    def synthesize(self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS):
        return _Chunked(tts=self, input_text=text, conn_options=conn_options)

    def stream(self, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS):
        return _Stream(tts=self, conn_options=conn_options)

    async def speak(self, text: str, emitter: tts.AudioEmitter, lang: str) -> None:
        engine = self.engines.engine_for(lang, live=True)
        r = rtc.AudioResampler(engine.sample_rate, self.RATE, num_channels=1) if engine.sample_rate != self.RATE else None
        t0, first, samples = time.perf_counter(), None, 0
        async for chunk in engine.stream(normalize(text, lang), lang):
            first = first or (time.perf_counter() - t0) * 1000
            samples += len(chunk)
            pcm = (np.clip(chunk, -1, 1) * 32767).astype("<i2").tobytes()
            for data in ([bytes(f.data) for f in r.push(bytearray(pcm))] if r else [pcm]):
                emitter.push(data)
        for f in r.flush() if r else []:
            emitter.push(bytes(f.data))
        from ah import flow
        from ah.speech.tts_engine import _current
        took, audio_s = time.perf_counter() - t0, samples / engine.sample_rate
        flow.model("tts", f"{engine.name}: {audio_s:.1f} s of speech", first, chars=len(text), audio_s=round(audio_s, 2),
                   rtf=round(took / audio_s, 3) if audio_s else 0.0, emotion=_current["emotion"])


class _Chunked(tts.ChunkedStream):
    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        t: PersonaTTS = self._tts
        output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=t.sample_rate, num_channels=1,
                                  mime_type="audio/pcm", frame_size_ms=20)
        lang = t.lang(self.input_text)
        chunker = t.chunker()
        for piece in [*chunker.push(self.input_text), *chunker.flush()]:  # first sentence plays while the next renders
            await t.speak(piece, output_emitter, lang)


class _Stream(tts.SynthesizeStream):
    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        t: PersonaTTS = self._tts
        rid = utils.shortuuid()
        output_emitter.initialize(request_id=rid, sample_rate=t.sample_rate, num_channels=1,
                                  mime_type="audio/pcm", frame_size_ms=20, stream=True)
        output_emitter.start_segment(segment_id=rid)
        lang = None  # decided on the first sentence, then fixed for the whole reply (TTS-04)
        chunker = t.chunker()

        async def say(piece: str) -> None:
            nonlocal lang
            if lang is None:
                lang = t.lang(piece)
                logger.debug("tts: reply in {} ({})", lang, t.engines.engine_for(lang, live=True).name)
            self._mark_started()
            await t.speak(piece, output_emitter, lang)

        async for data in self._input_ch:
            for piece in chunker.flush() if isinstance(data, self._FlushSentinel) else chunker.push(data):
                await say(piece)
        for piece in chunker.flush():
            await say(piece)
        output_emitter.end_segment()
