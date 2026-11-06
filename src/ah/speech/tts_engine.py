"""TTS engines behind one interface (6.12): Kokoro (ONNX, CPU), Pocket TTS (PyTorch CPU), CosyVoice (GPU sidecar).

Framework-free: the LiveKit PersonaTTS plugin and offline synthesis (Telegram, phrase cache) both use this.
Every engine streams float32 mono chunks at `engine.sample_rate`; closing the async iterator cancels
synthesis (STR-04).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import numpy as np
from loguru import logger

from ah import config
from ah.config import ROOT, Config
from ah.persona import Persona
from ah.speech.chunker import set_pronunciations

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
    slow_start = False  # True: a GPU engine (loads in the background, can't stay on during a heavy game)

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
        # Only the output language's model: voices never speak another language (general.reply_language), and
        # each extra language model costs RAM and a cloning pass.
        for lang in {_lang(cfg.general.reply_language)} & set(self.LANG_MODELS):
            model = TTSModel.load_model(language=self.LANG_MODELS[lang])
            self.models[lang] = model
            self.locks[lang] = threading.Lock()
            self.sample_rate = model.sample_rate
        self.languages = set(self.models)
        self.set_persona(persona)

    def set_persona(self, persona: Persona) -> None:
        """Hot switch to the persona's voice (blocking: a first clone takes a few seconds per language).
        Pocket copies the delivery of the clip it clones, not just the timbre, so optional emotion clips
        models/voices/<voice>.<emotion>.wav (sukuna.serious.wav, cc.amused.wav…) are cloned too and picked by the
        reply's [[emotion]] tag: emotion control at Pocket's speed, the states being ready before she speaks."""
        for lang, model in self.models.items():
            states = {"neutral": self._voice_state(model, persona, lang)}
            for emotion, wav in emotion_clips(self.voices_dir, persona.voice):
                if state := self._cloned(model, wav, lang):
                    states[emotion] = state
            with self.locks[lang]:  # never swap mid-utterance
                self.states[lang] = states

    def _cloned(self, model, wav: Path, lang: str):
        """The clip's voice state: the exported one if it's current, else cloned and exported (gated weights)."""
        from pocket_tts import export_model_state

        exported = wav.with_name(f"{wav.stem}.pocket-{self.LANG_MODELS[lang]}.safetensors")
        if exported.exists() and (not wav.exists() or exported.stat().st_mtime >= wav.stat().st_mtime):
            # An exported state loads without the gated cloning weights: only the export needs them.
            return model.get_state_for_audio_prompt(str(exported))
        if wav.exists() and model.has_voice_cloning:
            # TTS-02: export once, then the runtime only reads the .safetensors. A ~10 s prompt: the first 30 s of
            # a long clip made Portuguese run past its end without stopping, and a long prompt slows every reply.
            state = model.get_state_for_audio_prompt(str(reference_clip(wav)), truncate=True)
            export_model_state(state, str(exported))
            return state
        return None

    def _voice_state(self, model, persona: Persona, lang: str):
        stock = persona.pocket_stock_voice or "alba"
        if not persona.voice:
            self.voice_status[lang] = f"{stock} (stock)"
            return model.get_state_for_audio_prompt(stock)
        wav = self.voices_dir / f"{persona.voice}.wav"
        if state := self._cloned(model, wav, lang):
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
        states = self.states[lang]
        state = states.get(_current["emotion"], states["neutral"])
        make = lambda: self.models[lang].generate_audio_stream(state, text, stop=stop)
        async for chunk in _iterate_in_thread(make, stop, self.locks[lang]):
            yield chunk.numpy().astype(np.float32, copy=False)


class CosyVoiceEngine(TTSEngine):
    """Fun-CosyVoice3 on the GPU through the sidecar (cosyvoice_server.py). Desk profile only: it needs VRAM.
    No Portuguese: pt-BR replies go to the fallback engine."""

    name = "cosyvoice"
    slow_start = True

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
                raise RuntimeError(f"{self.name} sidecar exited with code {self.proc.returncode} "
                                   f"(logs\\{self.name}.log)")
            try:
                return self._health()
            except OSError:
                time.sleep(0.5)
        self.close()
        raise TimeoutError(f"{self.name} sidecar did not become healthy")

    def _body(self, text: str, lang: str) -> dict:
        return {"text": text, "lang": lang}

    async def stream(self, text: str, lang: str) -> AsyncIterator[np.ndarray]:
        import aiohttp

        rest = b""
        # Loopback, no compression, no proxies. A fresh connection per chunk costs < 1 ms on loopback
        # and closing it is how a cancel reaches the sidecar.
        async with (
            aiohttp.ClientSession(auto_decompress=False, trust_env=False) as session,
            session.post(
                self.url + "/tts",
                json=self._body(text, lang),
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


# The persona's manner of speech for engines with emotion control (IndexTTS-2): the [[emotion]] tag the model
# writes at the start of a reply, as IndexTTS-2's [happy, angry, sad, afraid, disgusted, melancholic, surprised,
# calm], blended over the persona's own baseline (persona.voice_style).
EMOTION_DIMS = ["happy", "angry", "sad", "afraid", "disgusted", "melancholic", "surprised", "calm"]
TAG_EMOTIONS = {
    "neutral": {}, "warm": {"happy": 0.3, "calm": 0.5}, "happy": {"happy": 0.75}, "amused": {"happy": 0.55, "surprised": 0.2},
    "curious": {"surprised": 0.35, "happy": 0.15}, "concerned": {"afraid": 0.3, "sad": 0.25},
    "serious": {"calm": 0.6, "angry": 0.1}, "sad": {"sad": 0.6, "melancholic": 0.3},
}
_current = {"emotion": "neutral"}  # ponytail: one voice speaks at a time; per-request emotion if that changes


def emotion_clips(voices_dir: Path, voice: str) -> list[tuple[str, Path]]:
    """<voice>.<emotion>.wav clips for the known [[emotion]] tags (Pocket's per-emotion reference clips)."""
    if not voice:
        return []
    return [(e, p) for e in TAG_EMOTIONS if e != "neutral" and (p := voices_dir / f"{voice}.{e}.wav").exists()]


def set_emotion(name: str) -> None:
    """The reply's [[emotion]] tag (bridge_llm, Discord): the next sentences are spoken with it."""
    _current["emotion"] = name if name in TAG_EMOTIONS else "neutral"


def emotion_payload(style: dict[str, float], emotion: str, weight: float = 0.6) -> dict | None:
    """Persona baseline blended with the reply's emotion; `intensity` (0..1) becomes IndexTTS-2's alpha."""
    base = {k: float(style.get(k, 0)) for k in EMOTION_DIMS}
    tag = TAG_EMOTIONS.get(emotion, {})
    vec = [min(1.0, base[k] * (1 - weight) + tag.get(k, 0) * weight) if tag else base[k] for k in EMOTION_DIMS]
    if not any(vec):
        return None
    return {"vector": [round(v, 3) for v in vec], "alpha": float(style.get("intensity", 0.7))}


class SidecarEngine(CosyVoiceEngine):
    """Chatterbox Turbo, IndexTTS-2 or Qwen3-TTS 1.7B through tts_sidecar.py in runtime\\<name>
    (deploy\\setup-tts.ps1). Clones the persona's clip; the voice is set at start, so a persona switch restarts
    the sidecar (seconds to a minute). IndexTTS-2 also gets the persona's manner of speech per sentence."""

    slow_start = True
    port, model_dir, needs_transcript = 0, "", False

    def __init__(self, cfg: Config, persona: Persona, startup_timeout_s: float = 900):
        self.cfg, self.voice, self.proc = cfg, persona.voice, None
        self.url = f"http://127.0.0.1:{self.port}"
        self.style = dict(persona.voice_style)
        try:
            health = self._health()
            logger.warning("{} sidecar already running; its voice is whatever it was started with", self.name)
        except OSError:
            self.proc = self._spawn(cfg, persona)
            health = self._wait_healthy(startup_timeout_s)
        self.sample_rate = health["sample_rate"]
        self.languages = set(health["languages"])
        self.has_emotion = bool(health.get("emotion"))
        self.voice_status = {lang: f"{persona.voice} (cloned)" for lang in self.languages}

    def set_persona(self, persona: Persona) -> None:
        self.style = dict(persona.voice_style)
        super().set_persona(persona)  # restarts with the new clip

    def _spawn(self, cfg: Config, persona: Persona) -> subprocess.Popen:
        home = ROOT / "runtime" / self.name
        py = home / ".venv" / "Scripts" / "python.exe"
        if not py.exists():
            raise RuntimeError(f"{self.name} not installed: run deploy\\setup-tts.ps1 -Engine {self.name}")
        if not persona.voice:
            raise RuntimeError(f"{self.name} clones, and persona {persona.name!r} has no voice clip")
        wav = cfg.models_root / "voices" / f"{persona.voice}.wav"
        if not wav.exists():
            raise RuntimeError(f"{self.name} needs a reference clip: {wav}")
        wav = reference_clip(wav)
        cmd = [str(py), str(Path(__file__).with_name("tts_sidecar.py")), "--backend", self.name,
               "--prompt-wav", str(wav), "--port", str(self.port), "--repo", str(home)]
        if self.model_dir:
            cmd += ["--model-dir", str(cfg.models_root / self.model_dir)]
        if self.needs_transcript:
            txt = cfg.models_root / "voices" / f"{persona.voice}.txt"
            if not txt.exists():
                txt.write_text(_transcribe(cfg, wav), "utf-8")
            cmd += ["--prompt-text", str(txt)]
        log = Path(os.path.expandvars(cfg.general.data_dir)) / "logs" / f"{self.name}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        logger.info("starting {} sidecar, log {}", self.name, log)
        with open(log, "ab") as f:
            return subprocess.Popen(cmd, cwd=home, stdout=f, stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)

    def _body(self, text: str, lang: str) -> dict:
        body = {"text": text, "lang": lang}
        if self.has_emotion and (e := emotion_payload(self.style, _current["emotion"])):
            body["emotion"] = e
        return body


class ChatterboxEngine(SidecarEngine):
    name, port = "chatterbox", 8771


class IndexTTS2Engine(SidecarEngine):
    name, port, model_dir = "indextts2", 8772, "tts/IndexTTS-2"


class Qwen3Engine(SidecarEngine):
    # Not 8773: that's Google sign-in's fixed redirect (calendar.REDIRECT_PORT), which failed while Qwen3 ran.
    name, port, model_dir, needs_transcript = "qwen3", 8778, "tts/Qwen3-TTS-12Hz-1.7B-Base", True


class MingEngine(SidecarEngine):
    """Ming-3.0-tts 0.5B: streams within a sentence (first audio after a couple of patches). No Portuguese.
    The voice comes from the clip's speaker embedding alone, without the clip as an acoustic prompt: that needs an
    exact transcript, and with Lucy's (a montage, transcribed by ASR) 8 of 10 short lines came out as hum or
    silence, against 3 of 10 from the embedding (2026-10-25)."""
    name, port, model_dir = "ming", 8777, "tts/Ming-3.0-tts-0.5b"


class FishSpeechEngine(TTSEngine):
    """Fish Speech (fishaudio/fish-speech) through its own API server, run as a GPU sidecar from
    runtime\\fish-speech (deploy\\setup-fishspeech.ps1). Clones the persona's clip: the clip and its transcript are
    registered once as a saved voice, then each reply streams 16-bit PCM inside a WAV stream."""

    name = "fishspeech"
    languages = {"en", "pt"}
    slow_start = True  # TTS loads it in the background

    def __init__(self, cfg: Config, persona: Persona, startup_timeout_s: float = 600):
        self.cfg = cfg
        self.url = cfg.tts.fishspeech_url.rstrip("/")
        self.sample_rate = cfg.tts.fishspeech_sample_rate
        self.proc = None
        try:
            self._get("/v1/health")
        except OSError:
            self.proc = self._spawn(cfg)
            self._wait_healthy(startup_timeout_s)
        self.set_persona(persona)

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(self.url + path, timeout=2) as r:
            return json.loads(r.read() or b"{}")

    def _spawn(self, cfg: Config) -> subprocess.Popen:
        home = ROOT / "runtime" / "fish-speech"
        py = home / ".venv" / "Scripts" / "python.exe"
        if not py.exists():
            raise RuntimeError("Fish Speech not installed: run deploy\\setup-fishspeech.ps1")
        model = cfg.models_root / cfg.tts.fishspeech_model
        if not (model / "codec.pth").exists():
            raise RuntimeError(f"Fish Speech weights missing in {model} (deploy\\setup-fishspeech.ps1 downloads them)")
        log = self.log = Path(os.path.expandvars(cfg.general.data_dir)) / "logs" / "fishspeech.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        self.log_from = log.stat().st_size if log.exists() else 0
        logger.info("starting Fish Speech sidecar ({}), log {}", model.name, log)
        cmd = [str(py), "tools/api_server.py", "--listen", "127.0.0.1:" + self.url.rsplit(":", 1)[1],
               "--llama-checkpoint-path", str(model), "--decoder-checkpoint-path", str(model / "codec.pth"),
               "--decoder-config-name", "modded_dac_vq"] + (["--compile"] if cfg.tts.fishspeech_compile else [])
        # torch 2.8 on Windows: inductor's static launcher packs pointers into a 32-bit C long (OverflowError).
        env = {**os.environ, "TORCHINDUCTOR_USE_STATIC_CUDA_LAUNCHER": "0"}
        with open(log, "ab") as f:
            return subprocess.Popen(cmd, cwd=home, env=env, stdout=f, stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)

    def _wait_healthy(self, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"Fish Speech sidecar exited with code {self.proc.returncode} (logs\\fishspeech.log)")
            try:
                self._get("/v1/health")
                return
            except OSError:
                time.sleep(1)
            # Its model loads in a worker thread: when that dies the process lives on and never answers.
            with open(self.log, "rb") as f:
                f.seek(self.log_from)
                if b"Exception in thread" in f.read():
                    self.close()
                    raise RuntimeError("Fish Speech failed to load its model; see logs\\fishspeech.log")
        self.close()
        raise TimeoutError("Fish Speech sidecar did not become healthy")

    def set_persona(self, persona: Persona) -> None:
        """Saves the persona's clip as a voice on the server (id = the clip name). Fish clones only with the
        clip's transcript: models\\voices\\<voice>.txt, written by the speech recognizer the first time."""
        if not persona.voice:
            raise RuntimeError(f"Fish Speech clones, and persona {persona.name!r} has no voice clip")
        voices = self.cfg.models_root / "voices"
        wav = reference_clip(voices / f"{persona.voice}.wav")
        txt = voices / f"{persona.voice}.txt"
        if not txt.exists():
            txt.write_text(_transcribe(self.cfg, wav), "utf-8")
            logger.info("Fish Speech: transcribed {} for cloning -> {}", wav.name, txt.name)
        self.voice = persona.voice
        text = txt.read_text("utf-8").strip()
        try:
            _post_form(self.url + "/v1/references/add", {"id": persona.voice, "text": text}, ("audio", wav))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            # v1.5 servers have no add endpoint: they read references\<id>\<clip>.wav + .lab from their folder.
            ref = ROOT / "runtime" / "fish-speech" / "references" / persona.voice
            ref.mkdir(parents=True, exist_ok=True)
            shutil.copy(wav, ref / f"{persona.voice}.wav")
            (ref / f"{persona.voice}.lab").write_text(text, "utf-8")
        self.voice_status = {lang: f"{persona.voice} (cloned)" for lang in self.languages}

    async def stream(self, text: str, lang: str) -> AsyncIterator[np.ndarray]:
        import aiohttp

        body = {"text": text, "reference_id": self.voice, "format": "wav", "streaming": True,
                "normalize": True, "use_memory_cache": "on"}
        async with (
            aiohttp.ClientSession(auto_decompress=False, trust_env=False) as session,
            session.post(self.url + "/v1/tts", json=body, headers={"Accept-Encoding": "identity"}) as resp,
        ):
            resp.raise_for_status()
            try:
                async for chunk in pcm_chunks(resp.content.iter_any()):
                    yield chunk
            finally:
                resp.close()  # an unfinished read closes the socket: the server stops generating

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


class OpenRouterVoiceEngine(TTSEngine):
    """Fish Audio S2.1 Pro (or another speech model) through OpenRouter's /v1/audio/speech, cloning the persona's
    clip zero-shot: the clip and its transcript ride along with every request (input_references), so nothing is
    stored there. No GPU and no install; the whole sentence comes back at once (no streaming), so it suits voice
    notes and Settings → Speak (tts.engine) rather than live talk. OPENROUTER_API_KEY in .env.

    Privacy: each sentence spoken and the persona's voice clip go to OpenRouter and Fish Audio. The free variant's
    terms are Fish Audio's non-commercial licence."""

    name = "openrouter"
    sample_rate = 44100  # Fish's codec; anything else is resampled to it
    languages = {"en", "pt", "es", "fr", "de", "it", "ja", "ko", "zh", "ru", "ar", "nl", "pl"}

    def __init__(self, cfg: Config, persona: Persona):
        self.cfg = cfg
        self.key = config.secret("OPENROUTER_API_KEY")
        if not self.key:
            raise RuntimeError("OpenRouter voice: add OPENROUTER_API_KEY in Settings → Models → OpenRouter")
        self.set_persona(persona)

    def set_persona(self, persona: Persona) -> None:
        import base64

        if not persona.voice:
            raise RuntimeError(f"the OpenRouter voice clones, and persona {persona.name!r} has no voice clip")
        voices = self.cfg.models_root / "voices"
        wav = reference_clip(voices / f"{persona.voice}.wav")
        txt = voices / f"{persona.voice}.txt"
        if not txt.exists():  # Fish clones only with the clip's transcript (shared with the local Fish engine)
            txt.write_text(_transcribe(self.cfg, wav), "utf-8")
        self.refs = [{"type": "input_audio", "input_audio": {"data": "data:audio/wav;base64," + base64.b64encode(wav.read_bytes()).decode()}},
                     {"type": "text", "text": txt.read_text("utf-8").strip()}]
        self.voice_status = {lang: f"{persona.voice} (cloned, OpenRouter)" for lang in self.languages}

    async def stream(self, text: str, lang: str) -> AsyncIterator[np.ndarray]:
        import io

        import aiohttp
        import soundfile as sf

        model = self.cfg.tts.openrouter_voice_model
        body = {"model": model, "input": text, "response_format": "mp3", "input_references": self.refs}
        t0 = time.perf_counter()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s, s.post(
                self.cfg.llm.openrouter_url.rstrip("/") + "/v1/audio/speech", json=body,
                headers={"Authorization": f"Bearer {self.key}", "X-Title": "Augmented Human"}) as r:
            if r.status != 200:
                raise RuntimeError(f"OpenRouter voice {r.status}: {(await r.text())[:200]}")
            mp3 = await r.read()
        audio, sr = sf.read(io.BytesIO(mp3), dtype="float32", always_2d=True)
        audio = audio.mean(axis=1)
        if sr != self.sample_rate:  # ponytail: linear resampling; fine for speech, a polyphase filter if it hisses
            audio = np.interp(np.linspace(0, len(audio), int(len(audio) * self.sample_rate / sr), endpoint=False),
                              np.arange(len(audio)), audio).astype(np.float32)
        # The budget: priced per UTF-8 byte of text. ponytail: the paid S2.1 Pro rate ($15/M bytes) for any paid
        # speech model; GET /v1/generation by X-Generation-Id gives the exact charge if other models get used.
        from ah.agent.core import _log
        _log({"kind": "call", "source": "tts", "backend": "openrouter", "model": model, "output_tokens": 0,
              "ms": round((time.perf_counter() - t0) * 1000),
              "cost_usd": 0.0 if model.endswith(":free") else len(text.encode()) * 15e-6})
        yield audio


async def pcm_chunks(parts: AsyncIterator[bytes], header: int = 44) -> AsyncIterator[np.ndarray]:
    """A streamed WAV (one 44-byte header, then 16-bit PCM) as float32 chunks; a byte split across network reads
    is carried over to the next one."""
    rest, skip = b"", header
    async for data in parts:
        data, rest = rest + data, b""
        if skip:
            cut = min(skip, len(data))
            data, skip = data[cut:], skip - cut
        if len(data) % 2:
            data, rest = data[:-1], data[-1:]
        if data:
            yield np.frombuffer(data, "<i2").astype(np.float32) / 32768.0


def _post_form(url: str, fields: dict[str, str], file: tuple[str, Path]) -> None:
    """multipart/form-data with one WAV file, by hand: urllib has no helper and it's called once per voice."""
    import uuid

    b = uuid.uuid4().hex
    parts = [f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items()]
    name, path = file
    parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{name}"; filename="{path.name}"\r\n'
                 f"Content-Type: audio/wav\r\n\r\n".encode() + path.read_bytes() + b"\r\n")
    req = urllib.request.Request(url, data=b"".join(parts) + f"--{b}--\r\n".encode(), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    try:
        urllib.request.urlopen(req, timeout=60).close()
    except urllib.error.HTTPError as e:
        if e.code != 409:  # already saved under this id: keep it
            raise


def _transcribe(cfg: Config, wav: Path) -> str:
    import soundfile as sf

    from ah.speech.asr import NemotronASR
    from ah.speech.notes import to_16k

    audio, sr = sf.read(str(wav), dtype="float32", always_2d=True)
    return NemotronASR(cfg).transcribe(to_16k(audio, sr)).text.strip() or "Hello."


ENGINES: dict[str, type[TTSEngine]] = {
    "kokoro": KokoroEngine,
    "pocket": PocketEngine,
    "cosyvoice": CosyVoiceEngine,
    "fishspeech": FishSpeechEngine,
    "openrouter": OpenRouterVoiceEngine,
    "chatterbox": ChatterboxEngine,
    "indextts2": IndexTTS2Engine,
    "qwen3": Qwen3Engine,
    "ming": MingEngine,
}


SIDECAR_SCRIPTS = ("tts_sidecar.py", "cosyvoice_server.py", "tools/api_server.py", "s2s_sidecar.py")


def free_sidecars(keep: set[str]) -> None:
    """GPU voice sidecars of engines not in use, left behind by a restart of ah-core alone (the tray's Restart)
    or an engine change: each holds gigabytes of VRAM. Only our own sidecar scripts are stopped, by port."""
    import psutil

    ports = {"cosyvoice": 8767, "fishspeech": 8769, "s2s": 8775,
             **{e.name: e.port for e in (ChatterboxEngine, IndexTTS2Engine, Qwen3Engine, MingEngine)}}
    stale = {p for name, p in ports.items() if name not in keep}
    try:
        conns = psutil.net_connections("tcp")
    except psutil.Error as e:
        logger.debug("free_sidecars: {}", e)
        return
    for c in conns:
        if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port in stale and c.pid:
            try:
                p = psutil.Process(c.pid)
                if any(s in " ".join(p.cmdline()).replace("\\", "/") for s in SIDECAR_SCRIPTS):
                    logger.info("TTS: stopping the unused voice sidecar on port {} (pid {})", c.laddr.port, c.pid)
                    p.terminate()
            except psutil.Error:
                pass


class TTS:
    """Picks the configured engine per reply language, falling back when it can't (TTS-04, TTS-13).
    Live conversation uses `tts.live_engine`; voice notes and Settings → Speak use `tts.engine`."""

    def cpu_live(self) -> bool:
        """The live voice runs on the CPU (Pocket, Kokoro): fine to keep during a heavy game."""
        # Pocket had no slow_start and the old default (True) called it a GPU voice: every game unload muted the
        # desk and cut off its own "unloaded" line (2026-10-30).
        e = ENGINES.get(self.live)
        return bool(e) and not e.slow_start

    def __init__(self, cfg: Config, persona: Persona):
        self.engines: dict[str, TTSEngine] = {}
        self.primary, self.fallback = cfg.tts.engine, cfg.tts.fallback_engine
        self.live = cfg.tts.live_engine or self.primary
        gpu = lambda n: getattr(ENGINES[n], "slow_start", False)
        if gpu(self.live) and gpu(self.primary) and self.live != self.primary:
            # Two GPU voices next to the LLM spill the 24 GB card into system RAM: every reply crawls.
            logger.warning("TTS: {} and {} are both GPU engines; only {} is loaded", self.primary, self.live, self.live)
            self.primary = self.live
        # A GPU main engine that isn't the live one only voices notes and Settings → Speak: it loads on first use
        # and is freed after tts.idle_unload_min. Fish kept 10 GB of RAM (4.5 GB resident) loaded for a voice
        # note a day (2026-10-25).
        self.on_demand = (self.primary if gpu(self.primary) and self.primary != self.live
                          and cfg.tts.idle_unload_min else "")
        # ...and its sidecar left running by the previous ah-core is stopped too: it starts again when needed.
        free_sidecars({self.primary, self.live, self.fallback, "s2s" if cfg.s2s.enabled else ""} - {self.on_demand})
        self.cfg, self.persona_id = cfg, persona.id
        set_pronunciations({**cfg.tts.pronunciations, **persona.pronunciations})
        self.levels: dict[tuple[str, str], float] = {}  # (engine, persona) -> running speech loudness
        self.persona = persona
        self.used: dict[str, float] = {}
        self._loading: set[str] = set()

        def load(name: str) -> None:
            try:
                self.engines[name] = ENGINES[name](cfg, self.persona)
                self.used[name] = time.monotonic()
                logger.info("TTS engine '{}' ready", name)
            except Exception:
                if name == cfg.tts.fallback_engine:
                    raise
                logger.exception("TTS engine '{}' failed to load; using '{}'", name, cfg.tts.fallback_engine)
            finally:
                self._loading.discard(name)

        self._load = load
        if self.on_demand:
            threading.Thread(target=self._unload_idle, daemon=True, name="tts-idle").start()
        for name in dict.fromkeys([self.live, self.primary, self.fallback]):
            if name == self.on_demand:
                continue  # on first use (engine_for)
            if gpu(name) and name != self.fallback:
                # A GPU sidecar can take minutes (Fish compiles); the fallback speaks until it's up.
                # ponytail: it starts with the persona of startup; a switch during those minutes keeps that voice
                # until the next switch.
                threading.Thread(target=load, args=(name,), daemon=True, name=f"tts-{name}").start()
            else:
                load(name)

    def engine_for(self, lang: str, live: bool = False, use: bool = True) -> TTSEngine:
        """`live`: a conversation is waiting on the first audio (desk voice, Discord calls). `use=False`: only
        looking (Settings), which neither loads nor keeps an on-demand engine."""
        name = self.live if live else self.primary
        engine = self.engines.get(name)
        if use and name == self.on_demand:
            self.used[name] = time.monotonic()
            if engine is None and name not in self._loading:
                self._loading.add(name)  # this one speaks with the live voice while it loads
                threading.Thread(target=self._load, args=(name,), daemon=True, name=f"tts-{name}").start()
        engine = engine or (self.engines.get(self.live) if not live else None)
        if not (engine and engine.supports(lang)):
            engine = self.engines[self.fallback]
        return _Leveled(engine, self)  # every caller (desk, Discord, voice notes, phrases) gets the same audio path

    def _unload_idle(self) -> None:
        while True:
            time.sleep(60)
            self.unload_if_idle()

    def unload_if_idle(self, now: float | None = None) -> bool:
        name, idle_s = self.on_demand, self.cfg.tts.idle_unload_min * 60
        if name in self.engines and (now or time.monotonic()) - self.used.get(name, 0) > idle_s:
            logger.info("TTS engine '{}' idle for {} min: unloaded", name, self.cfg.tts.idle_unload_min)
            self.engines.pop(name).close()
            return True
        return False

    def describe(self) -> dict[str, str]:
        """Which engine and voice actually speak each language: shown in Settings so a stock voice is visible."""
        out = {}
        for lang in ("en", "pt"):
            for live in (True, False):
                e = self.engine_for(lang, live, use=False)
                out[f"{lang} live" if live else lang] = f"{e.name}: {getattr(e, 'voice_status', {}).get(lang, 'stock')}"
        return out

    def set_persona(self, persona: Persona) -> None:
        """Every engine switches to the persona's voice. Blocking; call it from a thread. An engine that can't
        take the new voice (CosyVoice with no clip) is dropped, so the fallback speaks instead (TTS-13)."""
        self.persona_id, self.persona = persona.id, persona
        set_pronunciations({**self.cfg.tts.pronunciations, **persona.pronunciations})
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


class _Leveled:
    """An engine whose audio is evened out and, if asked, saved. Cloned voices come out as loud as their clip
    was recorded (Lucy's quiet, others fine): a running loudness per engine and persona sets a gain toward
    tts.target_level (RMS), between 0.25x and 8x, and a limiter keeps peaks under 0.98. Everything else is the
    engine's own (name, sample_rate, voice_status...)."""

    def __init__(self, engine: TTSEngine, tts: TTS):
        self._e, self._t = engine, tts

    def __getattr__(self, name):
        return getattr(self._e, name)

    async def stream(self, text: str, lang: str) -> AsyncIterator[np.ndarray]:
        if not text.strip():  # a chunk that was only a tag or whitespace: Pocket raised "Text prompt cannot be empty"
            return
        cfg, key = self._t.cfg.tts, (self._e.name, self._t.persona_id)
        kept = []
        async for chunk in self._e.stream(text, lang):
            chunk = np.asarray(chunk, dtype=np.float32)
            if cfg.normalize and chunk.size:
                rms = float(np.sqrt(np.mean(chunk ** 2)))
                if rms > 0.003:  # speech, not a pause
                    prev = self._t.levels.get(key)
                    self._t.levels[key] = rms if prev is None else 0.85 * prev + 0.15 * rms
                level = self._t.levels.get(key)
                if level:
                    chunk = chunk * float(np.clip(cfg.target_level / level, 0.25, 8.0))
                    peak = float(np.max(np.abs(chunk)))
                    if peak > 0.98:
                        chunk = chunk * (0.98 / peak)
            if cfg.save_audio:
                kept.append(chunk)
            yield chunk
        if cfg.save_audio and kept:
            _save(self._t.cfg, self._t.persona_id, self._e.name, text, np.concatenate(kept), self._e.sample_rate)


def _save(cfg: Config, persona_id: str, engine: str, text: str, audio: np.ndarray, rate: int) -> None:
    """tts.save_audio: every sentence she says as a WAV, its text beside it, in <data_dir>\\tts\\<date>."""
    import soundfile as sf

    d = Path(os.path.expandvars(cfg.general.data_dir)) / "tts" / time.strftime("%Y-%m-%d")
    d.mkdir(parents=True, exist_ok=True)
    stem = d / f"{time.strftime('%H%M%S')}-{int(time.time() * 1000) % 1000:03d}-{persona_id}-{engine}"
    try:
        sf.write(str(stem.with_suffix(".wav")), audio, rate)
        stem.with_suffix(".txt").write_text(text, "utf-8")
    except OSError as e:
        logger.warning("couldn't save TTS audio: {}", e)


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
