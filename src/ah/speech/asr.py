"""Streaming ASR engine (6.6, ASR-01).

NVIDIA Nemotron 3.5 ASR Streaming 0.6B, INT4 ONNX, CPU inference
through onnxruntime-genai's StreamingProcessor.

Shared by:
- LiveKit streaming STT
- Discord utterance transcription
- Offline transcription

Audio contract:
- Input: mono float32 PCM at the model's configured sample rate (normally 16 kHz).
- Streaming input is buffered to the model's configured chunk_samples.
- The final partial chunk is processed before StreamingProcessor.flush().
- Each Segment owns its processor, generator, tokenizer stream and audio buffer.

Language behavior:
- Automatic language detection is enabled by default for every segment.
- ASR language detection is independent of the assistant's response language.
- Explicit per-segment language hints are only used when a fixed ASR language
  has deliberately been configured.
- Transcript-language estimation is used only as a fallback for response
  language selection; it does not configure the ASR model.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ah.config import Config

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000

# Language-ID prompts for the Nemotron multilingual model.
# These IDs must match the prompt dictionary of the loaded checkpoint.
LANG_IDS = {
    "auto": 101,
    "en-US": 0,
    "en-GB": 1,
    "es-ES": 2,
    "es-US": 3,
    "fr-FR": 8,
    "de-DE": 9,
    "it-IT": 10,
    "ko-KR": 15,
    "pt-BR": 12,
    "pt-PT": 13,
}


@dataclass
class Hypothesis:
    text: str
    language: str
    confidence: float = 1.0


class NemotronASR:
    """One loaded model shared by independent transcription segments."""

    def __init__(self, cfg: Config):
        import onnxruntime_genai as og

        self.og = og

        path = Path(cfg.models_root) / cfg.asr.model_dir
        config_path = path / "genai_config.json"

        if not config_path.is_file():
            raise FileNotFoundError(f"Nemotron configuration not found: {config_path}")

        with config_path.open("r", encoding="utf-8") as f:
            model_config = json.load(f)

        model_section = model_config.get("model", {})
        self.sample_rate = int(model_section.get("sample_rate", SAMPLE_RATE))
        self.chunk_samples = int(model_section.get("chunk_samples", 0))

        if self.sample_rate != SAMPLE_RATE:
            raise ValueError(
                f"This ASR pipeline expects {SAMPLE_RATE} Hz audio, "
                f"but the model specifies {self.sample_rate} Hz."
            )

        if self.chunk_samples <= 0:
            raise ValueError(f"Invalid or missing model.chunk_samples in {config_path}")

        # Keep the configured CPU thread limits.
        # This configuration does not enable NVIDIA GPU inference.
        ocfg = og.Config(str(path))
        session_options = {
            "session_options": {
                "intra_op_num_threads": cfg.asr.threads,
                "inter_op_num_threads": 1,
            }
        }

        ocfg.overlay(
            json.dumps(
                {
                    "model": {
                        "encoder": session_options,
                        "decoder": session_options,
                        "joiner": session_options,
                    }
                }
            )
        )

        self.ocfg = ocfg
        self.model = og.Model(ocfg)
        self.tokenizer = og.Tokenizer(self.model)

        self.languages = list(cfg.general.languages)

        # Always use automatic ASR language detection by default.
        # Do not inherit cfg.general.language, because it may be the
        # assistant's preferred response language rather than the speaker's.
        self.fixed: str | None = None
        self.lang_id = LANG_IDS["auto"]

        # Active persona name and common ASR mishearings.
        self.name = ""
        self.aliases: list[str] = []

        # Protect shared model inference across concurrent segments.
        self.lock = threading.Lock()

        logger.info(
            "Nemotron ASR ready: sample_rate=%d chunk_samples=%d "
            "chunk_duration=%.3fs threads=%d language=auto model_path=%s",
            self.sample_rate,
            self.chunk_samples,
            self.chunk_samples / self.sample_rate,
            cfg.asr.threads,
            path,
        )

        self._log_model_metadata(model_config, path)

    @staticmethod
    def _log_model_metadata(model_config: dict, path: Path) -> None:
        """Log useful model metadata without assuming a particular config schema."""
        model_section = model_config.get("model", {})
        metadata = model_config.get("model", {}).get("type")

        logger.info(
            "Nemotron model metadata: path=%s model_type=%s",
            path,
            metadata if metadata is not None else "unspecified",
        )

        # A directory name alone cannot establish multilingual capability.
        # Check the checkpoint's documentation/configuration if Portuguese
        # recognition continues to fail.

    def unload(self) -> None:
        """Frees the model's memory (game unload mode); the next segment loads it again."""
        with self.lock:
            self.model = self.tokenizer = None
        import gc

        gc.collect()

    def ensure(self) -> None:
        if self.model is None:
            with self.lock:
                if self.model is None:
                    self.model = self.og.Model(self.ocfg)
                    self.tokenizer = self.og.Tokenizer(self.model)
                    logger.info("Nemotron ASR reloaded")

    def set_language(self, language: str) -> None:
        """Set a fixed recognition language, or 'auto' for automatic selection."""
        language = (language or "auto").strip()

        if language.lower() == "auto":
            self.fixed = None
            self.lang_id = LANG_IDS["auto"]
            logger.info("ASR language detection set to automatic")
            return

        if language not in LANG_IDS or language == "auto":
            logger.warning(
                "Unsupported ASR language %r; falling back to automatic detection",
                language,
            )
            self.fixed = None
            self.lang_id = LANG_IDS["auto"]
            return

        self.fixed = language
        self.lang_id = LANG_IDS[language]

        logger.info("ASR language fixed to %s", language)

    def set_names(self, name: str, aliases: list[str]) -> None:
        """Configure the active persona and common misrecognitions of its name."""
        self.name = name
        self.aliases = aliases

    def start_segment(self, lang_hint: str | None = None) -> Segment:
        """Create an independent segment.

        Automatic detection is the default. A language hint is only applied
        when a fixed language has deliberately been configured.
        """
        if self.fixed is None:
            lang_id = LANG_IDS["auto"]
        else:
            lang_id = self.lang_id

        return Segment(self, lang_id)

    def transcribe(self, pcm: np.ndarray, auto: bool = False) -> Hypothesis:
        """Transcribe a complete mono float32 waveform at 16 kHz. auto: detect the language for this utterance
        whatever the desk's setting (Discord: friends speak anything; fixed English returned nothing for about a
        third of Portuguese clips)."""
        audio = np.asarray(pcm, dtype=np.float32).reshape(-1)

        if audio.size == 0:
            return Hypothesis(
                text="",
                language=self.fixed or guess_language("", self.languages),
            )

        if not np.isfinite(audio).all():
            raise ValueError("ASR input contains NaN or infinite samples")

        segment = Segment(self, LANG_IDS["auto"]) if auto else self.start_segment()
        segment.push(audio)
        segment.finalize()

        return segment.hypothesis()


_LANG_TAG = re.compile(r"<([a-z]{2,3}-[A-Z]{2})>")


class Segment:
    """An independent streaming utterance with chunk-aligned audio buffering."""

    def __init__(self, asr: NemotronASR, lang_id: int):
        self.asr = asr
        asr.ensure()  # unloaded while a heavy game ran
        og = asr.og

        self.proc = og.StreamingProcessor(asr.model)
        self.proc.set_option("use_vad", "false")

        self.gen = og.Generator(
            asr.model,
            og.GeneratorParams(asr.model),
        )
        self.gen.set_runtime_option("lang_id", str(lang_id))

        self.stream = asr.tokenizer.create_stream()

        self.text = ""
        self._pending = np.empty(0, dtype=np.float32)
        self._finalized = False

    def push(self, pcm: np.ndarray) -> str:
        """Append audio and process each complete model-sized chunk.

        Returns newly decoded text. A partial chunk is buffered until more
        audio arrives or finalize() is called.
        """
        if self._finalized:
            raise RuntimeError("Cannot push audio after segment finalization")

        audio = np.asarray(pcm, dtype=np.float32).reshape(-1)

        if audio.size == 0:
            return ""

        if not np.isfinite(audio).all():
            raise ValueError("ASR input contains NaN or infinite samples")

        if self._pending.size:
            audio = np.concatenate((self._pending, audio))

        chunk_size = self.asr.chunk_samples
        complete_samples = (len(audio) // chunk_size) * chunk_size

        if complete_samples == 0:
            self._pending = audio
            return ""

        ready = audio[:complete_samples]
        self._pending = audio[complete_samples:].copy()

        parts: list[str] = []

        with self.asr.lock:
            for start in range(0, len(ready), chunk_size):
                chunk = ready[start : start + chunk_size]
                inputs = self.proc.process(chunk)

                if inputs is not None:
                    parts.append(self._decode(inputs))

        return "".join(parts)

    def finalize(self) -> str:
        """Process any remaining audio, flush right context and finish decoding."""
        if self._finalized:
            return ""

        parts: list[str] = []

        with self.asr.lock:
            # Process the final partial chunk before flushing.
            if self._pending.size:
                inputs = self.proc.process(self._pending)
                self._pending = np.empty(0, dtype=np.float32)

                if inputs is not None:
                    parts.append(self._decode(inputs))

            inputs = self.proc.flush()

            if inputs is not None:
                parts.append(self._decode(inputs))

            self._finalized = True

        return "".join(parts)

    def _decode(self, inputs) -> str:
        """Feed processor outputs to the RNNT generator and decode available tokens."""
        if inputs is None:
            return ""

        self.gen.set_inputs(inputs)
        out: list[str] = []

        while not self.gen.is_done():
            self.gen.generate_next_token()
            tokens = self.gen.get_next_tokens()

            if len(tokens):
                token_text = self.stream.decode(tokens[0])
                if token_text:
                    out.append(token_text)

        decoded = "".join(out)
        self.text += decoded
        return decoded

    def hypothesis(self) -> Hypothesis:
        """Return the complete transcript with persona-name normalization."""
        # Nemotron sometimes emits its language-ID token inside the text ("... didn't you? <en-US> Come on").
        # It isn't speech: drop it from the transcript, and use it as the language when it names one we speak.
        tags = _LANG_TAG.findall(self.text)
        text = normalize_name(
            " ".join(_LANG_TAG.sub(" ", self.text).split()),
            self.asr.aliases,
            self.asr.name,
        )

        # Otherwise a heuristic estimates the language for downstream response voice selection.
        language = self.asr.fixed or (tags[-1] if tags and tags[-1] in self.asr.languages else guess_language(
            text,
            self.asr.languages,
        ))

        return Hypothesis(text=text, language=language)


# ---------------------------------------------------------------------------
# Persona-name normalization
# ---------------------------------------------------------------------------

_GREETING = r"(?:hey|hi|high|hello|ok|okay|ei|oi|olá|ola|e aí)"


def normalize_name(text: str, aliases: list[str], name: str) -> str:
    """Normalize likely persona-name mishearings in vocative position.

    Supports:
    - A name at the beginning of an utterance.
    - A greeting followed by the name.
    - A name at the end of an utterance.

    Does not replace aliases in the middle of ordinary sentences.
    """
    if not text or not name or not aliases:
        return text

    normalized_aliases = sorted(
        {alias.lower() for alias in aliases if alias.strip()},
        key=len,
        reverse=True,
    )

    if not normalized_aliases:
        return text

    alias_pattern = "|".join(re.escape(alias) for alias in normalized_aliases)

    start_pattern = re.compile(
        rf"^((?:{_GREETING})[\s,]+)?"
        rf"({alias_pattern})\b"
        rf"(?=\s*[,.!?]|\s*$|\s+"
        rf"(?:me|you|can|could|what|how|tell|conta|fala|diz|faz|"
        rf"marca|você|qual|como)\b)",
        re.IGNORECASE,
    )

    end_pattern = re.compile(
        rf"([,\s])({alias_pattern})(\s*[.!?]*)$",
        re.IGNORECASE,
    )

    def replace_start(match: re.Match) -> str:
        greeting = match.group(1) or ""
        matched_greeting = greeting.strip().lower()

        if matched_greeting.startswith("high"):
            greeting = re.sub(
                r"high",
                "Hi",
                greeting,
                count=1,
                flags=re.IGNORECASE,
            )

        return f"{greeting}{name}"

    text = start_pattern.sub(replace_start, text, count=1)

    if not re.search(
        rf"\b{re.escape(name)}\b",
        text,
        flags=re.IGNORECASE,
    ):
        text = end_pattern.sub(
            lambda match: f"{match.group(1)}{name}{match.group(3)}",
            text,
            count=1,
        )

    return text


# ---------------------------------------------------------------------------
# Transcript-language heuristic for response voice selection
# ---------------------------------------------------------------------------

_PT = re.compile(
    r"[ãõçáéíóúâêô]"
    r"|\b(?:"
    r"você|voce|não|nao|que|uma|um|com|para|pra|eu|me|meu|minha|"
    r"está|esta|isso|isto|muito|obrigad[oa]|tudo|bem|sim|olá|ola|"
    r"oi|ei|qual|como|quando|onde|amanhã|marca|conta|fala|diz|faz"
    r")\b",
    re.IGNORECASE,
)

_EN = re.compile(
    r"\b(?:"
    r"the|you|your|is|are|what|how|when|where|please|my|me|i|it|"
    r"this|that|to|and|can|could|would|thanks|thank|hi|hey|hello|"
    r"yes|no|do|does"
    r")\b",
    re.IGNORECASE,
)


def guess_language(text: str, languages: list[str]) -> str:
    """Heuristically estimate English or Brazilian Portuguese from a transcript.

    This is not acoustic language identification. Nemotron's automatic prompt
    must be used for ASR recognition; this function is only a fallback for
    downstream voice/language selection when the model's detected language
    is not exposed by the current inference interface.
    """
    available = set(languages)

    if not text.strip():
        if "pt-BR" in available:
            return "pt-BR"
        if "en-US" in available:
            return "en-US"
        return languages[0] if languages else "en-US"

    pt_count = len(_PT.findall(text))
    en_count = len(_EN.findall(text))

    # Favor Portuguese on a tie when it is available, because it is the
    # primary expected language for this bot's current use case.
    desired = "pt-BR" if pt_count >= en_count else "en-US"

    if desired in available:
        return desired

    alternate = "en-US" if desired == "pt-BR" else "pt-BR"

    if alternate in available:
        return alternate

    return languages[0] if languages else desired
