"""Speaker check (6.4): is this the owner? WeSpeaker ResNet34-LM (ONNX, CPU) embeddings of Kaldi fbank features,
cosine similarity against an enrolled centroid in data/voiceprint.npz (SPK-01).

Verdicts (SPK-04): owner | other | uncertain, from the first 800 ms of a speech segment, re-checked on the whole
segment when uncertain (SPK-02). Addressing decides what "uncertain" means (SPK-05). Without an enrollment
every verdict is "uncertain", and addressing then treats speech the way it did before the check existed.
"""
from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
import onnxruntime as ort

from ah.config import DATA

SR = 16000
VOICEPRINT = DATA / "voiceprint.npz"
OTHER_MARGIN = 0.25  # below threshold - margin is "other"; between that and the threshold is "uncertain"
# Measured: an enrolled voice scored 0.49 on 0.8 s and 0.67 on a whole 1.5 s command; other voices ~0.0-0.1,
# a similar-sounding one 0.57. Short commands land low, so "uncertain" is wide and gets a whole-segment re-check.


def _kaldi_mel_banks(n_mels: int = 80, n_fft: int = 512, low: float = 20.0, high: float = SR / 2) -> np.ndarray:
    """Kaldi's triangular mel banks (mel = 1127 ln(1 + f/700)) over the first n_fft/2 FFT bins."""
    mel = lambda f: 1127.0 * np.log(1.0 + np.asarray(f) / 700.0)
    edges = np.linspace(mel(low), mel(high), n_mels + 2)
    bins = mel(np.arange(n_fft // 2) * SR / n_fft)
    left, center, right = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    up, down = (bins - left) / (center - left), (right - bins) / (right - center)
    return np.maximum(0, np.minimum(up, down)).astype(np.float32)


BANKS = _kaldi_mel_banks()
HAMMING = (0.54 - 0.46 * np.cos(2 * np.pi * np.arange(400) / 399)).astype(np.float32)


def fbank(audio_16k: np.ndarray) -> np.ndarray:
    """torchaudio.compliance.kaldi.fbank as WeSpeaker calls it (int16 scale, 25/10 ms, hamming, preemphasis
    0.97, DC removal, snip edges, 80 bins), then per-utterance mean normalization (CMN). [T, 80]"""
    x = audio_16k.astype(np.float32) * 32768.0
    n = 1 + (len(x) - 400) // 160
    if n < 1:
        return np.zeros((0, 80), np.float32)
    frames = np.lib.stride_tricks.as_strided(x, (n, 400), (x.strides[0] * 160, x.strides[0])).copy()
    frames -= frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1].copy()
    frames[:, 0] -= 0.97 * frames[:, 0]
    power = np.abs(np.fft.rfft(frames * HAMMING, n=512, axis=1)) ** 2
    feats = np.log(np.maximum(power[:, :256] @ BANKS.T, np.finfo(np.float32).eps))
    return (feats - feats.mean(axis=0)).astype(np.float32)


class SpeakerCheck:
    def __init__(self, model: Path, threshold: float):
        so = ort.SessionOptions()
        so.intra_op_num_threads, so.inter_op_num_threads = 1, 1
        self.session = ort.InferenceSession(str(model), so, providers=["CPUExecutionProvider"])
        self.threshold = threshold
        self.lock = threading.Lock()
        self.centroid = self._load()

    def _load(self) -> np.ndarray | None:
        if VOICEPRINT.exists():
            return np.load(VOICEPRINT)["centroid"]
        return None

    @property
    def enrolled(self) -> bool:
        return self.centroid is not None

    def embed(self, audio_16k: np.ndarray) -> np.ndarray:
        feats = fbank(audio_16k)
        with self.lock:
            e = self.session.run(None, {"feats": feats[None]})[0][0]
        return e / (np.linalg.norm(e) + 1e-9)

    def score(self, audio_16k: np.ndarray) -> float:
        return float(self.embed(audio_16k) @ self.centroid) if self.enrolled else 0.0

    def verdict(self, audio_16k: np.ndarray) -> tuple[str, float]:
        if not self.enrolled or len(audio_16k) < SR // 4:
            return "uncertain", 0.0
        s = self.score(audio_16k)
        v = "owner" if s >= self.threshold else "other" if s < self.threshold - OTHER_MARGIN else "uncertain"
        from ah import flow
        flow.model("speaker", v, score=s, threshold=self.threshold, other_below=self.threshold - OTHER_MARGIN)
        return v, s

    def enroll(self, clips: list[np.ndarray]) -> dict:
        """SPK-01: mean embedding of the phrases and their spread, saved to data/voiceprint.npz."""
        embs = np.stack([self.embed(c) for c in clips if len(c) >= SR // 2])
        centroid = embs.mean(axis=0)
        centroid /= np.linalg.norm(centroid)
        sims = embs @ centroid
        VOICEPRINT.parent.mkdir(parents=True, exist_ok=True)
        np.savez(VOICEPRINT, centroid=centroid, spread=sims)
        self.centroid = centroid
        return {"phrases": len(embs), "min_similarity": round(float(sims.min()), 3),
                "mean_similarity": round(float(sims.mean()), 3)}
