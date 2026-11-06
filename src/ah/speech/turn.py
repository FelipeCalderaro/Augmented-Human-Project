"""Smart Turn v3.2 (6.6): P(turn complete) from the audio itself (intonation, rhythm), ~8 MB ONNX on CPU.

Plugged into LiveKit as a streaming turn detector instead of the spec's hand-run manual mode: LiveKit calls
predict() at the first VAD pause and, at the end of speech, commits after `endpointing.min_delay` when
P >= threshold, else waits up to `max_delay` (= `turn.max_silence_ms`). That is the tiered endpointing of 6.6
with LiveKit's own preemptive generation kept intact (TURN-06). Input: the last 8 s of the turn at 16 kHz
as Whisper log-mel features [1, 80, 800], zero-padded at the front, as in pipecat-ai/smart-turn's inference.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
from livekit import rtc
from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions
from livekit.agents.voice.turn import TurnDetectionEvent
from loguru import logger

SR = 16000
SECONDS = 8
N_FFT, HOP, N_MELS = 400, 160, 80


def _mel_filters(sr: int = SR, n_fft: int = N_FFT, n_mels: int = N_MELS) -> np.ndarray:
    """librosa.filters.mel with the Slaney scale and norm, the bank Whisper uses."""
    f_sp, min_log_hz, logstep = 200.0 / 3, 1000.0, np.log(6.4) / 27.0
    min_log_mel = min_log_hz / f_sp

    def hz_to_mel(f):
        f = np.asarray(f, float)
        return np.where(f >= min_log_hz, min_log_mel + np.log(np.maximum(f, 1e-10) / min_log_hz) / logstep, f / f_sp)

    def mel_to_hz(m):
        m = np.asarray(m, float)
        return np.where(m >= min_log_mel, min_log_hz * np.exp(logstep * (m - min_log_mel)), f_sp * m)

    fft_f = np.linspace(0, sr / 2, 1 + n_fft // 2)
    mel_f = mel_to_hz(np.linspace(hz_to_mel(0), hz_to_mel(sr / 2), n_mels + 2))
    fdiff, ramps = np.diff(mel_f), mel_f[:, None] - fft_f[None, :]
    w = np.maximum(0, np.minimum(-ramps[:-2] / fdiff[:-1, None], ramps[2:] / fdiff[1:, None]))
    return (w * (2.0 / (mel_f[2:] - mel_f[:-2]))[:, None]).astype(np.float32)


MEL = _mel_filters()
WINDOW = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N_FFT) / N_FFT)).astype(np.float32)  # periodic Hann


def log_mel(audio: np.ndarray) -> np.ndarray:
    """Whisper's log-mel spectrogram (center=True, reflect pad, last frame dropped): [80, len/160]."""
    x = np.pad(audio.astype(np.float32), N_FFT // 2, mode="reflect")
    n = 1 + (len(x) - N_FFT) // HOP
    frames = np.lib.stride_tricks.as_strided(x, (n, N_FFT), (x.strides[0] * HOP, x.strides[0]))
    power = np.abs(np.fft.rfft(frames * WINDOW, axis=1)) ** 2
    mel = MEL @ power[:-1].T
    log = np.log10(np.maximum(mel, 1e-10))
    log = np.maximum(log, log.max() - 8.0)
    return ((log + 4.0) / 4.0).astype(np.float32)


def features(audio_16k: np.ndarray) -> np.ndarray:
    """Last 8 s, zero-padded at the front, normalized (WhisperFeatureExtractor do_normalize), [1, 80, 800]."""
    a = audio_16k[-SECONDS * SR:].astype(np.float32)
    a = np.pad(a, (SECONDS * SR - len(a), 0))
    a = (a - a.mean()) / np.sqrt(a.var() + 1e-7)
    return log_mel(a)[None, :, : SECONDS * SR // HOP]


class SmartTurnModel:
    def __init__(self, path: Path, threshold: float):
        so = ort.SessionOptions()
        so.intra_op_num_threads, so.inter_op_num_threads = 1, 1
        self.session = ort.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])
        self.threshold = threshold

    def probability(self, audio_16k: np.ndarray) -> float:
        out = self.session.run(None, {"input_features": features(audio_16k)})[0]
        p = float(np.ravel(out)[0])
        return p if 0.0 <= p <= 1.0 else float(1 / (1 + np.exp(-p)))  # the export already applies the sigmoid


class SmartTurn:
    """LiveKit `_StreamingTurnDetector`: one stream per session."""

    def __init__(self, path: Path, threshold: float, on_prediction=None):
        self.m = SmartTurnModel(path, threshold)
        self.on_prediction = on_prediction or (lambda p, ms: None)

    @property
    def model(self) -> str:
        return "smart-turn-v3.2"

    @property
    def provider(self) -> str:
        return "local"

    def stream(self, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS) -> "SmartTurnStream":
        return SmartTurnStream(self)


class SmartTurnStream:
    def __init__(self, owner: SmartTurn):
        self.owner = owner
        self.audio = np.zeros(0, np.float32)  # the current turn, 16 kHz, at most 8 s
        self._resampler: rtc.AudioResampler | None = None
        self._rate = 0
        self._fut: asyncio.Future | None = None

    model = property(lambda self: self.owner.model)
    provider = property(lambda self: self.owner.provider)
    is_fallback = property(lambda self: False)
    prediction_timeout = property(lambda self: 0.5)

    async def unlikely_threshold(self, language) -> float:
        return self.owner.m.threshold

    async def backchannel_threshold(self, language) -> float | None:
        return None

    async def supports_language(self, language) -> bool:
        return True  # it reads audio, not words: 23 languages, Portuguese and English included

    def push_audio(self, frame: rtc.AudioFrame) -> None:
        if frame.sample_rate != SR:
            if self._rate != frame.sample_rate:
                self._resampler, self._rate = rtc.AudioResampler(frame.sample_rate, SR, num_channels=1), frame.sample_rate
            frames = self._resampler.push(frame)
        else:
            frames = [frame]
        for f in frames:
            pcm = np.frombuffer(f.data, np.int16).astype(np.float32) / 32768.0
            if f.num_channels > 1:
                pcm = pcm.reshape(-1, f.num_channels).mean(axis=1)
            self.audio = np.concatenate([self.audio, pcm])[-SECONDS * SR:]

    def predict(self) -> asyncio.Future:
        loop = asyncio.get_running_loop()
        audio = self.audio.copy()

        async def run():
            t0 = time.perf_counter()
            p = await asyncio.to_thread(self.owner.m.probability, audio)
            ms = (time.perf_counter() - t0) * 1000
            self.owner.on_prediction(p, ms)  # TURN-05: the tuning log
            from ah import flow
            th = self.owner.m.threshold
            flow.model("turn", f"{'your turn is done' if p >= th else 'still talking'} (bar {th:.2f})", ms, p=p, threshold=th,
                       seconds=round(len(audio) / SR, 2))
            return TurnDetectionEvent(type="eot_prediction", end_of_turn_probability=p,
                                      last_speaking_time=time.time(), inference_duration=ms / 1000)

        self._fut = loop.create_task(run())
        return self._fut

    def cancel_inference(self, *, timed_out: bool = False) -> None:
        if self._fut and not self._fut.done():
            self._fut.cancel()
        if timed_out:
            logger.warning("Smart Turn timed out")

    def flush(self, reason: str | None = None) -> None:
        self.audio = np.zeros(0, np.float32)  # a new turn starts

    def end_input(self) -> None:
        pass

    async def aclose(self) -> None:
        self.cancel_inference()
