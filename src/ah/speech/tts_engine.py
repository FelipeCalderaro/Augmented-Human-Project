"""TTS engines behind one interface (6.12): Kokoro (ONNX, CPU), Pocket TTS (PyTorch CPU), CosyVoice (GPU sidecar).

Framework-free: the LiveKit PersonaTTS plugin and offline synthesis (Telegram, phrase cache) both use this.
Every engine streams float32 mono chunks at `engine.sample_rate`; closing the async iterator cancels
synthesis (STR-04).
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import numpy as np
from loguru import logger

from ah.config import ROOT, Config
from ah.persona import Persona

_END = object()


def _lang(lang: str) -> str:
    return lang.split("-")[0].lower()


async def _iterate_in_thread(
    make_iter: Callable[[], Iterator],
    stop: threading.Event,
    lock: threading.Lock,
) -> AsyncIterator:
    """Runs a blocking generator in a thread and yields its items as they arrive.
    `lock` serializes engines that are not thread-safe: a cancelled run's thread exits before the next starts.
    """
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()

    def run():
        with lock:
            try:
                for item in make_iter():
                    if stop.is_set():
                        break
                    loop.call_soon_threadsafe(q.put_nowait, item)
            except BaseException as e:  # surfaced to the consumer
                loop.call_soon_threadsafe(q.put_nowait, e)
            finally:
                loop.call_soon_threadsafe(q.put_nowait, _END)

    threading.Thread(target=run, daemon=True, name="tts").start()
    try:
        while (item := await q.get()) is not _END:
            if isinstance(item, BaseException):
                raise item
            yield item
    finally:
        stop.set()


class TTSEngine:
    name = ""
    sample_rate = 24000
    languages: set[str] = set()  # ISO 639-1 prefixes

    def supports(self, lang: str) -> bool:
        return _lang(lang) in self.languages

    def stream(self, text: str, lang: str) -> AsyncIterator[np.ndarray]:
        raise NotImplementedError

    def set_persona(self, persona: Persona) -> None:
        """Speak in this persona's voice from now on."""

    def close(self) -> None:
        pass


class KokoroEngine(TTSEngine):
    """Stock voices only, no cloning. Always-available fallback (TTS-13)."""

    name = "kokoro"
    FILES = {
        "kokoro-v1.0.onnx": "kokoro_model_url",
        "voices-v1.0.bin": "kokoro_voices_url",
    }
    LANG_CODES = {
        "en": "en-us",
        "pt": "pt-br",
        "es": "es",
        "fr": "fr-fr",
        "it": "it",
        "ja": "ja",
        "zh": "cmn",
        "hi": "hi",
    }

    def __init__(self, cfg: Config, persona: Persona):
        import onnxruntime as ort
        from kokoro_onnx import Kokoro

        d = cfg.models_root / "tts" / "kokoro"
        for fname, key in self.FILES.items():
            if not (d / fname).exists():
                _download(_pinned(key), d / fname)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = cfg.tts.threads
        opts.inter_op_num_threads = 1  # 5.1: without this ORT adds a pool sized to every core
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        session = ort.InferenceSession(
            str(d / "kokoro-v1.0.onnx"), opts, providers=["CPUExecutionProvider"]
        )
        self.kokoro = Kokoro.from_session(session, str(d / "voices-v1.0.bin"))
        self.sample_rate = 24000
        self.lock = threading.Lock()
        self.set_persona(persona)

    def set_persona(self, persona: Persona) -> None:
        self.voices = {_lang(k): v for k, v in persona.kokoro_voices.items()}
        self.languages = set(self.voices) & set(self.LANG_CODES)
        self.voice_status = {lang: f"{v} (stock)" for lang, v in self.voices.items()}

    async def stream(self, text: str, lang: str) -> AsyncIterator[np.ndarray]:
        lang = _lang(lang)
        # One pass per chunk: the chunker already keeps chunks short (6.10).
        make = lambda: iter(
            [
                self.kokoro.create(
                    text, voice=self.voices[lang], lang=self.LANG_CODES[lang]
                )[0]
            ]
        )
        async for audio in _iterate_in_thread(make, threading.Event(), self.lock):
            yield audio.astype(np.float32)


class PocketEngine(TTSEngine):
    """Kyutai Pocket TTS: zero-shot cloning from models/voices/<voice>.wav; one model per language (TTS-03)."""

    name = "pocket"
    LANG_MODELS = {
        "en": "english",
        "pt": "portuguese",
        "fr": "french",
        "de": "german",
        "it": "italian",
        "es": "spanish",
        "nl": "dutch",
    }

    def __init__(self, cfg: Config, persona: Persona):
        import torch
        from pocket_tts import TTSModel

        # Pocket generates and decodes on two threads at once, each with a full torch pool: at 2 torch threads
        # it used 4 cores for the same speed and first audio as 1 thread at under 2 (measured 2026-10-08).
        # So the 2-core TTS budget (5.1) is split between the two workers.
        torch.set_num_threads(max(1, cfg.tts.threads // 2))
        try:
            torch.set_num_interop_threads(1)  # 5.1; can only be set before torch's first parallel work
        except RuntimeError:
            pass
        self.voices_dir = cfg.models_root / "voices"
        self.models, self.states, self.locks, self.voice_status = {}, {}, {}, {}
        for lang in {_lang(l) for l in cfg.general.languages} & set(self.LANG_MODELS):
            model = TTSModel.load_model(language=self.LANG_MODELS[lang])
            self.models[lang] = model
            self.locks[lang] = threading.Lock()
            self.sample_rate = model.sample_rate
        self.languages = set(self.models)
        self.set_persona(persona)

    def set_persona(self, persona: Persona) -> None:
        """Hot switch to the persona's voice (blocking: a first clone takes a few seconds per language)."""
        for lang, model in self.models.items():
            state = self._voice_state(model, persona, lang)
            with self.locks[lang]:  # never swap mid-utterance
                self.states[lang] = state

    def _voice_state(self, model, persona: Persona, lang: str):
        from pocket_tts import export_model_state

        stock = persona.pocket_stock_voice or "alba"
        if not persona.voice:
            self.voice_status[lang] = f"{stock} (stock)"
            return model.get_state_for_audio_prompt(stock)
        exported = self.voices_dir / f"{persona.voice}.pocket-{self.LANG_MODELS[lang]}.safetensors"
        wav = self.voices_dir / f"{persona.voice}.wav"
        if exported.exists() and (not wav.exists() or exported.stat().st_mtime >= wav.stat().st_mtime):
            # An exported state loads without the gated cloning weights: only the export needs them.
            self.voice_status[lang] = f"{persona.voice} (cloned)"
            return model.get_state_for_audio_prompt(str(exported))
        if wav.exists() and model.has_voice_cloning:
            # TTS-02: export once, then the runtime only reads the .safetensors. A ~10 s prompt: the first 30 s of
            # a long clip made Portuguese run past its end without stopping, and a long prompt slows every reply.
            state = model.get_state_for_audio_prompt(str(reference_clip(wav)), truncate=True)
            export_model_state(state, str(exported))
            self.voice_status[lang] = f"{persona.voice} (cloned)"
            return state
        if wav.exists():
            logger.warning(
                "Pocket TTS can't clone {}: its voice-cloning weights are gated. Accept the terms at "
                "https://huggingface.co/kyutai/pocket-tts and run `uv run hf auth login`, then restart. "
                "Using stock voice '{}' meanwhile (see Docs/deploy/model-access.md).", wav.name, stock)
            self.voice_status[lang] = f"{stock} (stock: Hugging Face login needed to clone)"
        else:
            logger.warning("no voice clip {}; using Pocket TTS stock voice '{}'", wav, stock)
            self.voice_status[lang] = f"{stock} (stock: no {wav.name})"
        return model.get_state_for_audio_prompt(stock)

    async def stream(self, text: str, lang: str) -> AsyncIterator[np.ndarray]:
        lang = _lang(lang)
        stop = threading.Event()
        make = lambda: self.models[lang].generate_audio_stream(
            self.states[lang], text, stop=stop
        )
        async for chunk in _iterate_in_thread(make, stop, self.locks[lang]):
            yield chunk.numpy().astype(np.float32, copy=False)


class CosyVoiceEngine(TTSEngine):
    """Fun-CosyVoice3 on the GPU through the sidecar (cosyvoice_server.py). Desk profile only: it needs VRAM.
    No Portuguese: pt-BR replies go to the fallback engine."""

    name = "cosyvoice"

    def __init__(self, cfg: Config, persona: Persona, startup_timeout_s: float = 600):
        self.cfg = cfg
        self.url = cfg.tts.cosyvoice_url.rstrip("/")
        self.proc = None
        self.voice = persona.voice
        try:
            health = self._health()
            logger.warning("CosyVoice sidecar already running; its voice is whatever it was started with")
        except OSError:
            self.proc = self._spawn(cfg, persona)
            health = self._wait_healthy(startup_timeout_s)
        self.sample_rate = health["sample_rate"]
        self.languages = set(health["languages"])
        self.voice_status = {lang: f"{persona.voice} (cloned)" for lang in self.languages}

    def set_persona(self, persona: Persona) -> None:
        """The prompt voice is baked into the sidecar at start, so a new voice restarts it (tens of seconds)."""
        if persona.voice == self.voice or not self.proc:
            return
        self.close()
        self.proc.wait(10)
        self.proc, self.voice = self._spawn(self.cfg, persona), persona.voice
        self._wait_healthy(600)
        self.voice_status = {lang: f"{persona.voice} (cloned)" for lang in self.languages}

    def _health(self) -> dict:
        with urllib.request.urlopen(self.url + "/health", timeout=2) as r:
            return json.loads(r.read())

    def _spawn(self, cfg: Config, persona: Persona) -> subprocess.Popen:
        py = ROOT / "runtime" / "cosyvoice" / ".venv" / "Scripts" / "python.exe"
        if not py.exists():
            raise RuntimeError(
                "CosyVoice sidecar not installed: run deploy\\setup-cosyvoice.ps1"
            )
        if not persona.voice:
            raise RuntimeError(f"CosyVoice only clones, and persona {persona.name!r} has no voice clip")
        voices = cfg.models_root / "voices"
        wav, txt = voices / f"{persona.voice}.wav", voices / f"{persona.voice}.txt"
        if not wav.exists():
            raise RuntimeError(f"CosyVoice needs a reference clip: {wav}")
        if not txt.exists():  # a transcript must match the clip, so only an untranscribed clip is trimmed
            wav = reference_clip(wav)
        cmd = [
            str(py),
            str(Path(__file__).with_name("cosyvoice_server.py")),
            "--model-dir",
            str(cfg.models_root / cfg.tts.cosyvoice_model),
            "--prompt-wav",
            str(wav),
            "--port",
            self.url.rsplit(":", 1)[1],
            "--fp16",
            "--threads",
            str(cfg.tts.threads),
        ]
        if txt.exists():
            cmd += ["--prompt-text", str(txt)]
        log = Path(os.path.expandvars(cfg.general.data_dir)) / "logs" / "cosyvoice.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        logger.info("starting CosyVoice sidecar, log {}", log)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        with open(log, "ab") as f:
            return subprocess.Popen(
                cmd, creationflags=flags, stdout=f, stderr=subprocess.STDOUT
            )

    def _wait_healthy(self, timeout_s: float) -> dict:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"CosyVoice sidecar exited with code {self.proc.returncode}"
                )
            try:
                return self._health()
            except OSError:
                time.sleep(0.5)
        self.close()
        raise TimeoutError("CosyVoice sidecar did not become healthy")

    async def stream(self, text: str, lang: str) -> AsyncIterator[np.ndarray]:
        import aiohttp

        rest = b""
        # Loopback, no compression, no proxies. A fresh connection per chunk costs < 1 ms on loopback
        # and closing it is how a cancel reaches the sidecar.
        async with (
            aiohttp.ClientSession(auto_decompress=False, trust_env=False) as session,
            session.post(
                self.url + "/tts",
                json={"text": text, "lang": lang},
                headers={"Accept-Encoding": "identity"},
            ) as resp,
        ):
            resp.raise_for_status()
            try:
                async for data in resp.content.iter_any():
                    data, rest = rest + data, b""
                    if len(data) % 2:
                        data, rest = data[:-1], data[-1:]
                    if data:
                        yield np.frombuffer(data, "<i2").astype(np.float32) / 32768.0
            finally:
                resp.close()  # an unfinished read closes the socket, which cancels synthesis server-side

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


ENGINES: dict[str, type[TTSEngine]] = {
    "kokoro": KokoroEngine,
    "pocket": PocketEngine,
    "cosyvoice": CosyVoiceEngine,
}


class TTS:
    """Picks the configured engine per reply language, falling back when it can't (TTS-04, TTS-13)."""

    def __init__(self, cfg: Config, persona: Persona):
        self.engines: dict[str, TTSEngine] = {}
        for name in dict.fromkeys([cfg.tts.engine, cfg.tts.fallback_engine]):
            try:
                self.engines[name] = ENGINES[name](cfg, persona)
            except Exception:
                if name == cfg.tts.fallback_engine:
                    raise
                logger.exception(
                    "TTS engine '{}' failed to load; using '{}'",
                    name,
                    cfg.tts.fallback_engine,
                )
        self.primary, self.fallback = cfg.tts.engine, cfg.tts.fallback_engine

    def engine_for(self, lang: str) -> TTSEngine:
        engine = self.engines.get(self.primary)
        if engine and engine.supports(lang):
            return engine
        return self.engines[self.fallback]

    def describe(self) -> dict[str, str]:
        """Which engine and voice actually speak each language: shown in Settings so a stock voice is visible."""
        out = {}
        for lang in ("en", "pt"):
            e = self.engine_for(lang)
            out[lang] = f"{e.name}: {getattr(e, 'voice_status', {}).get(lang, 'stock')}"
        return out

    def set_persona(self, persona: Persona) -> None:
        """Every engine switches to the persona's voice. Blocking; call it from a thread. An engine that can't
        take the new voice (CosyVoice with no clip) is dropped, so the fallback speaks instead (TTS-13)."""
        for name, engine in list(self.engines.items()):
            try:
                engine.set_persona(persona)
            except Exception:
                if name == self.fallback:
                    raise
                logger.exception("TTS engine '{}' can't use {}'s voice; using '{}'", name, persona.name, self.fallback)
                engine.close()
                del self.engines[name]

    def close(self) -> None:
        for e in self.engines.values():
            e.close()


def reference_clip(wav: Path, max_s: float = 15.0, min_s: float = 8.0) -> Path:
    """A cloning prompt no longer than `max_s`: long prompts make every CosyVoice request slower and add
    nothing past ~15 s. Cuts at the quietest 50 ms between `min_s` and `max_s`, so no word is clipped.
    Writes `<name>.ref.wav` next to the source once and reuses it until the source changes."""
    import soundfile as sf

    out = wav.with_suffix(".ref.wav")
    if out.exists() and out.stat().st_mtime >= wav.stat().st_mtime:
        return out
    audio, sr = sf.read(str(wav), dtype="float32", always_2d=True)
    audio = audio.mean(axis=1)
    if len(audio) <= max_s * sr:
        return wav
    win = int(0.05 * sr)
    lo, hi = int(min_s * sr), int(max_s * sr) - win
    energy = np.convolve(audio[lo:hi + win] ** 2, np.ones(win), "valid")
    cut = lo + int(np.argmin(energy)) + win // 2
    sf.write(str(out), audio[:cut], sr)
    logger.info("reference clip {} trimmed to {:.1f} s -> {}", wav.name, cut / sr, out.name)
    return out


def _pinned(key: str) -> str:
    import tomllib

    return tomllib.loads((ROOT / "deploy" / "versions.toml").read_text("utf-8"))[key]


def _download(url: str, dest: Path) -> None:
    # ponytail: no checksum; the model manager's verified downloader (MM-02) replaces this in Phase 3.
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    logger.info("downloading {} -> {}", url, dest)
    urllib.request.urlretrieve(url, part)
    part.replace(dest)
