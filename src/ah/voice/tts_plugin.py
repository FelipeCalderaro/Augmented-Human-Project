"""PersonaTTS: LiveKit streaming TTS over our engines (6.12), in the active persona's voice, chunked by ClauseChunker (6.10).

LLM tokens arrive via push_text; each completed clause is normalized (CHK-04) and synthesized at once,
and every generated audio chunk is pushed downstream immediately in 20 ms frames (AUD-05, TTS-10).
"""
from __future__ import annotations

from collections.abc import Callable

import numpy as np
from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions, tts, utils

from ah.speech.chunker import ClauseChunker, normalize
from ah.speech.tts_engine import TTS as Engines


class PersonaTTS(tts.TTS):
    def __init__(self, engines: Engines, lang: Callable[[], str], split_clauses: bool = False):
        sr = {e.sample_rate for e in engines.engines.values()}
        if len(sr) != 1:
            raise ValueError(f"engines disagree on sample rate: {sr}")
        super().__init__(capabilities=tts.TTSCapabilities(streaming=True), sample_rate=sr.pop(), num_channels=1)
        self.engines = engines
        self.lang = lang  # reply language follows the last transcript (TTS-04)
        self.chunker = ClauseChunker if split_clauses else ClauseChunker.sentences

    @property
    def model(self) -> str:
        return self.engines.primary

    def synthesize(self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS):
        return _Chunked(tts=self, input_text=text, conn_options=conn_options)

    def stream(self, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS):
        return _Stream(tts=self, conn_options=conn_options)

    async def speak(self, text: str, emitter: tts.AudioEmitter, lang: str) -> None:
        engine = self.engines.engine_for(lang)
        async for chunk in engine.stream(normalize(text, lang), lang):
            emitter.push((np.clip(chunk, -1, 1) * 32767).astype("<i2").tobytes())


class _Chunked(tts.ChunkedStream):
    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        t: PersonaTTS = self._tts
        output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=t.sample_rate, num_channels=1,
                                  mime_type="audio/pcm", frame_size_ms=20)
        await t.speak(self.input_text, output_emitter, t.lang())


class _Stream(tts.SynthesizeStream):
    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        t: PersonaTTS = self._tts
        rid = utils.shortuuid()
        output_emitter.initialize(request_id=rid, sample_rate=t.sample_rate, num_channels=1,
                                  mime_type="audio/pcm", frame_size_ms=20, stream=True)
        output_emitter.start_segment(segment_id=rid)
        lang = t.lang()  # fixed for the whole reply, never switched mid-reply (TTS-04)
        chunker = t.chunker()
        async for data in self._input_ch:
            pieces = chunker.flush() if isinstance(data, self._FlushSentinel) else chunker.push(data)
            for piece in pieces:
                self._mark_started()
                await t.speak(piece, output_emitter, lang)
        for piece in chunker.flush():
            await t.speak(piece, output_emitter, lang)
        output_emitter.end_segment()
