import pytest

from ah.speech.asr import guess_language, normalize_name

ALIASES = ["air", "ayr", "aire", "eyre", "ayer", "airi", "airy", "hair", "ér"]


@pytest.mark.parametrize("text,expected", [
    ("Hi air, how are you doing today", "Hi Ayre, how are you doing today"),
    ("Air, what time is it?", "Ayre, what time is it?"),
    ("Hey eyre", "Hey Ayre"),
    ("Hair, are you there?", "Ayre, are you there?"),
    ("What do you think, air?", "What do you think, Ayre?"),
    ("Oi ér, tudo bem?", "Oi Ayre, tudo bem?"),
    ("The air is cold today.", "The air is cold today."),
    ("Open the air conditioner", "Open the air conditioner"),
    ("Ayre, you there?", "Ayre, you there?"),
    ("High air, how are you doing today", "Hi Ayre, how are you doing today"),  # heard in ah-bench loop
    ("Airi me conta uma curiosidade rápida", "Ayre me conta uma curiosidade rápida"),
    ("High prices are a problem", "High prices are a problem"),
    ("Air quality is bad today", "Air quality is bad today"),
])
def test_normalize_name(text, expected):
    assert normalize_name(text, ALIASES, "Ayre") == expected


@pytest.mark.parametrize("text,lang", [
    ("Move my dentist appointment to Friday at three thirty, please.", "en-US"),
    ("Hi Ayre, how are you doing today", "en-US"),
    ("Marque uma reunião com a Marina amanhã às dez", "pt-BR"),
    ("Conta uma curiosidade rápida sobre a chuva", "pt-BR"),
    ("Oi, tudo bem?", "pt-BR"),
])
def test_guess_language(text, lang):
    assert guess_language(text, ["en-US", "pt-BR"]) == lang


def test_other_persona_names():
    assert normalize_name("Hey mira, what time is it?", ["mira", "meera"], "Mira") == "Hey Mira, what time is it?"
    assert normalize_name("Hi air, you there?", [], "Mira") == "Hi air, you there?"  # no aliases: untouched
