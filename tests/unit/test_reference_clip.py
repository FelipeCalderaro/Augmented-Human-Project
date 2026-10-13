import numpy as np
import soundfile as sf

from ah.speech.tts_engine import reference_clip


def test_trims_at_the_quiet_gap(tmp_path):
    sr = 16000
    t = np.arange(30 * sr) / sr
    audio = 0.3 * np.sin(2 * np.pi * 220 * t).astype(np.float32)
    audio[int(11.0 * sr):int(11.4 * sr)] = 0  # the only pause between 8 and 15 s
    src = tmp_path / "v.wav"
    sf.write(src, audio, sr)
    out = reference_clip(src)
    dur = sf.info(out).duration
    assert out.name == "v.ref.wav" and 11.0 <= dur <= 11.4
    assert reference_clip(src) == out  # reused, not rewritten


def test_short_clip_untouched(tmp_path):
    src = tmp_path / "s.wav"
    sf.write(src, np.zeros(16000 * 5, np.float32), 16000)
    assert reference_clip(src) == src
