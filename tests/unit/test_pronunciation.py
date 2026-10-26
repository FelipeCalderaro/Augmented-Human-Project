"""ElevenLabs-style ideas: a pronunciation dictionary (whole words, any case, before numbers become words, persona
over shared) and turn eagerness presets."""
from ah.config import Config
from ah.speech.chunker import normalize, set_pronunciations


def test_pronunciations_whole_words_before_numbers():
    try:
        set_pronunciations({"C.C.": "See See", "BT-7274": "B T seventy-two seventy-four", "BT": "Bee Tee"})
        assert normalize("Hi C.C., this is BT-7274.") == "Hi See See, this is B T seventy-two seventy-four."
        assert normalize("bt is here, not abtx") == "Bee Tee is here, not abtx"  # any case; whole words only
    finally:
        set_pronunciations({})
    assert normalize("BT-7274") == "BT-seven thousand, two hundred and seventy-four"  # cleared: as before


def test_eagerness_presets():
    t = Config().turn
    assert t.timing() == (t.tier2_threshold, t.max_silence_ms)  # normal: the configured values
    t.eagerness = "eager"
    assert t.timing() == (0.35, 800)
    t.eagerness = "patient"
    assert t.timing() == (0.65, 2000)
