"""Discord channel (6.21): the active persona as a Discord bot, run inside ah-core.

Text: answers when @mentioned in a server (or in a DM from the owner). Audio attachments
and voice messages are transcribed and answered. "summarize" / "resume" in a mention:
a summary of the channel's recent messages, as text plus a voice note in the persona's voice.

Voice: /join and /leave. In a call it hears everyone, transcribes each turn, answers turns
addressed to the persona, and supports same-speaker follow-ups.

Address detection:
- Uses persona.name and persona.name_aliases.
- Supports exact names, multiword aliases, and likely speech-recognition misspellings
  near the start of an utterance.
- Also supports natural direct requests such as "Hey, could you help me?" when the
  persona's name was omitted or mistranscribed.
- Fuzzy matching is deliberately constrained to reduce accidental activations.

Speaker identity:
- Uses the actual Discord username when available, rather than a decorated server nickname.
- Removes symbols, emoji, and decorative characters from the name used in conversation.
- Falls back to other Discord name fields when a username is unavailable.

Group conversation detection:
- Tracks speech start/end times per speaker.
- Detects rapid exchanges between different speakers.
- Suppresses unsolicited responses while people are likely talking to one another.
- Explicitly addressing the persona overrides group-conversation suppression.
- Follow-up sessions belong to one speaker and expire after inactivity.
- Follow-up timing uses audio-turn timestamps, so ASR/LLM latency does not prematurely
  expire a valid follow-up.

Everything said on Discord is untrusted input: tools there are read-only (Agent.tool_schemas, DSC-06).
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import os
import difflib
import io
import math
import queue
import re
import threading
import time
import unicodedata
import warnings
from pathlib import Path

import discord
import numpy as np
import soundfile as sf
from discord.sinks import Sink
from loguru import logger
from scipy.signal import resample_poly

from ah.main import Core
from ah.agent.core import day_key
from ah.config import DATA
from ah.speech.asr import guess_language
from ah.speech.chunker import ClauseChunker, normalize
from ah.voice.bridge_llm import TAG, TagStripper

FRAME = 3840  # 20 ms of 48 kHz stereo int16
SILENCE = b"\0" * FRAME
SUMMARY = re.compile(r"\b(summar|resum)", re.I)
SORRY = "Sorry, something went wrong on my side."

# Discord receive PCM is expected to be 48 kHz, stereo, signed 16-bit.
VOICE_SAMPLE_RATE = 48000
VOICE_CHANNELS = 2
VOICE_SAMPLE_WIDTH = 2
VOICE_BYTES_PER_FRAME = VOICE_CHANNELS * VOICE_SAMPLE_WIDTH
MIN_UTTERANCE_SECONDS = 0.4

# Group-conversation heuristics. These can be overridden by adding the corresponding
# attributes to cfg.discord; the existing configuration does not need to change.
DEFAULT_GROUP_EXCHANGE_GAP_S = 1.5
DEFAULT_GROUP_CONVERSATION_HOLD_S = 4.0

# Tolerate a small overlap when another turn begins while ASR for the previous turn
# is still running. This is separate from the regular follow-up expiration window.
FOLLOWUP_OVERLAP_TOLERANCE_S = 6
FOLLOWUP_WINDOW_DEFAULT_S = 45

# A greeting followed by a request/question can indicate a direct request even when
# the ASR misses the persona's name.
_GREETING_PREFIX = re.compile(
    r"^\s*(?:hey|hi|hello|hiya|howdy|yo|excuse\s+me)[\s,!.:;-]+",
    re.I,
)

_DIRECT_REQUEST = re.compile(
    r"\b(?:"
    r"can|could|would|will|please|tell|show|say|help|"
    r"what|how|where|why|who|when|which|"
    r"do|does|did|is|are|am|have|has|"
    r"explain|describe|give|read|repeat|summarize|"
    r"introduce|translate|check|find|look|"
    r"make|write|create|recommend|suggest|"
    r"play|stop|join|leave|"
    r")\b",
    re.I,
)

_SECOND_PERSON = re.compile(
    r"\b(?:you|your|you're|you've|you'll|yourself|yourselves)\b",
    re.I,
)

_WORDS = re.compile(r"[^\W_]+(?:['’][^\W_]+)?", re.UNICODE)

# Short utterances and very short persona names are inherently ambiguous. Fuzzy
# activation therefore requires a request cue and a name-like token at the beginning.
_MIN_FUZZY_NAME_LENGTH = 3
_FUZZY_NAME_THRESHOLD = 0.72


def _user_id(user: discord.User) -> int | None:
    """Return a Discord speaker ID even if py-cord gives us discord.Object."""
    value = getattr(user, "id", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _clean_person_name(value: str | None) -> str:
    """Remove decorative symbols while preserving letters, numbers, and word spacing.

    Unicode-aware filtering preserves names written in non-Latin scripts. Punctuation,
    emoji, symbols, and formatting characters are removed, then whitespace is collapsed.

    Examples:
        "♰ Volk ☩" -> "Volk"
        "✨ Alex ✨" -> "Alex"
        "星野 アイリ" -> "星野 アイリ"
        "user_123" -> "user123"
    """
    if not value:
        return ""

    cleaned = []
    pending_space = False

    for char in str(value):
        category = unicodedata.category(char)

        if category.startswith(("L", "N")):
            if pending_space and cleaned:
                cleaned.append(" ")
            cleaned.append(char)
            pending_space = False
        elif char.isspace():
            pending_space = bool(cleaned)
        else:
            # Ignore punctuation, symbols, emoji, marks, and formatting characters.
            # Combining marks are retained only when they follow a letter/number,
            # which helps preserve accented names represented with decomposed Unicode.
            # pending_space: a symbol came in between ("Sil ⚔️": the emoji's U+FE0F is a mark too, not an accent).
            if category.startswith("M") and cleaned and not pending_space:
                cleaned.append(char)
            else:
                pending_space = bool(cleaned)

    return "".join(cleaned).strip()


def _user_name(user) -> str:
    """Resolve a clean Discord username, not a decorated server nickname.

    Discord's actual username is preferred because display_name may contain roleplay
    decorations, symbols, or emojis. Fallbacks handle receive packets containing
    partial Discord objects that do not expose the full user record.
    """
    candidates = (
        getattr(user, "name", None),
        getattr(user, "global_name", None),
        getattr(user, "display_name", None),
    )

    for candidate in candidates:
        cleaned = _clean_person_name(candidate)
        if cleaned:
            return cleaned

    uid = _user_id(user)
    return f"Discord user {uid}" if uid is not None else "Discord user"


def spoken_name(user) -> str:
    """The person's name in this server as it should be said out loud: the server nickname, else their global
    display name, else the handle. Separators become spaces, camelCase splits, trailing digits and decorations
    go ("felipe.calderaro" -> "felipe calderaro", "BigBoss_77" -> "Big Boss", "xX_Volk_Xx" -> "Volk",
    "⚔️ Leinad | GM" -> "Leinad GM"). The next one is used when a name leaves nothing sayable."""
    for raw in (getattr(user, "nick", None), getattr(user, "global_name", None), getattr(user, "name", None)):
        s = re.sub(r"[._\-]+", " ", str(raw or ""))
        s = re.sub(r"^x+\s+|\s+x+$", "", s, flags=re.I)  # gamer xX_..._Xx wrapping, before camelCase splits it
        s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)  # camelCase
        s = re.sub(r"\d+\b", "", _clean_person_name(s))  # numeric suffixes aren't said
        s = " ".join(s.split())
        if s:
            return s
    return "there"


def _persona_names(name: str, aliases: list[str] | None) -> list[str]:
    """Return normalized, nonempty persona names without duplicate aliases."""
    result = []
    seen = set()

    for value in (name, *(aliases or [])):
        value = str(value or "").strip()
        key = value.casefold()

        if value and key not in seen:
            result.append(value)
            seen.add(key)

    return result


def _exact_name_match(text: str, name: str, aliases: list[str] | None) -> bool:
    """Match a configured name/alias as a complete word or phrase."""
    names = _persona_names(name, aliases)
    if not names:
        return False

    pattern = "|".join(
        re.escape(value) for value in sorted(names, key=len, reverse=True)
    )
    return bool(re.search(rf"(?<!\w)(?:{pattern})(?!\w)", text, re.I))


def _strip_opening_greeting(text: str) -> str:
    """Remove one optional greeting before attempting name matching."""
    return _GREETING_PREFIX.sub("", text, count=1).lstrip(" ,.!?:;-")


def _request_like(text: str) -> bool:
    """Return whether the utterance contains enough evidence of a direct request."""
    if not text or not _DIRECT_REQUEST.search(text):
        return False

    # A question mark or second-person wording is useful evidence, but imperatives
    # such as "Ayre, explain this" should also work.
    return bool(
        "?" in text
        or _SECOND_PERSON.search(text)
        or re.match(
            r"^\s*(?:please\s+)?"
            r"(?:tell|show|say|help|explain|describe|give|read|repeat|"
            r"summarize|introduce|translate|check|find|look|make|write|"
            r"create|recommend|suggest|play|stop|join|leave)\b",
            text,
            re.I,
        )
    )


def _fuzzy_name_at_start(
    text: str,
    name: str,
    aliases: list[str] | None,
) -> bool:
    """Tolerate likely ASR name errors at the start of a direct request.

    The matcher tries the original text and a version with one greeting removed.
    It only fuzzy-matches the opening word or phrase, never arbitrary words in the
    middle of a sentence. A request cue must appear after the candidate name.

    This works across languages without hardcoding any particular language's
    pronunciation. Similar spellings can match a configured name when the utterance
    contains enough evidence of direct address.
    """
    names = _persona_names(name, aliases)
    if not names:
        return False

    variants = [text.strip()]
    without_greeting = _strip_opening_greeting(text)
    if without_greeting and without_greeting.casefold() != text.strip().casefold():
        variants.append(without_greeting)

    for candidate_text in variants:
        words = _WORDS.findall(candidate_text)
        if not words:
            continue

        remainder = candidate_text[len(words[0]) :].lstrip(" ,.!?:;-")
        if not _request_like(remainder):
            continue

        for configured_name in names:
            name_words = _WORDS.findall(configured_name)
            if not name_words:
                continue

            candidate_words = words[: len(name_words)]
            if len(candidate_words) != len(name_words):
                continue

            candidate_phrase = " ".join(candidate_words).casefold()
            target_phrase = " ".join(name_words).casefold()

            if candidate_phrase == target_phrase:
                return True

            if len(target_phrase.replace(" ", "")) < _MIN_FUZZY_NAME_LENGTH:
                continue

            similarity = difflib.SequenceMatcher(
                None,
                candidate_phrase,
                target_phrase,
            ).ratio()

            if similarity >= _FUZZY_NAME_THRESHOLD:
                return True

            # Compare single-word names after normalizing repeated letters.
            if (
                len(name_words) == 1
                and len(candidate_words) == 1
                and len(name_words[0]) >= _MIN_FUZZY_NAME_LENGTH
            ):
                candidate = candidate_words[0].casefold()
                target = name_words[0].casefold()

                compact_candidate = re.sub(r"(.)\1+", r"\1", candidate)
                compact_target = re.sub(r"(.)\1+", r"\1", target)

                compact_similarity = difflib.SequenceMatcher(
                    None,
                    compact_candidate,
                    compact_target,
                ).ratio()

                if compact_similarity >= _FUZZY_NAME_THRESHOLD:
                    return True

    return False


def explicitly_addressed(
    text: str,
    name: str,
    aliases: list[str] | None,
) -> bool:
    """Determine whether an utterance explicitly or strongly appears directed at the persona."""
    if not text or not text.strip():
        return False

    if _exact_name_match(text, name, aliases):
        return True

    if _fuzzy_name_at_start(text, name, aliases):
        return True

    # Natural address forms where the name is omitted:
    # "Hey, can you help me?"
    # "Hello, could you introduce yourself?"
    # "Hi, tell me about this."
    greeting = _GREETING_PREFIX.match(text)
    if greeting:
        remainder = text[greeting.end() :].strip()

        if _request_like(remainder) and (
            _SECOND_PERSON.search(remainder)
            or re.match(
                r"^\s*(?:please\s+)?"
                r"(?:tell|show|say|help|explain|describe|give|read|repeat|"
                r"summarize|introduce|translate|check|find|look|make|write|"
                r"create|recommend|suggest|play|stop|join|leave)\b",
                remainder,
                re.I,
            )
        ):
            return True

    return False


# The owner telling her to leave the call, English and Portuguese ("leave the call", "you can go", "sai da call").
LEAVE = re.compile(r"\b(?:leave|exit|quit|disconnect|drop|get out of|hang up)\b[^.?!]{0,25}\b(?:call|channel|discord|voice)\b"
                   r"|\b(?:you can (?:go|leave)|log off|go offline|disconnect)\s*[.!]?\s*$"
                   r"|\b(?:sai(?:a|r)?|desconecta|deixa|larga)\b[^.?!]{0,20}\b(?:call|canal|chamada|discord|voz)\b"
                   r"|\bpode (?:sair|ir)\b", re.I)
LEAVE_LINES = {"en": "Leaving the call. See you later."}
# Away mode, switched by the owner in the call (understood here, like LEAVE) or with the discord_away tool.
from ah.agent.core import AWAY_OFF, AWAY_ON  # noqa: E402  (shared: core switches it from the owner's other channels)

NAME_WINDOW_S = 1.5  # someone not talking with her: only this much is recognised first, to hear her name
AWAY_TELL_AGAIN_S = 120  # one person calling for the owner again and again: told once every 2 min


def stop_playing(vc) -> None:
    """Stop what she's saying, and only that. py-cord's VoiceClient.stop() also stops the audio reader: after the
    first barge-in (2026-10-27, 16:47) the bot heard nothing more in the call, in any language. ponytail: the
    player is a private attribute; check it on a py-cord upgrade (stop() without the reader would do)."""
    player = getattr(vc, "_player", None)
    if player is not None:
        player.stop()  # its thread ends and resolves the play future itself


def calls_for(text: str, names: set[str]) -> bool:
    """Someone said the owner's name ("Felipe?", "cadê o prometeus") anywhere in what they said. Accents and case
    don't matter; names under 3 letters are skipped (too many false hits)."""
    import unicodedata

    fold = lambda s: "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")  # noqa: E731
    t = fold(text)
    return any(re.search(rf"\b{re.escape(fold(n))}\b", t) for n in names if len(n.strip()) >= 3)


# Second person or a question, English and Portuguese: what a reply to her sounds like.
_TO_YOU = re.compile(r"\b(?:you|your|you're|yourself|você|voce|vc|tu|te|teu|tua|seu|sua|contigo|consegue|sabe)\b",
                     re.I)
_QUESTION = re.compile(r"^\W*(?:(?:and|e)\s+)?(?:what|how|why|when|where|who|which|can|could|do|does|did|is|are|"
                       r"will|would|o\s+que|qual|quais|como|quando|onde|quem|por\s*que|pode|consegue|tem)\b|\?\s*$",
                       re.I)


def answers_me(text: str, others: list[str], since_spoke: float, turns_since: int, window: float) -> bool:
    """Someone in the call answering her without her name: "Que bom, e o que você pode fazer?" right after she
    spoke. Adjacency is the evidence (who spoke last, how recently), as in addressee-recognition work: started
    within `window` s of her reply, one of the first two turns since, with a you/question cue, and not calling
    someone else in the call by name. # ponytail: rules, no model; an LLM judge (DiscussLLM-style) if it misfires."""
    if since_spoke < 0 or since_spoke > window or turns_since > 1:
        return False
    from ah.voice.addressing import vocative

    if any(vocative(text, o, []) for o in others):
        return False  # "Ana, você viu isso?" is to Ana
    return bool(_TO_YOU.search(text) or _QUESTION.search(text))


def addressed(
    text: str,
    name: str,
    aliases: list[str] | None,
    follow_up: bool,
) -> bool:
    """Compatibility helper: explicit address or a valid same-speaker follow-up."""
    return follow_up or explicitly_addressed(text, name, aliases)


def to_asr(audio: np.ndarray, sr: int) -> np.ndarray:
    """Convert audio of any supported sample rate to 16 kHz mono float32."""
    if sr <= 0:
        raise ValueError(f"Invalid audio sample rate: {sr}")

    x = np.asarray(audio, dtype=np.float32)

    if x.ndim == 2:
        if x.shape[1] == 0:
            raise ValueError("Audio has zero channels")
        x = x.mean(axis=1)
    elif x.ndim != 1:
        raise ValueError(f"Expected mono or frame/channel audio, got shape {x.shape}")

    if x.size == 0:
        return np.zeros(0, dtype=np.float32)

    x = np.nan_to_num(x, copy=False)

    g = math.gcd(16000, sr)
    if sr != 16000:
        x = resample_poly(x, 16000 // g, sr // g)

    return np.asarray(x, dtype=np.float32)


class _DaveDrops(logging.Filter):
    """Counts py-cord's "DAVE: Decryption failed" (it drops those frames and fills them with near-silence),
    which it only logs at DEBUG. Attached at DEBUG with the records swallowed, so nothing floods the logs."""

    def __init__(self):
        super().__init__()
        self.n = 0

    def filter(self, record: logging.LogRecord) -> bool:
        if "DAVE: Decryption failed" in str(record.msg):  # the raw template: no per-packet formatting
            self.n += 1
        return False

    def take(self) -> int:
        n, self.n = self.n, 0
        return n


DAVE_DROPS = _DaveDrops()
_reader_log = logging.getLogger("discord.voice.receive.reader")
_reader_log.setLevel(logging.DEBUG)
_reader_log.addFilter(DAVE_DROPS)


class CallSink(Sink):
    """Pass decoded speaker PCM from py-cord's receive thread to the bot."""

    __sink_listeners__ = []

    def __init__(self, on_pcm):
        super().__init__()
        self.on_pcm = on_pcm

    def is_opus(self) -> bool:
        return False

    def walk_children(self, with_self: bool = False):
        return [self] if with_self else []

    def write(self, data, user):
        pcm = getattr(data, "pcm", None)
        if user is None or not pcm:
            return

        logger.debug(
            "Discord RX: user_id={} pcm_bytes={}",
            _user_id(user),
            len(pcm),
        )

        try:
            self.on_pcm(user, pcm)
        except Exception:
            logger.exception(
                "Discord receive callback failed: user_id={}",
                _user_id(user),
            )

    def cleanup(self):
        pass


class QueueSource(discord.AudioSource):
    """Stream synthesized PCM to Discord while keeping the 20 ms audio clock steady."""

    def __init__(self):
        self.q: queue.Queue[bytes | None] = queue.Queue()
        self.buf = b""
        self.ended = False

    def put(self, pcm: bytes) -> None:
        if pcm:
            self.q.put(pcm)

    def end(self) -> None:
        self.q.put(None)

    def read(self) -> bytes:
        while len(self.buf) < FRAME and not self.ended:
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break

            if item is None:
                self.ended = True
            else:
                self.buf += item

        if len(self.buf) >= FRAME or (self.ended and self.buf):
            out, self.buf = self.buf[:FRAME], self.buf[FRAME:]
            return out.ljust(FRAME, b"\0")

        return b"" if self.ended else SILENCE

    def is_opus(self) -> bool:
        return False


class DiscordBot:
    away = False  # away mode (set_away); a class default, so a bot built without __init__ (tests) has it
    def __init__(self, core: Core, token: str):
        self.core, self.token = core, token

        intents = discord.Intents.default()
        intents.message_content = True
        self.bot = discord.Bot(intents=intents)

        self.vc: discord.VoiceClient | None = None
        self._voice_lock = asyncio.Lock()
        self.status = "starting"
        self.calling = ""  # call_owner: what to say when the owner picks up (joins the channel)

        # speaker ID -> [user/member/object, PCM chunks, last-packet time, start time]
        self.speech: dict[int, list] = {}
        self.lock = threading.Lock()
        self.reply_lock = asyncio.Lock()

        # A follow-up session is scoped to one speaker. Its timestamp is the audio
        # turn's monotonic end time, not the time ASR or TTS happened to finish.
        self.follow: tuple[int, float] = (0, 0.0)
        self._greeted: dict[int, float] = {}  # user id -> when she last said hello to them in a call
        self.away = False  # the owner asked to be marked away: newcomers are told, callers' words are passed on
        self._away_told: dict = {}  # user id -> when they were last told the owner is away
        self._spoke_at, self._turns_since_spoke = -1e9, 0  # when her last reply ended; human turns since
        self._barged = False  # set by barge-in (_turns) while she speaks; _speak stops and closes the reply

        # Last detected end time per speaker. Used to identify fast exchanges even
        # when a speaker's previous audio buffer has already been finalized.
        self._last_speaker_end: dict[int, float] = {}

        # A short-lived group-conversation state. While active, ambiguous turns are
        # not sent to the persona unless explicitly addressed.
        self._group_conversation_until = 0.0

        self.inbox: collections.deque[dict] = collections.deque(maxlen=200)  # discord_inbox (catch-up)
        self._register()

    @property
    def cfg(self):
        return self.core.cfg.discord

    @property
    def group_exchange_gap_s(self) -> float:
        value = getattr(
            self.cfg,
            "group_exchange_gap_s",
            DEFAULT_GROUP_EXCHANGE_GAP_S,
        )
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return DEFAULT_GROUP_EXCHANGE_GAP_S

    @property
    def group_conversation_hold_s(self) -> float:
        value = getattr(
            self.cfg,
            "group_conversation_hold_s",
            DEFAULT_GROUP_CONVERSATION_HOLD_S,
        )
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return DEFAULT_GROUP_CONVERSATION_HOLD_S

    def info(self) -> dict:
        vc = self.vc
        return {
            "status": self.status,
            "user": str(self.bot.user or ""),
            "voice": vc.channel.name if vc and vc.is_connected() else None,
        }

    async def run(self) -> None:
        try:
            await self.bot.start(self.token)
            self.status = "stopped"
            return
        except discord.LoginFailure:
            self.status = "error: DISCORD_BOT_TOKEN was rejected"
        except discord.PrivilegedIntentsRequired:
            self.status = (
                "error: enable Message Content Intent (developer portal → Bot)"
            )
        except Exception as e:
            if self.bot.is_closed():
                self.status = "stopped"
                return
            self.status = f"error: {e}"

        logger.error("Discord: {}", self.status)

    async def close(self) -> None:
        await self.leave()
        await self.bot.close()

    # --- commands and events ----------------------------------------------------------------------

    def _register(self) -> None:
        bot = self.bot
        guilds = [int(g) for g in self.cfg.guild_ids] or None

        @bot.event
        async def on_ready():
            self.status = "ready"
            await self.apply_persona(self.core.persona)
            logger.info("Discord: logged in as {}", bot.user)

        @bot.slash_command(
            name="join",
            description="Join your voice channel",
            guild_ids=guilds,
        )
        async def join(ctx: discord.ApplicationContext):
            author_voice = getattr(ctx.author, "voice", None)
            channel = getattr(author_voice, "channel", None) or self.owner_call()

            if not channel:
                return await ctx.respond(
                    "Join a voice channel first, then ask again.",
                    ephemeral=True,
                )

            await ctx.defer()
            await self.join(channel)

            owner = f"<@{self.cfg.owner_id}> " if self.cfg.owner_id else ""
            await ctx.followup.send(
                f"{owner}In {channel.name}. Say {self.core.persona.name}'s name to talk to me."
            )

        @bot.slash_command(
            name="leave",
            description="Leave the voice channel",
            guild_ids=guilds,
        )
        async def leave(ctx: discord.ApplicationContext):
            await self.leave()
            await ctx.respond("Left the call.")

        @bot.event
        async def on_voice_state_update(member, before, after):
            vc = self.vc
            if vc is None or not vc.is_connected():
                return

            if member.id == getattr(bot.user, "id", None):
                if after.channel is None:
                    await self.leave()
                return

            if self.calling and str(member.id) == self.cfg.owner_id and after.channel == vc.channel \
                    and before.channel != vc.channel:  # they picked up: why it called, instead of a hello
                reason, self.calling = self.calling, ""
                self._greeted[member.id] = time.monotonic()
                asyncio.create_task(self._say_now(reason))
                return

            if self.newcomer(member, before, after):
                asyncio.create_task(self._greet_newcomer(member))
                return

            if before.channel != vc.channel:
                return

            if after.channel == vc.channel:
                return

            await asyncio.sleep(0.5)

            if self.vc is not vc or not vc.is_connected():
                return

            if not any(not m.bot for m in vc.channel.members):
                logger.info(
                    "Discord: no human members remain in {}",
                    vc.channel.name,
                )
                await self.leave()

        @bot.event
        async def on_message(m: discord.Message):
            if m.author.bot:
                return
            self._note_inbox(m)

            if m.guild is None:
                if str(m.author.id) != str(self.cfg.owner_id):
                    return
            elif bot.user not in m.mentions or (
                self.cfg.guild_ids
                and str(m.guild.id) not in [str(g) for g in self.cfg.guild_ids]
            ):
                return

            async with m.channel.typing():
                try:
                    await self._answer(m)
                except Exception:
                    logger.exception("Discord message {}", m.id)
                    await m.reply(SORRY)

    def in_call(self) -> bool:
        return bool(self.vc and self.vc.is_connected())

    async def say_in_call(self, text: str) -> None:
        """notify while the bot is in a call with the owner: said there, never over anyone (_speak waits)."""
        async def one():
            yield text

        async with self.reply_lock:
            if self.in_call():
                await self._speak(one(), self._lang(text))

    async def call_owner(self, reason: str, wait_s: float = 180) -> str:
        """Jarvis reaching out by voice: bots can't ring a Discord user, so it joins a voice channel, DMs the user a
        link to it ("calling you"), and says `reason` the moment they join; gone after `wait_s` unanswered."""
        if self.status != "ready" or not self.cfg.owner_id:
            return "Discord isn't connected, or discord.owner_id isn't set."
        channel = self.owner_call()
        if channel:  # already in a call: just go there and say it
            await asyncio.shield(self.join(channel))
            await self._say_now(reason)
            return f"Joined {channel.name}, where they are, and said it."
        channel = self._call_channel()
        if not channel:
            return "No voice channel I can join in a server we share (set discord.call_channel)."
        await asyncio.shield(self.join(channel))
        self.calling = reason
        name = self.core.persona.name
        await self.dm_owner(f"📞 {name} is calling you: {reason}\nJoin: {channel.jump_url}")
        note = f"📞 {name} is calling you on Discord: {reason}\n{channel.jump_url}"
        ub = getattr(self.core, "userbot", None)
        if not (ub and await ub.send_owner(note)) and self.core.telegram and self.core.telegram.ready():
            await self.core.telegram.send_owner(note)
        logger.info("Discord: calling the owner in {} ({})", channel.name, reason[:80])

        async def give_up():
            await asyncio.sleep(wait_s)
            if self.calling == reason:  # never answered
                self.calling = ""
                logger.info("Discord: the call wasn't answered; leaving {}", channel.name)
                if self.vc and not self.owner_call():
                    await self.leave()
        asyncio.create_task(give_up())
        return f"Calling them: waiting in {channel.name} on {channel.guild.name}, and sent them the link."

    def _call_channel(self):
        """discord.call_channel, else the first voice channel it may join in a server the owner is in."""
        if self.cfg.call_channel:
            ch = self.bot.get_channel(int(self.cfg.call_channel)) if self.cfg.call_channel.isdigit() else None
            if ch:
                return ch
        owner = int(self.cfg.owner_id)
        for g in self.bot.guilds:
            if g.get_member(owner) is None:
                continue
            for ch in g.voice_channels:
                if ch.permissions_for(g.me).connect:
                    return ch
        return None

    async def _say_now(self, text: str) -> None:
        from ah.voice.session import _default_language

        async def one():
            yield text
        async with self.reply_lock:
            if self.vc and self.vc.is_connected():
                await self._speak(one(), _default_language(self.core.cfg))

    async def dm_owner(self, text: str) -> bool:
        """notify when the owner is away and Telegram isn't set up: a Discord DM."""
        if not self.cfg.owner_id or self.status != "ready":
            return False
        user = await self.bot.fetch_user(int(self.cfg.owner_id))
        for i in range(0, len(text), 1990):
            await user.send(text[i:i + 1990])
        return True

    async def apply_persona(self, persona) -> None:
        """The bot's server nickname follows the active persona. The global username can't: Discord allows about
        two username changes an hour. Needs the Change Nickname permission (granted to @everyone by default).
        So does its picture, from data/personas/<id>/avatar.png (or .jpg): per server where Discord allows it
        (Modify Current Member), else the bot's global avatar. Sent only when the image changes."""
        for g in self.bot.guilds:
            if g.me and g.me.nick != persona.name:
                try:
                    await g.me.edit(nick=persona.name)
                except discord.HTTPException as e:
                    logger.warning("Discord: can't set my nickname in {}: {}", g.name, e)
        await self._apply_avatar(persona)

    async def _apply_avatar(self, persona) -> None:
        import base64
        import hashlib

        from ah.persona import avatar_of

        img = avatar_of(persona.id)
        if not img:
            return
        data = img.read_bytes()
        stamp = DATA / "discord_avatar"  # the last image sent: avatars are rate-limited (a few changes an hour)
        digest = hashlib.sha256(data).hexdigest()
        if stamp.exists() and stamp.read_text() == digest:
            return
        uri = f"data:image/{'png' if img.suffix == '.png' else 'jpeg'};base64,{base64.b64encode(data).decode()}"
        try:
            for g in self.bot.guilds:
                await self.bot.http.request(discord.http.Route("PATCH", "/guilds/{guild_id}/members/@me",
                                                               guild_id=g.id), json={"avatar": uri})
        except discord.HTTPException as e:
            logger.info("Discord: per-server avatar refused ({}); setting the global one", e)
            try:
                await self.bot.user.edit(avatar=data)
            except discord.HTTPException as e2:
                logger.warning("Discord: can't change my avatar now ({}); retried at the next persona switch", e2)
                return
        stamp.write_text(digest)
        logger.info("Discord: avatar is now {}", img.name)

    def _note_inbox(self, m: discord.Message) -> None:
        """discord-catchup skill: messages that mention the owner or the bot, and DMs from the owner, kept in
        memory (not on disk) for the discord_inbox tool. # ponytail: since ah-core started, last 200."""
        owner = str(self.cfg.owner_id or "")
        mentions_owner = owner and any(str(u.id) == owner for u in m.mentions)
        if m.guild is None or mentions_owner or (self.bot.user and self.bot.user in m.mentions):
            where = f"{m.guild.name} #{getattr(m.channel, 'name', '?')}" if m.guild else "DM"
            if mentions_owner and str(m.author.id) != owner:  # someone reached out to them: relationship cadence
                with contextlib.suppress(Exception):  # never in the way of the message itself
                    from ah.agent import graph
                    graph.touch(self.core.agent.db, _user_name(m.author), "discord")
            self.inbox.append({"ts": m.created_at.timestamp(), "where": where, "from": _user_name(m.author),
                               "text": m.clean_content[:500], "link": m.jump_url})

    def inbox_tool(self):
        """The discord_inbox tool (read, owner channels)."""
        from pydantic import BaseModel, Field

        from ah.agent.tools import Tool

        class Since(BaseModel):
            hours: float = Field(24, description="How far back")

        async def inbox(hours: float) -> str:
            cutoff = time.time() - hours * 3600
            items = [i for i in self.inbox if i["ts"] >= cutoff]
            return "\n".join(f"[{time.strftime('%a %H:%M', time.localtime(i['ts']))}] {i['where']} · {i['from']}: "
                             f"{i['text']}" for i in items) or "Nothing mentioned you or me in that time."

        return Tool("discord_inbox", "Recent Discord messages that mention the user or you, and DMs.", inbox, Since)

    async def find_member(self, query: str):
        """Someone on a shared server by name, as the user would say it ("ana", "Big Boss"): people in voice
        channels first, then members already known, then Discord's by-name member search. None if no good match."""
        q = " ".join(query.lower().split())
        seen = {}
        for g in self.bot.guilds:
            for vc in g.voice_channels:
                seen.update({m.id: m for m in vc.members if not m.bot})
            seen.update({m.id: m for m in g.members if not m.bot})
        def score(m):
            names = {spoken_name(m).lower(), str(m.name).lower(), str(getattr(m, "global_name", "") or "").lower(),
                     str(getattr(m, "display_name", "") or "").lower()}
            return max(difflib.SequenceMatcher(None, q, n).ratio() + (0.3 if q and q in n else 0) for n in names if n)
        best = max(seen.values(), key=score, default=None)
        if best and score(best) >= 0.75:
            return best
        for g in self.bot.guilds:  # not cached: ask Discord (a name prefix needs no privileged intent)
            try:
                found = [m for m in await g.query_members(query=query.split()[0], limit=5) if not m.bot]
            except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                continue
            if found:
                return max(found, key=score)
        return None

    def message_tool(self):
        """discord_message: the user asks her (from Telegram, the desk, chat) to greet or tell someone something
        on Discord, out loud in their voice call or as a DM. Outbound: it speaks for the user, so it asks first."""
        from typing import Literal

        from pydantic import BaseModel, Field

        from ah.agent.tools import Tool

        class Msg(BaseModel):
            to: str = Field(description="Who, as the user named them")
            text: str = Field(description="Exactly what to say or send, in your own voice, complete on its own")
            how: Literal["voice", "message"] = Field(description="voice: say it in the Discord voice call they're "
                                                                 "in; message: send them a direct message")

        async def send(to: str, text: str, how: str) -> tuple[bool, str]:
            if self.status != "ready":
                return False, "Discord isn't connected."
            m = await self.find_member(to)
            if not m:
                return False, f"I can't find anyone called {to!r} on the servers I'm in."
            who = spoken_name(m)
            if how == "message":
                try:
                    await m.send(text[:1990])
                except discord.HTTPException as e:
                    return False, f"Couldn't message {who}: {e.text or e} (they may not accept DMs from me)."
                return True, f"Sent {who} a direct message."
            voice = getattr(m, "voice", None)
            if not (voice and voice.channel):
                return False, f"{who} isn't in a voice call. Send it as a message instead?"
            if not (self.in_call() and self.vc.channel == voice.channel):
                await asyncio.shield(self.join(voice.channel))
            await self.say_in_call(text)
            return True, f"Said it out loud to {who} in {voice.channel.name}."

        return Tool("discord_message", "Greet or tell someone something on Discord for the user: out loud in the "
                    "voice call they're in (joining it if needed), or as a direct message.", send, Msg,
                    risk="outbound", timeout_s=90, summary=lambda a: f"{'say' if a.get('how') == 'voice' else 'send'} to "
                    f"{a.get('to')} on Discord: \"{a.get('text')}\"")

    # --- what's worth recognising in full -----------------------------------------------------------------
    def whole_needed(self, uid, started_at: float | None) -> bool:
        """Recognise all of it: the owner; anyone while the owner is away (their name can come anywhere); the
        person she's in a follow-up with; anyone right after she spoke (an answer needs no name)."""
        t = started_at if started_at is not None else time.monotonic()
        last_uid, last_at = self.follow
        return (str(uid) == str(self.cfg.owner_id) or self.away
                or (uid == last_uid and t - last_at < float(self.cfg.followup_s))
                or t - self._spoke_at < float(self.cfg.reply_window_s))

    def names_her(self, text: str) -> bool:
        """Her name, the way the gate below recognises it (anywhere as address, or a first word that sounds like it)."""
        from ah.voice import addressing as addr

        p = getattr(self.core.agent, "persona", None) or self.core.persona
        name, aliases = p.name, getattr(p, "name_aliases", None) or []
        return bool(addr.vocative(text, name, aliases) or addr.loose_address(text, name, aliases))

    # --- away mode ------------------------------------------------------------------------------------
    def owner_names(self) -> set[str]:
        """What people call the owner: the name in Settings ("Felipe") and every Discord name they have here (handle,
        global name, server nickname, and the handle as said out loud)."""
        names = {self.core.cfg.general.user_name or ""}
        oid = str(self.cfg.owner_id or "")
        guild = self.vc.channel.guild if self.in_call() else None
        m = guild.get_member(int(oid)) if guild and oid.isdigit() else None
        if m:
            names |= {m.name, getattr(m, "global_name", None) or "", m.display_name, spoken_name(m)}
        return {n.strip() for n in names if n and n.strip()}

    def set_away(self, on: bool) -> str:
        self.away, self._away_told = on, {}
        if agent := getattr(self.core, "agent", None):  # however it was switched, "I'm back" at the desk matches
            agent.discord_away = on
        logger.info("Discord: owner marked {}", "away" if on else "back")
        user = self.core.cfg.general.user_name or "your user"
        return (f"Marked {user} away: anyone who joins hears it, and if someone calls for them I'll say so and "
                f"pass the message on." if on else f"{user} is marked back.")

    async def tell_away(self, uid, who: str, said: str) -> bool:
        """Someone in the call asked for the owner while they're away: say so (once per person per 2 min) and pass
        their words on to the owner wherever they are."""
        now = time.monotonic()
        if now - self._away_told.get(uid, -1e9) < AWAY_TELL_AGAIN_S:
            return False
        self._away_told[uid] = now
        user = self.core.cfg.general.user_name or "They"
        logger.info("Discord: {} called for the owner while away; telling them and passing it on", who)
        await self.say_in_call(f"{user} is away right now, {who}. I'll let them know you called.")
        chan = self.vc.channel.name if self.in_call() else "Discord"
        await self.core.notify(f"{who} called for you in the Discord call #{chan}: \"{said[:200]}\"", "normal")
        return True

    def away_tool(self):
        """The discord_away tool (write, owner channels)."""
        from pydantic import BaseModel, Field

        from ah.agent.tools import Tool

        class Away(BaseModel):
            away: bool = Field(description="True: mark the user away in Discord calls; false: they're back")

        async def discord_away(away: bool) -> tuple[bool, str]:
            out = self.set_away(away)
            if away and not self.in_call():
                out += " (You're not in a call yet: join one with discord_join_call for it to matter.)"
            return True, out

        return Tool("discord_away", "Mark the user away (or back) in Discord voice calls: while away, you tell anyone "
                    "who joins, and when someone calls for them by name you say they're away and pass the message on.",
                    discord_away, Away, risk="write")

    def roster(self) -> list[str]:
        """Who is in the call with her, by spoken name (owner marked), bots left out."""
        if not self.in_call():
            return []
        return [self.who(m, spoken=True) for m in self.vc.channel.members if not m.bot]

    def who(self, user, spoken: bool = False) -> str:
        """Label the speaker for the model by their handle, made speakable (she says it back)."""
        name = spoken_name(user)
        uid = _user_id(user)

        if uid is None or str(uid) != str(self.cfg.owner_id):
            return name

        return f"{name} (your user)" if spoken else f"{name} (<@{uid}>, your user)"

    def tools(self) -> dict:
        """Agent tools for joining/leaving the owner's Discord call."""

        async def join(**_):
            channel = self.owner_call()
            if not channel:
                return (
                    False,
                    "The user isn't in any Discord voice channel I can see. Ask them to join one first.",
                )

            await asyncio.shield(self.join(channel))
            return True, (
                f"Joined the Discord call {channel.name} on {channel.guild.name}. "
                "From now on you hear the user there."
            )

        async def leave(**_):
            if not self.vc:
                return False, "Not in a Discord call."

            await self.leave()
            return True, "Left the Discord voice call; back at the desk mic."

        def schema(name: str, desc: str) -> dict:
            return {
                "type": "function",
                "function": {
                    "name": name,
                    "description": desc,
                    "parameters": {
                        "type": "object",
                        "properties": {},
                    },
                },
            }

        return {
            "discord_join_call": (
                schema(
                    "discord_join_call",
                    "Join the Discord voice channel the user is in now.",
                ),
                join,
            ),
            "discord_leave_call": (
                schema(
                    "discord_leave_call",
                    "Leave the Discord voice call.",
                ),
                leave,
            ),
        }

    def owner_call(self):
        """Find the voice channel the owner is in, in a shared server."""
        owner_id = self.cfg.owner_id
        if not owner_id:
            return None

        try:
            numeric_owner_id = int(owner_id)
        except (TypeError, ValueError):
            return None

        for guild in self.bot.guilds:
            voice_state = guild._voice_state_for(numeric_owner_id)
            if voice_state and voice_state.channel:
                return voice_state.channel

        return None

    # --- text -------------------------------------------------------------------------------------

    async def _answer(self, m: discord.Message) -> None:
        text = re.sub(rf"<@!?{self.bot.user.id}>", "", m.content).strip()

        for attachment in m.attachments:
            if (attachment.content_type or "").startswith("audio/"):
                transcript = await self.transcribe_file(await attachment.read())
                text = f"{text}\n(voice message) {transcript}".strip()
            elif str(m.author.id) == str(self.cfg.owner_id):  # files from others in a server are never kept
                from ah.agent import documents

                if not documents.too_big(attachment.size):
                    data = await attachment.read()
                    note = await documents.keep(self.core, attachment.filename, data)
                    text = f"{text}\n{note}".strip()

        if not text:
            return

        user_text = f"{self.who(m.author)}: {text}"
        summary = bool(SUMMARY.search(text))

        if summary:
            history = [x async for x in m.channel.history(limit=50, before=m)]
            log = "\n".join(
                f"{self.who(x.author)}: {x.clean_content}"
                for x in reversed(history)
                if x.clean_content
            )
            user_text += (
                "\n\nThe conversation in this channel so far, oldest first:\n"
                f"{log[-6000:]}"
            )

        reply = (
            await self._ask(
                day_key(f"discord:{m.channel.id}"),  # AG-13: rolls over daily at 04:00
                user_text,
                "discord",
            )
            or SORRY
        )

        extra = {}
        if summary and self.core.voice:
            extra["file"] = discord.File(
                await self.voice_note(reply),
                "summary.ogg",
            )

        parts = [reply[i : i + 1990] for i in range(0, len(reply), 1990)]

        for i, part in enumerate(parts):
            last = extra if i == len(parts) - 1 else {}
            if i == 0:
                await m.reply(part, **last)
            else:
                await m.channel.send(part, **last)

    async def _ask(self, session: str, text: str, channel: str) -> str:
        out = []

        async with contextlib.aclosing(self.core.agent.run(session, text, channel)) as events:
            async for ev in events:
                if ev.type == "text_delta":
                    out.append(ev.text)
                elif ev.type == "error":
                    return SORRY

        return self.without_name(TAG.sub("", "".join(out)).strip())

    def without_name(self, text: str) -> str:
        """Drops a leading "Ayre:" / "**Ayre:**" label: user lines reach the model as "Name: text" and it copies
        the format for its own reply."""
        p = self.core.persona
        names = "|".join(re.escape(n) for n in (p.name, *p.name_aliases) if n)
        return re.sub(rf"^\W{{0,3}}(?:{names})\W{{0,3}}\s*:\**\s*", "", text, count=1, flags=re.I) if names else text

    async def transcribe_file(self, data: bytes) -> str:
        if not self.core.voice:
            return "(couldn't listen to it: voice is off in ah-core)"

        try:
            audio, sr = sf.read(
                io.BytesIO(data),
                dtype="float32",
            )
            audio_16k = to_asr(audio, sr)
        except Exception:
            logger.exception("Discord audio attachment could not be decoded")
            return "(an audio file in a format I can't read)"

        if audio_16k.size == 0:
            return "(nothing audible)"

        try:
            hyp = await asyncio.to_thread(self.core.voice.asr.transcribe, audio_16k, True)  # any language
            return getattr(hyp, "text", None) or "(nothing audible)"
        except Exception:
            logger.exception("Discord audio attachment ASR failed")
            return "(couldn't transcribe the audio)"

    def _lang(self, text: str) -> str:
        """Call replies and voice notes speak the output language only (general.reply_language)."""
        return self.core.cfg.general.reply_language

    async def voice_note(self, text: str) -> io.BytesIO:
        """Synthesize the reply in the persona's voice as Ogg Opus."""
        lang = self._lang(text)
        engine = self.core.voice.engines.engine_for(lang)
        chunker = ClauseChunker.sentences()
        audio = []

        sentences = [
            *chunker.push(re.sub(r"[\*_\`#>~|]", "", text)),
            *chunker.flush(),
        ]

        for sentence in sentences:
            audio.extend(
                [
                    chunk
                    async for chunk in engine.stream(normalize(sentence, lang), lang)
                ]
            )

        buf = io.BytesIO()
        combined = np.concatenate(audio) if audio else np.zeros(0, dtype=np.float32)

        sf.write(
            buf,
            combined,
            engine.sample_rate,
            format="OGG",
            subtype="OPUS",
        )
        buf.seek(0)
        return buf

    # --- voice -------------------------------------------------------------------------------------

    async def join(self, channel) -> None:
        async with self._voice_lock:
            if self.vc and self.vc.is_connected():
                if self.vc.channel != channel:
                    await self.vc.move_to(channel)
                    # The existing receiver and turn task remain attached to this voice client.
                else:
                    return
            else:
                self.vc = await channel.connect()

                vc = self.vc
                connection = getattr(vc, "_connection", None)
                dave_session = getattr(connection, "dave_session", None)

                logger.info(
                    "Discord voice diagnostics: pycord={} dave_connection={} "
                    "dave_session={} dave_ready={}",
                    discord.__version__,
                    getattr(vc, "is_dave_connection", lambda: False)(),
                    dave_session is not None,
                    getattr(dave_session, "ready", False),
                )

                sink = CallSink(self._on_pcm)
                sink.vc = vc

                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", RuntimeWarning)
                    vc.start_recording(sink)

                asyncio.create_task(self._turns(vc))

            if self.core.voice:
                self.core.voice.set_mic(discord=True)

                if self.cfg.greet_on_join:
                    asyncio.create_task(self._greet(channel))

            logger.info("Discord: joined {}", channel.name)
            from ah import flow  # the Flow view and the console's ring light the Discord voice rows: connected
            flow.emit("ch:discord_voice", "agent", f"joined #{channel.name}")
            flow.emit("agent", "out:discord_voice", f"in #{channel.name}")

    async def leave(self) -> None:
        async with self._voice_lock:
            vc, self.vc = self.vc, None

            if vc:
                try:
                    if vc.is_recording():
                        vc.stop_recording()
                except discord.sinks.errors.RecordingException:
                    logger.debug("Discord recording was already stopped")
                except Exception:
                    logger.exception("Failed to stop Discord recording")

                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", RuntimeWarning)
                        await vc.disconnect(force=True)
                except Exception:
                    logger.exception("Failed to disconnect Discord voice client")

                logger.info("Discord: left the call")
                from ah import flow
                flow.emit("ch:discord_voice", "agent", "left the call")

            with self.lock:
                self.speech.clear()
                self._last_speaker_end.clear()
                self._group_conversation_until = 0.0
                self.follow = (0, 0.0)

            if self.core.voice:
                self.core.voice.set_mic(discord=False)

    def _activate_group_conversation(self, now: float, reason: str) -> None:
        """Extend the group-chat suppression window. Caller must hold self.lock."""
        until = now + self.group_conversation_hold_s
        if until > self._group_conversation_until:
            self._group_conversation_until = until
            logger.info(
                "Discord group conversation detected: reason={} hold={:.1f}s",
                reason,
                self.group_conversation_hold_s,
            )

    def _group_active(self) -> bool:
        """Whether recent speech timing suggests a conversation among call participants."""
        with self.lock:
            return time.monotonic() < self._group_conversation_until

    def _on_pcm(self, user, pcm: bytes) -> None:
        """Called by py-cord's receive thread. Never assume user is a Member."""
        if user is None or not pcm:
            return

        uid = _user_id(user)
        if uid is None:
            logger.debug("Discord RX ignored: speaker has no usable ID")
            return

        now = time.monotonic()

        with self.lock:
            entry = self.speech.get(uid)

            if entry is None:
                if len(self.speech) >= self.cfg.max_speakers:
                    logger.warning(
                        "Discord RX ignored: max_speakers={} reached",
                        self.cfg.max_speakers,
                    )
                    return

                # A newly speaking user starts a new speech interval. Compare it
                # with other active buffers and recently finalized speaker turns.
                rapid_exchange = False
                exchange_gap = self.group_exchange_gap_s
                try:
                    silence_gap = max(0.0, float(self.cfg.end_of_speech_ms) / 1000.0)
                except (TypeError, ValueError):
                    silence_gap = 0.0

                for other_uid, other in self.speech.items():
                    if other_uid == uid:
                        continue

                    other_last = other[2]
                    if 0.0 <= now - other_last <= exchange_gap + silence_gap:
                        rapid_exchange = True
                        break

                if not rapid_exchange:
                    for other_uid, other_end in list(self._last_speaker_end.items()):
                        if other_uid == uid:
                            continue

                        gap = now - other_end
                        if 0.0 <= gap <= exchange_gap:
                            rapid_exchange = True
                            break

                if rapid_exchange:
                    self._activate_group_conversation(
                        now,
                        "different speakers exchanged speech quickly",
                    )

                entry = [user, [], now, now]
                self.speech[uid] = entry

                logger.info(
                    "Discord speech started: user={} id={} group_conversation={}",
                    _user_name(user),
                    uid,
                    now < self._group_conversation_until,
                )
            else:
                # Prefer a resolved Discord user object over a placeholder object.
                old_user = entry[0]
                old_has_name = bool(
                    getattr(old_user, "name", None)
                    or getattr(old_user, "display_name", None)
                )
                new_has_name = bool(
                    getattr(user, "name", None) or getattr(user, "display_name", None)
                )
                if new_has_name and not old_has_name:
                    entry[0] = user

            entry[1].append(pcm)
            entry[2] = now

    def _someone_talking(self) -> bool:
        with self.lock:
            now = time.monotonic()
            return any(now - entry[2] < 0.3 for entry in self.speech.values())

    def barge_in_by(self, now: float) -> str | None:
        """While she speaks: the person she's answering, or her owner, talking over her for at least
        bargein.min_speech_ms and still going. Others in the call don't stop her; neither does a short "mm"."""
        need = self.core.cfg.bargein.min_speech_ms / 1000
        allowed = {str(self.cfg.owner_id), str(self.follow[0])}
        with self.lock:
            # An entry is [user, chunks, last packet, started at]. These two were read swapped, so "talking for
            # long enough" was always negative and barge-in never fired in a call (2026-10-27).
            for uid, (user, _, last, start) in self.speech.items():
                if str(uid) in allowed and last - start >= need and now - last < 0.3:
                    return _user_name(user)
        return None

    async def _turns(self, vc) -> None:
        """Finalize independent speaker buffers after end-of-speech silence."""
        while self.vc is vc and vc.is_connected():
            await asyncio.sleep(0.1)
            if vc.is_playing() and not self._barged and (who := self.barge_in_by(time.monotonic())):
                logger.info("Discord barge-in: {} talked over the reply; stopped speaking", who)
                self._barged = True  # _speak stops feeding audio and closes the reply
                stop_playing(vc)

            try:
                gap = max(0.0, float(self.cfg.end_of_speech_ms) / 1000.0)
            except (TypeError, ValueError):
                gap = 0.5

            now = time.monotonic()

            with self.lock:
                done = []

                for uid, entry in list(self.speech.items()):
                    if now - entry[2] > gap:
                        self.speech.pop(uid, None)
                        user, chunks, last_packet, started_at = entry
                        ended_at = last_packet
                        self._last_speaker_end[uid] = ended_at

                        # Avoid keeping an unbounded record of old speakers.
                        try:
                            followup_window = max(0.0, float(self.cfg.followup_s))
                        except (TypeError, ValueError):
                            followup_window = 20.0

                        cutoff = now - max(
                            followup_window * 2,
                            self.group_conversation_hold_s * 3,
                            15.0,
                        )
                        self._last_speaker_end = {
                            speaker_id: end_time
                            for speaker_id, end_time in self._last_speaker_end.items()
                            if end_time >= cutoff
                        }

                        done.append(
                            (
                                user,
                                chunks,
                                started_at,
                                ended_at,
                                now < self._group_conversation_until,
                            )
                        )

            # Process turns in their start-time order when several finish together.
            done.sort(key=lambda item: item[2])

            for user, chunks, started_at, ended_at, group_at_finalize in done:
                if not chunks:
                    continue

                raw = b"".join(chunks)
                if not raw:
                    continue

                logger.info(
                    "Discord speech ended: user={} chunks={} bytes={} "
                    "duration≈{:.2f}s group_conversation={} dave_dropped={}",
                    _user_name(user),
                    len(chunks),
                    len(raw),
                    len(raw) / (VOICE_SAMPLE_RATE * VOICE_BYTES_PER_FRAME),
                    group_at_finalize,
                    DAVE_DROPS.take(),  # frames py-cord couldn't decrypt since the last turn (silence in their place)
                )

                asyncio.create_task(
                    self._utterance(
                        user,
                        raw,
                        started_at=started_at,
                        ended_at=ended_at,
                        group_at_finalize=group_at_finalize,
                    )
                )

    async def _utterance(
        self,
        user,
        raw: bytes,
        *,
        started_at: float | None = None,
        ended_at: float | None = None,
        group_at_finalize: bool = False,
    ) -> None:
        """Decode received PCM, save a diagnostic WAV, transcribe, then check addressing."""
        uid = _user_id(user)

        if not raw:
            logger.debug("Discord utterance ignored: empty audio")
            return

        if len(raw) % VOICE_BYTES_PER_FRAME:
            logger.warning(
                "Discord utterance has misaligned PCM: user={} bytes={} remainder={}",
                _user_name(user),
                len(raw),
                len(raw) % VOICE_BYTES_PER_FRAME,
            )
            raw = raw[: len(raw) - (len(raw) % VOICE_BYTES_PER_FRAME)]

        if not raw:
            return

        try:
            pcm = (
                np.frombuffer(raw, dtype="<i2")
                .reshape(-1, VOICE_CHANNELS)
                .astype(np.float32)
                / 32768.0
            )

            if pcm.size == 0:
                logger.debug("Discord utterance ignored: no decoded samples")
                return

            rms = float(np.sqrt(np.mean(np.square(pcm))))
            peak = float(np.max(np.abs(pcm)))
            duration = len(pcm) / VOICE_SAMPLE_RATE

            logger.info(
                "Discord PCM quality: user={} frames={} channels=2 "
                "duration≈{:.2f}s rms={:.5f} peak={:.5f} silent={}",
                _user_name(user),
                len(pcm),
                duration,
                rms,
                peak,
                peak < 0.005,
            )

            if duration < MIN_UTTERANCE_SECONDS:
                logger.debug(
                    "Discord speech ignored: too short, user={} duration≈{:.2f}s",
                    _user_name(user),
                    duration,
                )
                return

            if not self.core.voice:
                logger.warning(
                    "Discord speech received but voice/ASR is disabled: user={}",
                    _user_name(user),
                )
                return
            if getattr(self.core, "unloaded_for", ""):  # game unload mode: no ASR until the game ends
                logger.debug("Discord speech ignored: models unloaded, user={}", _user_name(user))
                return

            # Everyone in the call is recorded here, friends included: only with privacy.store_audio on (12.2),
            # and never into the repository.
            if self.core.cfg.privacy.store_audio:
                try:
                    out = Path(os.path.expandvars(self.core.cfg.general.data_dir)) / "debug_audio"
                    out.mkdir(parents=True, exist_ok=True)
                    sf.write(out / "discord_received.wav", pcm, VOICE_SAMPLE_RATE, subtype="PCM_16")
                except Exception:
                    logger.exception("Failed to save Discord diagnostic WAV")

            audio_16k = to_asr(pcm, VOICE_SAMPLE_RATE)
            asr_rms = (
                float(np.sqrt(np.mean(np.square(audio_16k)))) if audio_16k.size else 0.0
            )
            asr_peak = float(np.max(np.abs(audio_16k))) if audio_16k.size else 0.0

            logger.info(
                "Discord ASR input: user={} samples={} sample_rate=16000 "
                "channels=1 duration≈{:.2f}s rms={:.5f} peak={:.5f} dtype={}",
                _user_name(user),
                audio_16k.size,
                audio_16k.size / 16000,
                asr_rms,
                asr_peak,
                audio_16k.dtype,
            )

            if audio_16k.size == 0:
                logger.warning("Discord ASR skipped: resampling produced empty audio")
                return

            logger.info(
                "Discord ASR starting: user={} duration≈{:.2f}s",
                _user_name(user),
                len(audio_16k) / 16000,
            )

            # Others chatting among themselves were 88% of the speech recognised (2026-10-27), on the CPU, all call
            # long. Someone not talking with her gets only the start recognised, where her name would be ("2B, …");
            # the whole of it only if the name is there.
            asr = self.core.voice.asr
            head = audio_16k[: int(16000 * NAME_WINDOW_S)]
            if self.whole_needed(uid, started_at) or len(head) == len(audio_16k):
                hyp = await asyncio.to_thread(asr.transcribe, audio_16k, True)  # any language
            else:
                hyp = await asyncio.to_thread(asr.transcribe, head, True)
                if not self.names_her(getattr(hyp, "text", "") or ""):
                    logger.info("Discord speech not for her: user={} (no name in the first {:.1f} s of {:.1f} s)",
                                _user_name(user), NAME_WINDOW_S, len(audio_16k) / 16000)
                    return
                hyp = await asyncio.to_thread(asr.transcribe, audio_16k, True)

            transcript = (getattr(hyp, "text", None) or "").strip()
            language = getattr(hyp, "language", None) or self.core.cfg.general.language

            logger.debug(  # ADDR-04: what people say is not kept unless debugging
                "Discord ASR result: user={} language={} text={!r}",
                _user_name(user),
                language,
                transcript,
            )

            if not transcript:
                logger.info(
                    "Discord speech ignored: ASR returned empty text for user={}",
                    _user_name(user),
                )
                return

            if str(uid) != str(self.cfg.owner_id):  # talked in a call together: relationship cadence (who, not what)
                with contextlib.suppress(Exception):
                    from ah.agent import graph
                    graph.touch(self.core.agent.db, _user_name(user), "discord call")
            # Away mode, in code like LEAVE: the owner switches it; anyone else saying the owner's name while away
            # is told and their words passed on, addressed to the persona or not.
            if str(uid) == str(self.cfg.owner_id):
                if (on := bool(AWAY_ON.search(transcript))) or (self.away and AWAY_OFF.search(transcript)):
                    self.set_away(on)
                    me = self.core.cfg.general.user_name or "you"
                    await self.say_in_call(f"Okay, {me}, I'll tell anyone who asks that you're away." if on
                                           else f"Welcome back, {me}.")
                    return
            elif self.away and calls_for(transcript, self.owner_names()):
                await self.tell_away(uid, spoken_name(user), transcript)
                return

            persona = self.core.persona
            now = time.monotonic()

            # Use the active agent's persona data, including all configured aliases.
            agent_persona = getattr(self.core.agent, "persona", None)
            aliases = getattr(agent_persona, "name_aliases", None)
            persona_name = getattr(agent_persona, "name", None) or getattr(
                persona, "name", "Ayre"
            )
            if aliases is None:
                aliases = getattr(persona, "name_aliases", None) or []

            # The same name matching as the desk: the name anywhere it reads as address, or the first word when
            # it sounds like the name ("Eyra, …", "Ira, …") however the accent or the recognizer bends it.
            from ah.voice import addressing as addr

            explicit = addr.vocative(transcript, persona_name, aliases) or addr.loose_address(
                transcript, persona_name, aliases)

            # Use audio timestamps rather than ASR completion time. A slow ASR call
            # should not make a natural follow-up appear too late.
            turn_started_at = started_at if started_at is not None else now
            turn_ended_at = ended_at if ended_at is not None else now

            try:
                followup_window = max(0.0, float(self.cfg.followup_s))
            except (TypeError, ValueError):
                followup_window = FOLLOWUP_WINDOW_DEFAULT_S

            with self.lock:
                previous_uid, previous_timestamp = self.follow
                elapsed_since_previous_turn = turn_started_at - previous_timestamp
                logger.info(
                    "Follow up detection. previous_uid={}, current_uid={}, previous_timestamp={} "
                    "elapsed_since_previous_turn={} followup_window={}",
                    previous_uid,
                    uid,
                    previous_timestamp,
                    elapsed_since_previous_turn,
                    followup_window,
                )
                follow = (
                    uid is not None
                    and previous_uid == uid
                    and elapsed_since_previous_turn < followup_window
                    and elapsed_since_previous_turn >= -FOLLOWUP_OVERLAP_TOLERANCE_S
                )

                group_active = group_at_finalize or now < self._group_conversation_until
                # "When to reply: Always" covers the owner here too, like a standing follow-up.
                if str(uid) == str(self.cfg.owner_id) and self.core.cfg.addressing.mode == "always":
                    follow = True
                others = [n for m in (self.vc.channel.members if self.in_call() else [])
                          if not m.bot and _user_id(m) != uid for n in {spoken_name(m), spoken_name(m).split()[0]}]
                reply_to_me = not explicit and answers_me(transcript, others, turn_started_at - self._spoke_at,
                                                          self._turns_since_spoke, self.cfg.reply_window_s)
                self._turns_since_spoke += 1

            # Group-chat suppression has priority over implicit follow-up, but not over an answer to her own last
            # reply. Explicitly addressing the persona always overrides it.
            from ah import flow  # heard, and why it was held back: visible in the Flow view (never what was said)
            if reply_to_me:
                logger.info("Discord speech answers the persona's last reply: user={}", _user_name(user))
            elif group_active and not explicit:
                flow.emit("ch:discord_voice", "gate", f"{_user_name(user)}: group talk, not addressed by name")
                logger.info(
                    "Discord speech ignored: user={} reason=group_conversation "
                    "explicit={} follow_up={} persona={!r}",
                    _user_name(user),
                    explicit,
                    follow,
                    persona_name,
                )
                return

            if not explicit and not follow and not reply_to_me:
                flow.emit("ch:discord_voice", "gate", f"{_user_name(user)}: not addressed")
                logger.info(
                    "Discord speech ignored: user={} reason=not_addressed "
                    "persona={!r} follow_up={} group_conversation={} "
                    "elapsed_since_previous_turn={:.2f}s followup_window={:.2f}s",
                    _user_name(user),
                    persona_name,
                    follow,
                    group_active,
                    elapsed_since_previous_turn,
                    followup_window,
                )
                return

            logger.info(
                "Discord speech addressed to persona: user={} explicit={} "
                "follow_up={} group_conversation={}",
                _user_name(user),
                explicit,
                follow,
                group_active,
            )

            # Refresh immediately after accepting the turn. Use the turn's audio
            # end time, not ASR completion time, so model latency does not extend or
            # consume the follow-up window unpredictably.
            if uid is not None:
                with self.lock:
                    self.follow = (uid, turn_ended_at)

            # "BT, leave the call" from her owner: the call's channel has no desk tools (guests are untrusted),
            # so this one is understood here, before the model.
            if str(uid) == str(self.cfg.owner_id) and LEAVE.search(transcript):
                logger.info("Discord: the owner asked me to leave")
                await self.say_in_call(LEAVE_LINES.get(self._lang("")[:2], "See you later."))
                await self.leave()
                return

            async with self.reply_lock:
                if self.vc and self.vc.is_connected():
                    await self._reply(
                        self.who(user, spoken=True),
                        transcript,
                        language,
                    )

        except Exception:
            logger.exception(
                "Discord voice turn failed: user={} id={}",
                _user_name(user),
                uid,
            )

    async def _reply(self, name: str, text: str, lang: str) -> None:
        vc = self.vc
        if vc is None or not vc.is_connected():
            return

        session = day_key(f"discord-voice:{vc.channel.id}")  # AG-13

        async def pieces():
            from ah.speech.tts_engine import set_emotion

            strip = TagStripper(set_emotion)  # the reply's [[emotion]] shapes her voice where the engine can
            first = True

            # aclosing: a cancelled reply must close the run, or it keeps the session lock (agent/core.py)
            # Who is in the call travels with each turn: people come and go, and the system prompt stays cached.
            here = ", ".join(self.roster())
            turn = f"(In the call: {here}.)\n{name}: {text}" if here else f"{name}: {text}"
            async with contextlib.aclosing(self.core.agent.run(session, turn, "discord_voice")) as events:
                head = ""  # the first ~24 characters wait, so a "Ayre:" label can be dropped before it's spoken
                async for ev in events:
                    if ev.type == "text_delta":
                        piece = strip.push(ev.text)
                        if first:
                            head += piece
                            if len(head) < 24:
                                continue
                            first, piece = False, self.without_name(head)
                        yield piece
                    elif ev.type == "error":
                        yield strip.flush() + SORRY

            yield (self.without_name(head) if first else "") + strip.flush()

        await self._speak(pieces(), lang)

    async def _greet(self, channel) -> None:
        """Speak the configured join greeting, or generate a persona-appropriate one."""
        from ah.voice.session import _default_language, make_greeting

        cfg = self.core.cfg
        humans = [m for m in channel.members if not m.bot]
        for m in humans:  # greeted here, so a quick reconnect doesn't get a second hello
            self.greet_due(m.id)
        people = ", ".join(spoken_name(m) for m in humans) or "nobody yet"

        text = await make_greeting(
            self.core.agent,
            cfg,
            cfg.discord.join_greeting,
            (
                f"You just joined the Discord voice call #{channel.name}; "
                f"in it: {people}. Say hi to everyone."
            ),
            ["Hi everyone, {name} here."],
            channel=channel.name,
        )

        async def one():
            yield text

        async with self.reply_lock:
            if self.vc and self.vc.is_connected():
                await self._speak(one(), _default_language(cfg))

    GREET_AGAIN_S = 600  # a dropped connection rejoining within 10 min isn't greeted twice

    def newcomer(self, member, before, after) -> bool:
        """A person (not a bot) moved into the call she's in, greetings are on, and not greeted just now.
        Mute/deafen updates keep the same channel and don't count."""
        ch = self.vc.channel if self.in_call() else None
        return bool(ch and after.channel == ch and before.channel != ch and not member.bot
                    and (self.core.cfg.discord.greet_newcomers or self.away) and self.greet_due(member.id))

    def greet_due(self, uid: int, now: float | None = None) -> bool:
        now = now or time.monotonic()
        if now - self._greeted.get(uid, -1e9) < self.GREET_AGAIN_S:
            return False
        self._greeted[uid] = now
        return True

    async def _greet_newcomer(self, member) -> None:
        """Someone joined the call she's in: a short hello by their spoken handle, never over anyone."""
        from ah.voice.session import _default_language, make_greeting

        await asyncio.sleep(1.5)  # their audio connects; a quick hop in and out is ignored
        vc = self.vc
        if not (vc and vc.is_connected() and member in vc.channel.members):
            return
        cfg, who = self.core.cfg, spoken_name(member)
        user = cfg.general.user_name or "your user"
        if self.away:  # the owner asked to be marked away: everyone who joins hears it
            self._away_told[member.id] = time.monotonic()
            text = await make_greeting(
                self.core.agent, cfg, "",
                f"{who} just joined the Discord voice call #{vc.channel.name} you're in. Greet them by that name and "
                f"tell them {user} is away right now; you'll pass on a message if they leave one. One or two sentences.",
                [f"Hi {{who}}. {user} is away right now; I'll pass on a message."], who=who, channel=vc.channel.name)
            if "away" not in text.lower():  # the model's greeting forgot the point of it
                text = f"{text.rstrip()} {user} is away right now; I'll pass on a message."
        else:
            text = await make_greeting(
                self.core.agent, cfg, cfg.discord.newcomer_greeting,
                f"{who} just joined the Discord voice call #{vc.channel.name} you're in. Greet them by that name.",
                ["Hi {who}.", "Hey {who}, welcome."], who=who, channel=vc.channel.name)
        logger.info("Discord: {} joined {}; greeting", who, vc.channel.name)

        async def one():
            yield text

        async with self.reply_lock:
            if self.vc and self.vc.is_connected():
                await self._speak(one(), _default_language(cfg))

    async def _speak(self, pieces, lang: str = "") -> None:
        """Stream synthesized speech to Discord, sentence by sentence. Always in the output language
        (general.reply_language), whatever language the person spoke: a voice cloned in English reading
        English through the Portuguese model came out with a Portuguese accent."""
        from livekit import rtc

        lang = self._lang("")
        vc = self.vc
        if vc is None or not vc.is_connected():
            return

        if not self.core.voice:
            logger.warning("Discord speech output skipped: voice is disabled")
            return

        engine = self.core.voice.engines.engine_for(lang, live=True)  # a call is waiting on the first audio
        resampler = rtc.AudioResampler(
            engine.sample_rate,
            VOICE_SAMPLE_RATE,
            num_channels=1,
        )
        src = QueueSource()
        chunker = ClauseChunker.live(self.core.cfg.tts.first_clause)

        def put(frames) -> None:
            for frame in frames:
                mono = np.frombuffer(frame.data, dtype="<i2")
                stereo = np.repeat(mono, 2).astype("<i2", copy=False)
                src.put(stereo.tobytes())

        async def speak(sentence: str) -> None:
            async for chunk in engine.stream(normalize(sentence, lang), lang):
                if self._barged:
                    return
                samples = (np.clip(np.asarray(chunk), -1.0, 1.0) * 32767).astype("<i2")

                put(resampler.push(bytearray(samples.tobytes())))

                if not vc.is_playing():
                    for _ in range(30):
                        if not self._someone_talking():
                            break
                        await asyncio.sleep(0.1)

                    if not vc.is_playing() and vc.is_connected() and not self._barged:
                        vc.play(src)

        self._barged = False
        try:
            async for piece in pieces:
                for sentence in chunker.push(piece):
                    if self._barged:
                        break
                    await speak(sentence)
                if self._barged:
                    break

            if not self._barged:
                for sentence in chunker.flush():
                    await speak(sentence)
                put(resampler.flush())
                if not vc.is_playing() and vc.is_connected():
                    vc.play(src)

        except Exception:
            logger.exception("Discord TTS playback failed")
            raise
        finally:
            src.end()
            if hasattr(pieces, "aclose"):
                await pieces.aclose()  # barged in: the reply's run ends now and releases its session

        while vc.is_connected() and vc.is_playing() and not self._barged:
            await asyncio.sleep(0.1)
        with self.lock:  # answers_me: replies are judged from the moment she stopped talking
            self._spoke_at, self._turns_since_spoke = time.monotonic(), 0
