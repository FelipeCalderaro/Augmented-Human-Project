"""NemotronSTT (6.5): a streaming LiveKit STT over speech/asr.py.

LiveKit gives a streaming STT continuous audio and expects it to end utterances itself, so each stream
runs a Silero VAD stream (the session's model) and decodes only from speech start, with a pre-roll ring
covering the VAD's detection delay, to speech end (ASR-02): the CPU idles while nobody speaks.
Interim words go out per 560 ms chunk (ASR-10); the final ~150 ms after speech ends.
"""
from __future__ import annotations

import asyncio
import collections
import time
import uuid
from collections.abc import Callable

import numpy as np
from livekit import rtc
from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions, stt, utils, vad
from livekit.agents.types import NOT_GIVEN, NotGivenOr

from ah import flow
from ah.speech.asr import SAMPLE_RATE, NemotronASR, Segment

PREROLL_S = 0.6  # 300 ms of speech before VAD fires (ASR-02) + Silero's own activation delay
MIN_PUSH = SAMPLE_RATE // 10  # hand audio to the decoder in >= 100 ms pieces
HEAD = int((PREROLL_S + 0.8) * SAMPLE_RATE)  # SPK-02: 800 ms of speech after the pre-roll


class NemotronSTT(stt.STT):
    def __init__(self, asr: NemotronASR, vad_model: vad.VAD, on_language: Callable[[str], None] | None = None,
                 on_head: Callable[[np.ndarray], None] | None = None,
                 on_segment: Callable[[np.ndarray], None] | None = None,
                 on_frame: Callable[[np.ndarray], None] | None = None):
        super().__init__(capabilities=stt.STTCapabilities(streaming=True, interim_results=True))
        self.asr = asr
        self.vad = vad_model
        self.on_language = on_language
        self.on_head = on_head or (lambda pcm: None)  # SPK-02: the first 800 ms of each segment, for the speaker check
        self.on_segment = on_segment or (lambda pcm: None)  # the whole segment (enrollment)
        self.on_frame = on_frame or (lambda pcm: None)  # every input frame, 16 kHz (echo test)

    @property
    def model(self) -> str:
        return "nemotron-3.5-asr-streaming-0.6b-int4"

    @property
    def provider(self) -> str:
        return "local"

    async def _recognize_impl(self, buffer: utils.AudioBuffer, *, language: NotGivenOr[str] = NOT_GIVEN,
                              conn_options: APIConnectOptions) -> stt.SpeechEvent:
        frame = rtc.combine_audio_frames(buffer)
        hyp = await asyncio.to_thread(self.asr.transcribe, _to_16k_float(frame))
        return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                               alternatives=[stt.SpeechData(language=hyp.language, text=hyp.text)])

    def stream(self, *, language: NotGivenOr[str] = NOT_GIVEN,
               conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS) -> "NemotronStream":
        return NemotronStream(stt=self, conn_options=conn_options, sample_rate=SAMPLE_RATE)


class NemotronStream(stt.RecognizeStream):
    async def _run(self) -> None:
        owner: NemotronSTT = self._stt
        vad_stream = owner.vad.stream()
        ring: collections.deque[np.ndarray] = collections.deque()
        ring_len = 0
        work: asyncio.Queue = asyncio.Queue()  # ("audio", pcm) | ("start",) | ("end",), decoded in order
        speaking = False
        pending: list[np.ndarray] = []

        async def vad_events():
            nonlocal speaking, pending, ring_len
            async for ev in vad_stream:
                if ev.type == vad.VADEventType.START_OF_SPEECH and not speaking:
                    speaking = True
                    flow.model("vad", "speech started", speaking=True)
                    work.put_nowait(("start",))
                    if ring:
                        work.put_nowait(("audio", np.concatenate(ring)))
                        ring.clear()
                        ring_len = 0
                elif ev.type == vad.VADEventType.END_OF_SPEECH and speaking:
                    speaking = False
                    flow.model("vad", "speech ended", speaking=False)
                    if pending:
                        work.put_nowait(("audio", np.concatenate(pending)))
                        pending = []
                    work.put_nowait(("end",))

        async def decoder():
            seg: Segment | None = None
            rid = ""
            heard: list[np.ndarray] = []  # this segment's audio
            head_sent = False
            while True:
                item = await work.get()
                if item[0] == "start":
                    seg, rid = owner.asr.start_segment(), uuid.uuid4().hex[:12]
                    heard, head_sent = [], False
                    self._event_ch.send_nowait(stt.SpeechEvent(type=stt.SpeechEventType.START_OF_SPEECH, request_id=rid))
                elif item[0] == "audio" and seg:
                    heard.append(item[1])
                    if not head_sent and sum(len(h) for h in heard) >= HEAD:
                        head_sent = True
                        owner.on_head(np.concatenate(heard)[:HEAD])
                    if await asyncio.to_thread(seg.push, item[1]):
                        hyp = seg.hypothesis()
                        self._event_ch.send_nowait(stt.SpeechEvent(
                            type=stt.SpeechEventType.INTERIM_TRANSCRIPT, request_id=rid,
                            alternatives=[stt.SpeechData(language=hyp.language, text=hyp.text)]))
                elif item[0] == "end" and seg:
                    if heard:
                        audio = np.concatenate(heard)
                        if not head_sent:
                            owner.on_head(audio)  # shorter than 800 ms: the whole segment (SPK-02)
                        owner.on_segment(audio)
                    t_fin = time.perf_counter()
                    await asyncio.to_thread(seg.finalize)
                    hyp = seg.hypothesis()
                    # The words are shown only in Settings → Models' drill-in, in memory (the console shows them too)
                    flow.model("asr", f"{len(hyp.text.split())} words" if hyp.text else "nothing heard",
                               (time.perf_counter() - t_fin) * 1000, words=len(hyp.text.split()),
                               language=hyp.language or "", seconds=round(len(audio) / SAMPLE_RATE, 2) if heard else 0.0,
                               detail=hyp.text[:300])
                    if hyp.text:
                        if owner.on_language:
                            owner.on_language(hyp.language)
                        self._event_ch.send_nowait(stt.SpeechEvent(
                            type=stt.SpeechEventType.FINAL_TRANSCRIPT, request_id=rid,
                            alternatives=[stt.SpeechData(language=hyp.language, text=hyp.text)]))
                    self._event_ch.send_nowait(stt.SpeechEvent(type=stt.SpeechEventType.END_OF_SPEECH, request_id=rid))
                    seg = None

        tasks = [asyncio.create_task(vad_events()), asyncio.create_task(decoder())]
        try:
            async for data in self._input_ch:
                if isinstance(data, self._FlushSentinel):
                    continue  # segments end on VAD silence, not on flush
                vad_stream.push_frame(data)
                pcm = np.frombuffer(data.data, np.int16).astype(np.float32) / 32768.0
                owner.on_frame(pcm)
                if speaking:
                    pending.append(pcm)
                    if sum(len(p) for p in pending) >= MIN_PUSH:
                        work.put_nowait(("audio", np.concatenate(pending)))
                        pending = []
                else:
                    ring.append(pcm)
                    ring_len += len(pcm)
                    while ring_len > PREROLL_S * SAMPLE_RATE:
                        ring_len -= len(ring.popleft())
            vad_stream.end_input()
        finally:
            for t in tasks:
                t.cancel()
            await vad_stream.aclose()


def _to_16k_float(frame: rtc.AudioFrame) -> np.ndarray:
    if frame.sample_rate != SAMPLE_RATE:
        r = rtc.AudioResampler(frame.sample_rate, SAMPLE_RATE, num_channels=frame.num_channels)
        frame = rtc.combine_audio_frames(r.push(frame) + r.flush())
    pcm = np.frombuffer(frame.data, np.int16).astype(np.float32) / 32768.0
    if frame.num_channels > 1:
        pcm = pcm.reshape(-1, frame.num_channels).mean(axis=1)
    return pcm
