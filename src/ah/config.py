"""Config: config/ah.toml validated with pydantic; AH_<SECTION>__<KEY> env vars override (Section 10).
Who the agent is (name, character, voice) is not here: that's the active persona (ah/persona.py)."""
from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

ROOT = Path(__file__).resolve().parents[2]
# User data (personas, memory, history, presets). AH_DATA points a second, isolated instance elsewhere.
DATA = Path(os.environ.get("AH_DATA") or ROOT / "data")
CONFIG_PATH = ROOT / "config" / "ah.toml"
LEGACY_CONFIG_PATH = ROOT / "config" / "ayre.toml"  # name before personas became generic; renamed on first load


class General(BaseModel):
    user_name: str = ""  # how personas address the user; empty reads as "the user"
    # en-US / pt-BR: recognize, reply and speak in that language only (more accurate recognition).
    # auto: detect each utterance's language and answer in it (D-2).
    language: str = "en-US"  # what YOU speak (speech recognition)
    # Every output, written or spoken, on every channel. A voice only ever speaks this language: a cloned voice
    # fed another language comes out garbled. English only for now.
    reply_language: str = "en-US"
    # The persona's mode (the console's Mood chip): focused (short answers, fewer interruptions) | playful (looser,
    # quicker, speaks up more) | quiet (speaks only when asked; its own news is held unless urgent) | auto (follows the
    # moment: agent/mood.py). The user's choice always wins.
    mode: str = "auto"
    # How much it acts on its own, 0-100: 0 only answers (urgent news still gets through), 50 the autonomy settings as
    # they are, 100 speaks up about twice as often and starts background work more readily (agent/mood.py).
    act: int = 50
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
    documents: str = str(ROOT / "documents")  # what they send it (Telegram, Discord), searched by doc_search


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
    # ElevenLabs' turn eagerness. normal: the two values above. eager: answers at the first likely end of turn
    # (threshold 0.35, waits at most 800 ms). patient: lets you pause to think (0.65, 2000 ms).
    eagerness: str = "normal"

    def timing(self) -> tuple[float, int]:
        """(end-of-turn threshold, longest silence before the turn ends anyway in ms) for this eagerness."""
        return {"eager": (0.35, 800), "patient": (0.65, 2000)}.get(self.eagerness,
                                                                    (self.tier2_threshold, self.max_silence_ms))


class Asr(BaseModel):
    engine: str = "nemotron35"
    model_dir: str = "asr\\nemotron-3.5-0.6b-int4"  # relative to models_root; onnx-community INT4 export, 560 ms chunks
    # One: measured on this model, 2 threads were 11% faster (RTF 0.50 vs 0.56) for 2.4x the CPU (14.1 vs 5.9
    # CPU-s), the second thread spinning between chunks. In long Discord calls that kept several cores busy.
    threads: int = 1


class Speaker(BaseModel):
    enabled: bool = True
    threshold: float = 0.62
    allow_guests: bool = False


class Addressing(BaseModel):
    # natural: her name (spelled roughly is fine), an open conversation window, push-to-talk or the avatar focused
    # · always: every turn from you · wake_word: outside a window the turn must start with wake_phrase
    # · ptt: push-to-talk only · muted: never (6.7)
    mode: str = "natural"
    wake_phrase: str = "hey {name}"  # CAP-08, matched on the transcript's first words
    window_s_desk: int = 20
    window_s_game: int = 8


class Agent(BaseModel):
    # Output cap per model step. Without one, a model stuck in a loop (or in hidden reasoning, or a runaway tool
    # call, none of which reaches the voice) streamed 6,000+ tokens for 87 s until LM Studio was stopped.
    voice_max_tokens: int = 400  # about 300 spoken words
    max_tokens: int = 2048  # text, Telegram, background tasks
    voice_max_steps: int = 4
    background_max_steps: int = 20
    ack_delay_ms: int = 300
    # Nothing to say yet this long after the turn ended: a short "Hmm." so the silence doesn't read as not heard.
    # 0 turns it off. Not 700: the first words usually come at ~700 ms, so it fired on nearly every turn and
    # read as a verbal tic ("Let me see. Acknowledged.", 2026-10-24); only a genuinely slow reply needs one.
    filler_ms: int = 1500
    # Tools switched off in the console (built-in or MCP, by name): never offered to the model until switched back on.
    disabled_tools: list[str] = []
    approval_timeout_s_voice: int = 20
    approval_timeout_min_telegram: int = 30
    game_background: str = "queue"
    # Conversation history (since the last summary) allowed before it's compacted: past it, older turns become a
    # summary and only the last `keep_recent` messages stay word for word (0: only the summary). Tokens, estimated
    # at 4 characters each.
    adapt_length: bool = True  # written replies: learn per channel whether brief ones keep the conversation going
    voice_history_tokens: int = 2500
    text_history_tokens: int = 8000
    keep_recent: int = 0


class Llm(BaseModel):
    # llama: ah-core runs llama-server | lmstudio: an LM Studio server already running | openrouter: hosted models
    # through openrouter.ai (OPENROUTER_API_KEY in .env)
    backend: str = "llama"
    openrouter_url: str = "https://openrouter.ai/api"
    # Free, tool-calling, the same family as the local default (persona and tool prompts tuned on Gemma 4).
    openrouter_model: str = "google/gemma-4-31b-it:free"
    # When OpenRouter can't answer (unreachable, out of credit, rate limited) or a spending limit is reached, the
    # agent moves to this local runtime and its model until it's back under the limit (checked every 10 min).
    fallback_backend: str = "llama"
    budget_day_usd: float = 0.0  # OpenRouter spend per day before falling back; 0: no limit
    budget_month_usd: float = 0.0  # per calendar month; 0: no limit
    url: str = "http://127.0.0.1:8080"  # llama-server router
    lmstudio_url: str = "http://127.0.0.1:1234"  # LM Studio's default port; token: LMSTUDIO_API_KEY in .env
    primary_model: str = "gemma-4-12b-it-qat-q4_0"  # llama backend: preset id from models\llm
    game_model: str = ""  # while a game holds the GPU (profile "game"): a lighter model; empty keeps the desk one
    models_dir: str = ""  # where language models live and download to (another SSD, say); empty: models_root\llm
    lmstudio_model: str = "google/gemma-4-12b"  # lmstudio backend: LM Studio model key
    # lmstudio backend, spoken replies only: a smaller model answers sooner (empty: lmstudio_model), and a tiny
    # draft model of the same family speeds generation by speculative decoding (empty: off).
    voice_model: str = ""
    draft_model: str = ""
    worker_model: str = ""
    # Shared by the slots (kv-unified): each keeps a ~18k-token cached prompt (system + tools + persona + history).
    # At 24k two of them couldn't both stay, and every turn pushed the other one's cache out.
    primary_ctx: int = 49152
    worker_ctx: int = 32768
    kv_cache: str = "q8_0"
    # The vision add-on (an mmproj-*.gguf beside the model): on the CPU by default, since a 31B model leaves under
    # 2 GB of GPU free; an image then takes seconds longer to read. True puts it on the GPU (faster, ~1.2 GB VRAM).
    vision_on_gpu: bool = False
    # The model is fully on the GPU, so CPU threads only feed it. llama.cpp's defaults (every core, busy-wait
    # polling at 50) spin CPU cores between tokens: the usage spikes. C-4 wants the CPU left to games.
    cpu_threads: int = 2
    poll: int = 0


class Tts(BaseModel):
    """Engines are a system choice (speed, hardware); which voice they speak in belongs to the persona."""
    engine: str = "pocket"  # pocket | kokoro | cosyvoice | fishspeech | chatterbox | indextts2 | qwen3 | ming
    # Live conversation (desk voice, Discord calls) needs first audio in ~150 ms: the GPU cloning engines take
    # 1-20 s. `engine` then speaks voice notes and Settings → Speak, where waiting is fine. Empty: `engine`.
    live_engine: str = "pocket"
    # A GPU `engine` other than the live one loads on first use and is freed after this many idle minutes (it
    # holds GBs of RAM and VRAM for voice notes and Speak). 0: keep it loaded from the start.
    idle_unload_min: int = 10
    fallback_engine: str = "kokoro"  # TTS-13: always loadable, no cloning
    threads: int = 2
    # false: speak whole sentences (natural intonation). true: start on the first clause (CHK-01, ~0.2-0.4 s
    # sooner on long sentences) at the price of a sentence-final fall at each comma with Pocket TTS.
    split_clauses: bool = False
    # Only the reply's first sentence may start at a comma (6+ words in): first audio sooner, one comma's worth
    # of the intonation cost above instead of every one.
    first_clause: bool = True
    normalize: bool = True  # even out loudness: cloned voices are as loud as their clip was recorded
    target_level: float = 0.08  # speech RMS it aims for (about -22 dBFS); raise for louder, lower for softer
    save_audio: bool = False  # every sentence she says as a WAV + its text in <data_dir>\tts\<date>\
    # Pronunciation dictionary (ElevenLabs' alias rules): {"written" = "said"}, whole words, any case, for every
    # persona and engine; a persona's own pronunciations are added on top.
    pronunciations: dict[str, str] = {}
    cosyvoice_url: str = "http://127.0.0.1:8767"
    cosyvoice_model: str = "tts\\Fun-CosyVoice3-0.5B-2512"  # relative to models_root
    # Fish Speech (deploy\setup-fishspeech.ps1): its own API server as a GPU sidecar. S1-mini (3.4 GB) fits next to
    # the LLM on a 24 GB card; S2-Pro (10 GB of weights, ~24 GB recommended) doesn't.
    fishspeech_url: str = "http://127.0.0.1:8769"
    fishspeech_model: str = "tts\\fish-speech\\openaudio-s1-mini"  # relative to models_root
    fishspeech_sample_rate: int = 44100  # both S1 and S2 codecs
    # torch.compile (needs triton-windows, installed by the setup script): ~6 tokens/s eager is 4x slower than
    # speech; compiled is faster than real time. Costs a minute or two more at startup.
    fishspeech_compile: bool = True
    # engine "openrouter": a hosted speech model that clones the persona's clip (OPENROUTER_API_KEY). Free: Fish
    # Audio's non-commercial terms; "fish-audio/s2.1-pro" is the paid one ($15 per million bytes of text).
    openrouter_voice_model: str = "fish-audio/s2.1-pro-free:free"


class S2s(BaseModel):
    """Testbed: a speech-to-speech model (MiniCPM-o 4.5, deploy\\setup-s2s.ps1) answers desk-voice turns itself,
    in the persona's cloned voice; anything needing a tool or a fact is handed to the agent (frontend/backend)."""
    enabled: bool = False
    url: str = "http://127.0.0.1:8775"
    model: str = "s2s\\MiniCPM-o-4_5"  # relative to models_root
    quant: str = "nf4"  # nf4: ~8-10 GB VRAM, fits next to the LLM | bf16: ~19 GB, full precision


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
    call_channel: str = ""  # voice channel id it calls you in (call_user); empty: the first one it can join
    guild_ids: list[str] = []  # servers to answer in (and to register /join, /leave in at once); empty = all
    voice_allowlist: list[str] = []  # who may address the persona in a call (DSC-05); empty = everyone
    greet_on_join: bool = True  # says hi when it joins a voice call
    # Alternatives separated by |, one picked at random; {name}, {user}, {channel} are filled in.
    # Empty: the persona says it in its own words.
    join_greeting: str = ""
    greet_newcomers: bool = True  # someone joins the call she's in: she greets them by name
    # Alternatives separated by |; {who} (their handle, made speakable), {name}, {channel}. Empty: her own words.
    newcomer_greeting: str = ""
    presence: bool = True  # Rich Presence on your own Discord profile while ah-core runs
    presence_image: str = "ayre_1"  # an Art Assets key of the bot's application: ayre_1, ayre_ibis, reddress
    followup_s: float = 6.0  # DSC-04: right after she spoke, the same person can go on without her name
    # Anyone answering her last reply ("Que bom, e o que você pode fazer?") within this long counts as talking to
    # her, when it sounds like a reply (you/você, a question) and doesn't name someone else.
    reply_window_s: float = 8.0
    end_of_speech_ms: int = 600  # Discord sends no audio during silence: this long without packets ends a turn
    max_speakers: int = 3  # DSC-07: decoded at once


class Telegram(BaseModel):
    """6.17. The bot starts when TELEGRAM_BOT_TOKEN is in .env (BotFather → /newbot)."""
    enabled: bool = True
    owner_id: str = ""  # your Telegram user id; the bot tells you yours when you first message it
    userbot: bool = True  # the agent's own account (channels/userbot.py), when TELEGRAM_API_ID is in .env
    userbot_handle: str = "AugmentedHumanProject"


class Calendar(BaseModel):
    """6.18. Google: one Cloud Console OAuth client, any number of Google accounts signed in through it (their
    refresh tokens in .env as GOOGLE_ACCOUNTS); used for Calendar and Gmail. Microsoft: one account
    (CALENDAR_REFRESH_TOKEN). All from Settings → Integrations."""
    provider: str = ""  # google | microsoft; empty = no calendar
    client_id: str = ""  # your OAuth "desktop app" client (Google Cloud) or app registration (Microsoft Entra)
    calendar_id: str = "primary"  # Google only: where new events go
    read_all: bool = True  # Google: read every calendar you show (shared ones, the one Samsung Calendar syncs to)
    tenant: str = "common"  # Microsoft only


class Anilist(BaseModel):
    """Settings → Integrations → Connect AniList (agent/anilist_auth.py). The secret and the token live in .env."""
    client_id: str = ""  # your client on anilist.co/settings/developer, redirect http://127.0.0.1:8774/anilist/callback


class Companion(BaseModel):
    """She starts conversations herself: a check-in, a thought, something she remembers. Only at the desk, never
    over anyone, in quiet hours, while muted or gaming."""
    enabled: bool = True
    idle_minutes: int = 25  # nothing said for at least this long
    min_gap_minutes: int = 90  # between two openers
    quiet_hours: str = "23-08"  # local hours she stays quiet, start-end
    chance: float = 0.25  # per check (every 5 min) once the above allow it: not clockwork


class Harness(BaseModel):
    """Nightly self-tuning (agent/harness.py): she studies the day's replies that missed and proposes rule changes
    you approve."""
    enabled: bool = True
    hour: int = 3  # local hour the nightly tune runs (skipped while gaming or talking)
    candidates: int = 2  # alternative rule edits probed per channel
    max_traces: int = 6  # missed replies replayed per channel


class Scheduler(BaseModel):
    grace_minutes: int = 60


class Proactive(BaseModel):
    """The always-running intelligence layer (docs/PERSONAL_TERMINAL_GAPS.md): what it reads beyond the senses, and
    how high a finding must score before it may interrupt. Everything here is opt-in and stays on this PC."""
    feeds: list[str] = []  # RSS/Atom URLs: news topics, job boards, course openings, releases
    repos: list[str] = []  # git repositories whose commits count as project activity
    notes: list[str] = []  # folders of notes and documents (titles and headings only are indexed)
    browsing: bool = False  # read this PC's Chrome/Edge history (domains and titles) for the interest profile
    app_categories: dict[str, str] = {}  # program -> work | learning | play | social, for time per category
    mood_checkin_days: int = 3  # ask how they feel every N days (the labels the burnout model learns from); 0: never
    min_score: float = 0.5  # a finding must score this: the geometric mean of impact, urgency, alignment, confidence, novelty


class Phrases(BaseModel):
    """What the agent says around game unload mode. These are templates: each persona gets its own wording of them,
    written once by the model in its voice (agent/phrases.py) and editable in Settings → Profiles. {why} and {game}
    are filled in when it's said."""
    unloaded: str = "My models are unloaded because {why}. I'll be back when they reload; urgent things still reach you."
    budget: str = "{game} is starting: entering lowest budget mode."
    full: str = "The game is closed: entering full capabilities mode again."


class Games(BaseModel):
    exe_allowlist: list[str] = []
    library_paths: list[str] = ["C:\\Program Files (x86)\\Steam\\steamapps\\common"]
    vram_trigger_gb: float = 2
    hysteresis_s: int = 120
    think_while_gaming: bool = False  # Telegram/chat replies skip the model's thinking while a game shares the GPU
    # Heavy games (Cyberpunk 2077): unload the LLM and the ASR while they run, back when the game ends. Urgent
    # things still reach you, worded by the light models, not the LLM.
    unload_on_game: bool = False
    unload_games: list[str] = []  # only for these (part of the game's name, any case); empty: every game
    keep_tts: bool = True  # a CPU voice (Pocket, Kokoro) keeps speaking those alerts; a GPU one is switched off


class Presence(BaseModel):
    away_after_s: int = 300


class Phone(BaseModel):
    """Where your phone says you are (agent/phone.py): Telegram locations, or POST /phone from Home Assistant,
    iOS Shortcuts, Tasker."""
    home: str = ""  # "lat,lon"; or send your location to the bot and say "this is home"
    work: str = ""
    radius_m: int = 200  # a location this close to home/work counts as there
    stale_minutes: int = 180  # older reports count as "unknown"
    # A live location shared on Telegram: arriving somewhere gets a reaction at once; moving on gets a one-line
    # "does this matter?" check only past this distance, and at most this often (the agent may answer nothing).
    live_move_km: float = 1.0
    live_every_min: int = 10
    # The companion app (android/, Docs/COMPANION_APP.md), sent to each device by Settings → Phone → Configure.
    app_url: str = ""  # wss://…/phone/ws; empty: the tunnel's (hub.public_url). Each hub has its own.
    hr_every_s: int = Field(10, ge=1, le=3600)  # watch: heart rate and arm movement at most this often
    motion: bool = True  # watch: arm movement from the accelerometer
    location_every_s: int = Field(60, ge=10, le=3600)  # phone
    health_every_min: int = Field(15, ge=1, le=240)
    apps: bool = False  # phone: send the foreground app's name (opt-in; Usage access granted on the phone)  # phone: steps, sleep and HRV read from Health Connect


class Senses(BaseModel):
    """What the agent may notice on this PC (agent/context.py), on top of presence, games, phone and watch."""
    apps: bool = True  # the program in front (its name, never the window title)
    media: bool = True  # what Spotify is playing
    weather: bool = True  # forecast where the phone is (Open-Meteo: the location, rounded to ~1 km, leaves the PC)
    travel: bool = True  # drive time to the next event's place (OpenStreetMap: its place and yours leave the PC)
    email: bool = True  # unread important Gmail, sender + subject (asked for when you connect the Google calendar)
    anime: bool = True  # new episodes of what you watch (AniList)
    pc_health: bool = True  # disk space, GPU temperature, finished downloads
    money: bool = True  # balances, spending, card bills (Open Finance via Pluggy; [money])
    steam: bool = True  # friends online, wishlist on sale (STEAM_API_KEY in .env; steam.steam_id)
    # Only while a model on this PC answers (llama-server, LM Studio): with OpenRouter in use these stay here, not
    # refreshed, out of the Now note, their tools hidden. Names above, plus "phone" (location, health, sleep) and
    # "calendar".
    local_only: list[str] = ["money", "email", "phone"]


class Money(BaseModel):
    """Your bank accounts through Open Finance (agent/money.py, free Meu Pluggy plan). PLUGGY_CLIENT_ID and
    PLUGGY_CLIENT_SECRET go in .env; the Item ID of each connected bank here (the personal plan can't list them)."""
    item_ids: list[str] = []
    big_purchase: float = 500.0  # a purchase this big (R$) is worth a mention


class Steam(BaseModel):
    """Friends online and wishlist sales (agent/steam.py). STEAM_API_KEY goes in .env."""
    steam_id: str = ""  # your SteamID64 (17 digits, steamid.io finds it)
    country: str = "br"  # store region for prices
    min_discount: int = 30  # a wishlist sale at least this deep is worth a mention


class Autonomy(BaseModel):
    """The initiative loop (agent/initiative.py): when something changes, the agent decides whether it's worth
    telling you. `pause` from any channel stops it (and auto-approvals) until resumed."""
    enabled: bool = True
    check_every_min: int = 5  # also on every change it notices
    cooldown_min: int = 45  # at least this long between two things it brings up on its own
    daily_max: int = 8
    trust_after: int = 5  # approvals of the same tool before it offers "always"; 0: never offers
    call_if_unanswered_min: int = 5  # an urgent message unanswered this long while away: it calls; 0: never calls


class Claude(BaseModel):
    """A stronger model on demand: Claude Code headless (`claude -p`), only with an explicit yes each time. Log in
    once with `claude setup-token` and paste the token in Settings → Integrations (CLAUDE_CODE_OAUTH_TOKEN)."""
    enabled: bool = True
    path: str = "claude"  # the Claude Code CLI: on PATH, or its full path
    model: str = "opus"  # an alias (opus, sonnet) or a full model id; "" for the CLI's default
    timeout_min: int = 10
    # Your standing yes for background thinking (morning plan, evening review, work on a goal): read-only, no
    # workspace files, at most background_daily_max calls a day. Off: every use asks, as before.
    think_in_background: bool = False
    background_daily_max: int = 5


class Hub(BaseModel):
    """The always-on endpoints a phone reaches from anywhere (Docs/JARVIS.md §5): for now the PC, through a
    Cloudflare Tunnel to this port; later a VPS."""
    public_port: int = Field(0, ge=0, le=65535)  # 127.0.0.1:<port>, /phone and /webhook/* only, for the tunnel; 0: off
    public_url: str = ""  # the tunnel's address (https://...), for services that call back: Pluggy's webhook

    @field_validator("public_url")
    @classmethod
    def _origin(cls, v: str) -> str:
        """Just the address: "https://x.dev/phone" (the OwnTracks URL, pasted here) broke every callback built on it."""
        from urllib.parse import urlsplit

        u = urlsplit(v.strip())
        return f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else v.strip()


class Avatar(BaseModel):
    kind: str = "sphere"  # sphere (the orb) | vrm (6.21 v2)
    # The window the app opens with: avatar (the floating orb) | console. With the console, the avatar still runs,
    # veiled (transparent, click-through): it's the one in the voice room, holding the mic.
    start_window: str = "console"  # the app (console and settings together) by default; "avatar": only the avatar
    show_at_start: bool = True  # False: the avatar starts hidden (veiled, still listening); the tray shows it
    active: str = ""  # vrm: a file in models\avatars; empty = the first one there
    hide_in_game: bool = True
    captions: bool = False
    # Orb look per state (Settings → Appearance → Orb states): {state: {animation, speed, color, opacity}};
    # missing states and keys keep their defaults. color "" = the persona's.
    orb: dict[str, dict] = {}


class Privacy(BaseModel):
    transcript_retention_days: int = 30
    store_audio: bool = False
    event_retention_days: int = 90  # the activity log (agent/context.py): PC, game, place, sleep changes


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
    s2s: S2s = S2s()
    hub: Hub = Hub()
    senses: Senses = Senses()
    autonomy: Autonomy = Autonomy()
    money: Money = Money()
    steam: Steam = Steam()
    claude: Claude = Claude()
    bargein: Bargein = Bargein()
    discord: Discord = Discord()
    telegram: Telegram = Telegram()
    calendar: Calendar = Calendar()
    companion: Companion = Companion()
    anilist: Anilist = Anilist()
    scheduler: Scheduler = Scheduler()
    harness: Harness = Harness()
    games: Games = Games()
    phrases: Phrases = Phrases()
    proactive: Proactive = Proactive()
    presence: Presence = Presence()
    phone: Phone = Phone()
    avatar: Avatar = Avatar()
    privacy: Privacy = Privacy()
    hotkeys: Hotkeys = Hotkeys()
    ui: Ui = Ui()

    @property
    def models_root(self) -> Path:
        return Path(os.path.expandvars(self.paths.models_root))

    @property
    def llm_dir(self) -> Path:
        return Path(os.path.expandvars(self.llm.models_dir)) if self.llm.models_dir else self.models_root / "llm"


ENV_PATH = ROOT / ".env"
SECRET_KEYS = ("AH_API_TOKEN", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "WEBHOOK_TOKEN")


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
           "LIVEKIT_API_SECRET": secrets.token_urlsafe(32), "WEBHOOK_TOKEN": secrets.token_urlsafe(24)}
    missing = {k: new[k] for k in SECRET_KEYS if not out[k]}
    if missing:
        with open(path, "a", encoding="utf-8") as f:
            if path.stat().st_size and not path.read_text("utf-8").endswith("\n"):
                f.write("\n")
            f.writelines(f"{k}={v}\n" for k, v in missing.items())
        out.update(missing)
    return out


def secret(key: str) -> str:
    return os.environ.get(key) or env_file().get(key, "")


def set_secret(key: str, value: str, path: Path = ENV_PATH) -> None:
    """Replace or add KEY=value in `.env` (git-ignored, SEC-03)."""
    lines = path.read_text("utf-8").splitlines() if path.exists() else []
    lines = [l for l in lines if l.partition("=")[0].strip() != key] + [f"{key}={value}"]
    write_atomic(path, "\n".join(lines) + "\n")
    os.environ[key] = value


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


held_backend = ""  # the backend chosen in Settings while ah-core has fallen back to a local one (main.Core.fall_back)


def save(cfg: Config, path: Path = CONFIG_PATH) -> None:
    """UI-02. A temporary fallback (OpenRouter out of budget or unreachable) is never what gets saved: any setting
    changed meanwhile would otherwise write the local backend over the user's choice."""
    out = []
    data = cfg.model_dump()
    if held_backend:
        data["llm"]["backend"] = held_backend
    for section, fields in data.items():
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
