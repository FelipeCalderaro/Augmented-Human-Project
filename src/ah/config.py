"""Config: config/ah.toml validated with pydantic; AH_<SECTION>__<KEY> env vars override (Section 10).
Who the agent is (name, character, voice) is not here: that's the active persona (ah/persona.py)."""
from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
# User data (personas, memory, history, presets). AH_DATA points a second, isolated instance elsewhere.
DATA = Path(os.environ.get("AH_DATA") or ROOT / "data")
CONFIG_PATH = ROOT / "config" / "ah.toml"
LEGACY_CONFIG_PATH = ROOT / "config" / "ayre.toml"  # name before personas became generic; renamed on first load


class General(BaseModel):
    user_name: str = ""  # how personas address the user; empty reads as "the user"
    # en-US / pt-BR: recognize, reply and speak in that language only (more accurate recognition).
    # auto: detect each utterance's language and answer in it (D-2).
    language: str = "en-US"
    greet_on_connect: bool = True  # the persona welcomes the user back when the avatar window connects
    greeting_cooldown_s: int = 120  # ...at most this often, so window reloads and reconnects don't repeat it
    # Alternatives separated by |, one picked at random; {name} and {user} are filled in.
    # Empty: the persona says it in its own words.
    boot_greeting: str = ""  # the first time after ah-core starts
    return_greeting: str = ""  # when the avatar window reconnects later
    data_dir: str = "%LOCALAPPDATA%\\AugmentedHuman"
    languages: list[str] = ["en-US", "pt-BR"]


class Paths(BaseModel):
    models_root: str = str(ROOT / "models")
    workspace: str = str(ROOT / "workspace")


class LiveKit(BaseModel):
    url: str = "ws://127.0.0.1:7880"
    room: str = "ah"


class Audio(BaseModel):
    headset_mode: bool = False


class Vad(BaseModel):
    min_speech_duration: float = 0.1
    min_silence_duration: float = 0.096
    activation_threshold: float = 0.6
    prefix_padding: float = 0.3


class Turn(BaseModel):
    detector: str = "smart_turn"
    tier1_threshold: float = 0.85
    tier2_delay_ms: int = 96
    tier2_threshold: float = 0.5
    max_silence_ms: int = 1200
    resume_grace_ms: int = 400


class Asr(BaseModel):
    engine: str = "nemotron35"
    model_dir: str = "asr\\nemotron-3.5-0.6b-int4"  # relative to models_root; onnx-community INT4 export, 560 ms chunks
    threads: int = 2


class Speaker(BaseModel):
    enabled: bool = True
    threshold: float = 0.62
    allow_guests: bool = False


class Addressing(BaseModel):
    mode: str = "natural"
    window_s_desk: int = 20
    window_s_game: int = 8


class Agent(BaseModel):
    voice_max_steps: int = 4
    background_max_steps: int = 20
    ack_delay_ms: int = 300
    approval_timeout_s_voice: int = 20
    approval_timeout_min_telegram: int = 30
    game_background: str = "queue"


class Llm(BaseModel):
    backend: str = "llama"  # llama: ah-core runs llama-server | lmstudio: an LM Studio server already running
    url: str = "http://127.0.0.1:8080"  # llama-server router
    lmstudio_url: str = "http://127.0.0.1:1234"  # LM Studio's default port; token: LMSTUDIO_API_KEY in .env
    primary_model: str = "gemma-4-12b-it-qat-q4_0"  # llama backend: preset id from models\llm
    lmstudio_model: str = "google/gemma-4-12b"  # lmstudio backend: LM Studio model key
    worker_model: str = ""
    primary_ctx: int = 24576
    worker_ctx: int = 32768
    kv_cache: str = "q8_0"
    # The model is fully on the GPU, so CPU threads only feed it. llama.cpp's defaults (every core, busy-wait
    # polling at 50) spin CPU cores between tokens: the usage spikes. C-4 wants the CPU left to games.
    cpu_threads: int = 2
    poll: int = 0


class Tts(BaseModel):
    """Engines are a system choice (speed, hardware); which voice they speak in belongs to the persona."""
    engine: str = "pocket"  # pocket | kokoro | cosyvoice
    fallback_engine: str = "kokoro"  # TTS-13: always loadable, no cloning
    threads: int = 2
    # false: speak whole sentences (natural intonation). true: start on the first clause (CHK-01, ~0.2-0.4 s
    # sooner on long sentences) at the price of a sentence-final fall at each comma with Pocket TTS.
    split_clauses: bool = False
    cosyvoice_url: str = "http://127.0.0.1:8767"
    cosyvoice_model: str = "tts\\Fun-CosyVoice3-0.5B-2512"  # relative to models_root


class Speculation(BaseModel):
    prefill: bool = True
    prefill_min_interval_ms: int = 150
    preemptive_generation: bool = True
    preemptive_tts: bool = True


class Bargein(BaseModel):
    # BRG-01's 250 ms assumes speaker check (6.4), which doesn't exist yet; without it 250 ms let echo and
    # small noises cut replies off. 500 ms is LiveKit's own default.
    min_speech_ms: int = 500
    min_words: int = 1  # an interruption needs at least one transcribed word
    duck: bool = False


class Discord(BaseModel):
    """6.19. The bot starts when DISCORD_BOT_TOKEN is in .env (or the environment)."""
    # Ids are strings: Discord snowflakes are past JavaScript's exact-integer range, Settings would round them.
    enabled: bool = True
    owner_id: str = ""  # your Discord user id: the persona knows you anywhere, /join finds your call, DMs are yours
    guild_ids: list[str] = []  # servers to answer in (and to register /join, /leave in at once); empty = all
    voice_allowlist: list[str] = []  # who may address the persona in a call (DSC-05); empty = everyone
    greet_on_join: bool = True  # says hi when it joins a voice call
    # Alternatives separated by |, one picked at random; {name}, {user}, {channel} are filled in.
    # Empty: the persona says it in its own words.
    join_greeting: str = ""
    presence: bool = True  # Rich Presence on your own Discord profile while ah-core runs
    presence_image: str = "ayre_1"  # an Art Assets key of the bot's application: ayre_1, ayre_ibis, reddress
    followup_s: float = 6.0  # DSC-04: right after she spoke, the same person can go on without her name
    end_of_speech_ms: int = 600  # Discord sends no audio during silence: this long without packets ends a turn
    max_speakers: int = 3  # DSC-07: decoded at once


class Scheduler(BaseModel):
    grace_minutes: int = 60


class Games(BaseModel):
    exe_allowlist: list[str] = []
    library_paths: list[str] = ["C:\\Program Files (x86)\\Steam\\steamapps\\common"]
    vram_trigger_gb: float = 2
    hysteresis_s: int = 120


class Presence(BaseModel):
    away_after_s: int = 300


class Avatar(BaseModel):
    kind: str = "sphere"
    active: str = ""
    hide_in_game: bool = True
    captions: bool = False


class Privacy(BaseModel):
    transcript_retention_days: int = 30
    store_audio: bool = False


class PersonaSel(BaseModel):
    active: str = "ayre"  # folder name under data/personas


class Ui(BaseModel):
    theme: str = "dark"  # dark (Night shift) | light (Newsprint): the Inkwright design system's two themes


class Hotkeys(BaseModel):
    """SUP-04. Accelerators in Tauri's format: modifiers + a KeyboardEvent.code, e.g. "Ctrl+Alt+KeyM"."""
    mute: str = "Ctrl+Alt+KeyM"
    stop: str = "Ctrl+Alt+Period"
    ptt: str = "Ctrl+Alt+Space"


class Config(BaseModel):
    general: General = General()
    persona: PersonaSel = PersonaSel()
    paths: Paths = Paths()
    livekit: LiveKit = LiveKit()
    audio: Audio = Audio()
    vad: Vad = Vad()
    turn: Turn = Turn()
    asr: Asr = Asr()
    speaker: Speaker = Speaker()
    addressing: Addressing = Addressing()
    agent: Agent = Agent()
    llm: Llm = Llm()
    tts: Tts = Tts()
    speculation: Speculation = Speculation()
    bargein: Bargein = Bargein()
    discord: Discord = Discord()
    scheduler: Scheduler = Scheduler()
    games: Games = Games()
    presence: Presence = Presence()
    avatar: Avatar = Avatar()
    privacy: Privacy = Privacy()
    hotkeys: Hotkeys = Hotkeys()
    ui: Ui = Ui()

    @property
    def models_root(self) -> Path:
        return Path(os.path.expandvars(self.paths.models_root))


ENV_PATH = ROOT / ".env"
SECRET_KEYS = ("AH_API_TOKEN", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")


def env_file(path: Path = ENV_PATH) -> dict[str, str]:
    """KEY=VALUE lines of `.env`; comments and blank lines skipped."""
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text("utf-8").splitlines():
            k, sep, v = line.partition("=")
            if sep and not k.strip().startswith("#"):
                out[k.strip()] = v.strip().strip('"')
    return out


def load_secrets(path: Path = ENV_PATH) -> dict[str, str]:
    """Local secrets shared by ah-ui, ah-core, livekit-server and ah-bench: process env first, then `.env`
    (git-ignored, SEC-03). Missing ones are generated once and appended to `.env`, so a hand-started ah-core
    and the app always agree. ah-ui creates the same file in the same format when it starts first."""
    import secrets

    file = env_file(path)
    out ={k: os.environ.get(k) or file.get(k, "") for k in SECRET_KEYS}
    new = {"AH_API_TOKEN": secrets.token_urlsafe(32), "LIVEKIT_API_KEY": "ah" + secrets.token_hex(6),
           "LIVEKIT_API_SECRET": secrets.token_urlsafe(32)}
    missing = {k: new[k] for k in SECRET_KEYS if not out[k]}
    if missing:
        with open(path, "a", encoding="utf-8") as f:
            if path.stat().st_size and not path.read_text("utf-8").endswith("\n"):
                f.write("\n")
            f.writelines(f"{k}={v}\n" for k, v in missing.items())
        out.update(missing)
    return out


def toml_value(v) -> str:
    """JSON scalars and arrays are valid TOML values; dicts become inline tables."""
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{json.dumps(k)} = {toml_value(x)}" for k, x in v.items()) + " }"
    return json.dumps(v, ensure_ascii=False)


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, "utf-8")
    tmp.replace(path)


def save(cfg: Config, path: Path = CONFIG_PATH) -> None:
    """UI-02."""
    out = []
    for section, fields in cfg.model_dump().items():
        out.append(f"[{section}]")
        out += [f"{k} = {toml_value(v)}" for k, v in fields.items()]
        out.append("")
    write_atomic(path, "\n".join(out))


def load(path: Path = CONFIG_PATH) -> Config:
    if path == CONFIG_PATH and not path.exists() and LEGACY_CONFIG_PATH.exists():
        LEGACY_CONFIG_PATH.replace(path)
    raw = tomllib.loads(path.read_text("utf-8")) if path.exists() else {}
    for key, value in os.environ.items():
        if key.startswith("AH_") and "__" in key:
            section, _, field = key[3:].lower().partition("__")
            try:
                value = json.loads(value)  # numbers, bools, lists; bare strings stay strings
            except ValueError:
                pass
            raw.setdefault(section, {})[field] = value
    return Config.model_validate(raw)
