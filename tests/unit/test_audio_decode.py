"""Telegram audio: whatever the phone sends is heard. M4A/AAC (not readable by libsndfile) goes through PyAV."""
import io

import av
import numpy as np

from ah.speech.notes import decode


def _m4a(seconds=1.0, sr=44100) -> bytes:
    buf = io.BytesIO()
    with av.open(buf, "w", format="mp4") as box:
        s = box.add_stream("aac", rate=sr, layout="stereo")
        t = np.arange(int(sr * seconds)) / sr
        tone = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        frame = av.AudioFrame.from_ndarray(np.stack([tone, tone]), format="fltp", layout="stereo")
        frame.sample_rate = sr
        for p in s.encode(frame):
            box.mux(p)
        for p in s.encode(None):
            box.mux(p)
    return buf.getvalue()


def test_m4a_is_decoded_to_16k_mono():
    audio, sr = decode(_m4a())
    assert sr == 16000 and audio.ndim == 1 and audio.dtype == np.float32
    assert 0.8 * 16000 < len(audio) < 1.3 * 16000  # about a second
    assert 0.1 < np.abs(audio).max() <= 1.0  # the tone, at its level
