"""Speech helpers that run without models: speaker verdict bands, Smart Turn features, resampling, phrases."""
import numpy as np

from ah.speech import notes, phrases, speaker, turn


def check(score: float, enrolled=True) -> speaker.SpeakerCheck:
    s = object.__new__(speaker.SpeakerCheck)  # no ONNX session: the score is stubbed
    s.threshold, s.centroid = 0.62, (np.ones(3) if enrolled else None)
    s.score = lambda audio: score
    return s


def test_speaker_verdict_bands():
    one_s = np.zeros(16000, np.float32)
    assert check(0.70).verdict(one_s)[0] == "owner"
    assert check(0.62).verdict(one_s)[0] == "owner"  # at the threshold
    assert check(0.50).verdict(one_s)[0] == "uncertain"  # inside the margin: re-checked on the whole segment
    assert check(0.30).verdict(one_s)[0] == "other"
    assert check(0.99).verdict(one_s[:2000])[0] == "uncertain"  # under 0.25 s: too short to judge
    assert check(0.99, enrolled=False).verdict(one_s) == ("uncertain", 0.0)


def test_fbank_shape():
    f = speaker.fbank(np.random.default_rng(0).standard_normal(16000).astype(np.float32) * 0.1)
    assert f.ndim == 2 and f.shape[1] == 80 and 95 <= f.shape[0] <= 100 and np.isfinite(f).all()


def test_smart_turn_features():
    rng = np.random.default_rng(1)
    short = turn.features(rng.standard_normal(16000).astype(np.float32))
    long = turn.features(rng.standard_normal(16000 * 12).astype(np.float32))
    assert short.shape == long.shape == (1, 80, 800) and short.dtype == np.float32
    assert np.isfinite(short).all() and np.isfinite(long).all()
    assert float(short[0, :, :600].std(axis=1).max()) < 1e-3  # 7 s of front padding: flat over time
    assert float(short[0, :, 700:].std(axis=1).mean()) > 0.01  # the real second isn't


def test_to_16k():
    t = np.arange(48000) / 48000
    stereo = np.stack([np.sin(2 * np.pi * 440 * t)] * 2, axis=1)
    out = notes.to_16k(stereo, 48000)
    assert out.dtype == np.float32 and out.ndim == 1 and len(out) == 16000
    assert 0.6 < np.abs(out).max() < 1.1  # amplitude kept


def test_phrase_text_falls_back_to_english():
    pc = phrases.PhraseCache(None)
    assert pc.text("yes?", "pt-BR") == "Sim?" and pc.text("yes?", "de-DE") == "Yes?"
