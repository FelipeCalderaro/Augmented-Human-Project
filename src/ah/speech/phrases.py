"""Phrase cache (TTS-06): fixed lines ("Yes?", "Yes or no?") synthesized once in the persona's voice and kept
in data/phrase_cache/, keyed by text + voice + engine, so they play with no synthesis time."""
from __future__ import annotations

import hashlib

import numpy as np
import soundfile as sf
from livekit import rtc

from ah.config import DATA
from ah.speech.chunker import normalize

DIR = DATA / "phrase_cache"
LINES = {
    "yes?": {"en": "Yes?", "pt": "Sim?"},
    "yes_or_no": {"en": "Yes or no?", "pt": "Sim ou não?"},
    "reask": {"en": "Sorry, was that a yes or a no?", "pt": "Desculpa, foi sim ou não?"},
}


class PhraseCache:
    def __init__(self, engines):
        self.engines = engines

    def text(self, key: str, lang: str) -> str:
        return LINES[key].get(lang.split("-")[0], LINES[key]["en"])

    async def frames(self, key: str, lang: str) -> list[rtc.AudioFrame]:
        engine = self.engines.engine_for(lang, live=True)  # said in conversation, like the replies around them
        text = self.text(key, lang)
        # The persona too: keyed only by engine, every persona said "Yes?" in the first one's voice.
        voice = getattr(self.engines, "persona_id", "")
        name = hashlib.sha1(f"{text}|{voice}|{engine.name}|{engine.sample_rate}".encode()).hexdigest()[:16]
        path = DIR / f"{name}.wav"
        if path.exists():
            audio, sr = sf.read(path, dtype="float32")
        else:
            audio = np.concatenate([c async for c in engine.stream(normalize(text, lang), lang)])
            sr = engine.sample_rate
            DIR.mkdir(parents=True, exist_ok=True)
            sf.write(path, audio, sr)
        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
        step = sr // 50  # 20 ms frames (AUD-05)
        return [rtc.AudioFrame(pcm[i:i + step].tobytes(), sr, 1, len(pcm[i:i + step]))
                for i in range(0, len(pcm), step)]
