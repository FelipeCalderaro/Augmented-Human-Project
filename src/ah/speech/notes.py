"""Voice notes for the messaging channels (Telegram, Discord): audio in -> transcript with the shared ASR engine
(ASR-07), reply text -> Ogg Opus in the persona's voice with the shared TTS engines (TTS-03)."""
from __future__ import annotations

import asyncio
import io
import math
import re

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from ah.speech.chunker import ClauseChunker, normalize

MARKDOWN = re.compile(r"[*_`#>~|]|\[\[[a-z]+\]\]?")


def to_16k(audio: np.ndarray, sr: int) -> np.ndarray:
    """Any rate, mono or (frames, channels) -> 16 kHz mono float32 for the ASR."""
    x = np.asarray(audio, np.float32)
    if x.ndim == 2:
        x = x.mean(axis=1)
    g = math.gcd(16000, sr)
    return resample_poly(x, 16000 // g, sr // g).astype(np.float32)


def language(core, text: str) -> str:
    """Voice notes speak the output language only (general.reply_language)."""
    return core.cfg.general.reply_language


def decode(data: bytes) -> tuple[np.ndarray, int]:
    """Any audio, or the sound of any video: libsndfile (Ogg/Opus, WAV, FLAC, MP3), else PyAV (M4A/AAC, MP4, video
    notes...; installed with livekit-agents)."""
    try:
        return sf.read(io.BytesIO(data), dtype="float32")
    except Exception:
        import av

        to16k = av.AudioResampler(format="flt", layout="mono", rate=16000)  # any sample format, channels, rate
        with av.open(io.BytesIO(data)) as box:
            chunks = [r.to_ndarray().reshape(-1) for f in box.decode(box.streams.audio[0]) for r in to16k.resample(f)]
        chunks += [r.to_ndarray().reshape(-1) for r in to16k.resample(None)]  # flush
        return np.concatenate(chunks).astype(np.float32), 16000


async def transcribe(core, data: bytes) -> str:
    """A voice note, an audio file or a video's sound, in any language."""
    if not core.voice:
        return "(couldn't listen to it: voice is off in ah-core)"
    try:
        audio, sr = await asyncio.to_thread(decode, data)
    except Exception:
        return "(an audio file in a format I can't read)"
    pcm = to_16k(audio, sr)
    if not pcm.size:
        return "(nothing audible)"
    hyp = await asyncio.to_thread(core.voice.asr.transcribe, pcm, True)  # a voice note can be in any language
    return hyp.text or "(nothing audible)"


async def synthesize(core, text: str, wav: bool = False) -> io.BytesIO:
    """The text spoken in the active persona's voice, as Ogg Opus (voice notes) or WAV (Settings → Speak)."""
    lang = language(core, text)
    engine = core.voice.engines.engine_for(lang)
    chunker = ClauseChunker.sentences()
    audio = []
    for sentence in [*chunker.push(MARKDOWN.sub("", text)), *chunker.flush()]:
        audio += [c async for c in engine.stream(normalize(sentence, lang), lang)]
    buf = io.BytesIO()
    sf.write(buf, np.concatenate(audio) if audio else np.zeros(480, np.float32), engine.sample_rate,
             **({"format": "WAV", "subtype": "PCM_16"} if wav else {"format": "OGG", "subtype": "OPUS"}))
    buf.seek(0)
    return buf
