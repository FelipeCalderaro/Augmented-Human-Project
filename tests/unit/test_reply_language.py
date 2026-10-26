"""Every output is in general.reply_language: a voice never speaks another language, whatever was said or
written (an English text sent to the Portuguese voice came out garbled)."""
import types

from ah.config import Config
from ah.voice.session import VoiceSession


def lang_for(text: str, spoken: str) -> str:
    cfg = Config()
    cfg.general.language = spoken
    return VoiceSession.reply_lang(types.SimpleNamespace(cfg=cfg), text)


def test_output_is_always_the_reply_language():
    assert lang_for("A capital da França é Paris, e é linda.", "pt-BR") == "en-US"
    assert lang_for("The capital of France is Paris.", "auto") == "en-US"
