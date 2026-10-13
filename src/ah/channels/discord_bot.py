"""Discord channel (6.20): the active persona as a Discord bot, run inside ah-core.

Text: answers when @mentioned in a server (or in a DM from the owner). Audio attachments and voice messages
are transcribed and answered. "summarize" / "resume" in a mention: a summary of the channel's recent
messages, as text plus a voice note in the persona's voice.

Voice: /join and /leave. In a call it hears everyone, transcribes each turn, answers turns addressed to
the persona, and supports same-speaker follow-ups.

Group conversation detection:
- Tracks speech start/end times per speaker.
- Detects rapid exchanges between different speakers.
- Suppresses unsolicited responses while people are likely talking to one another.
- Explicitly addressing the persona overrides group-conversation suppression.
- Follow-up sessions belong to one speaker and expire after inactivity.

Everything said on Discord is untrusted input: tools there are read-only (Agent.tool_schemas, DSC-06).
"""

from __future__ import annotations

import asyncio
import difflib
import io
import math
import queue
import re
import threading
import time
import warnings
from pathlib import Path

import discord
import numpy as np
import soundfile as sf
from discord.sinks import Sink
from loguru import logger
from scipy.signal import resample_poly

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

# Short greeting followed by a request/question can indicate a direct request even
# when the ASR misses the persona's name.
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
    r"introduce|translate|check|find|look"
    r")\b",
    re.I,
)
_SECOND_PERSON = re.compile(r"\b(?:you|your|you're|you've|you'll)\b", re.I)
_WORDS = re.compile(r"[a-z]+(?:'[a-z]+)?", re.I)


def _user_id(user) -> int | None:
    """Return a Discord speaker ID even if py-cord gives us discord.Object."""
    value = getattr(user, "id", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _user_name(user) -> str:
    """Resolve a display name safely; receive packets may contain discord.Object."""
    return (
        getattr(user, "display_name", None)
        or getattr(user, "global_name", None)
        or getattr(user, "name", None)
        or f"Discord user {_user_id(user) or 'unknown'}"
    )


def _persona_names(name: str, aliases: list[str]) -> list[str]:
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


def _exact_name_match(text: str, name: str, aliases: list[str]) -> bool:
    """Match a configured name/alias as a complete word or phrase."""
    names = _persona_names(name, aliases)
    if not names:
        return False

    pattern = "|".join(
        re.escape(value) for value in sorted(names, key=len, reverse=True)
    )
    return bool(re.search(rf"(?<!\w)(?:{pattern})(?!\w)", text, re.I))


def _fuzzy_name_at_start(text: str, name: str, aliases: list[str]) -> bool:
    """Tolerate likely ASR misspellings only near the start of a direct request.

    Deliberately does not fuzzy-match arbitrary words throughout a sentence. This
    reduces false activations from ordinary words that happen to sound like a name.
    """
    names = _persona_names(name, aliases)
    if not names:
        return False

    cleaned = text.strip()
    cleaned = _GREETING_PREFIX.sub("", cleaned, count=1).lstrip(" ,.!?:;-")
    words = _WORDS.findall(cleaned.casefold())

    if not words:
        return False

    # Fuzzy matching is only useful if the utterance also resembles a request.
    if not _DIRECT_REQUEST.search(cleaned):
        return False

    for candidate in names:
        name_words = _WORDS.findall(candidate.casefold())
        if not name_words:
            continue

        candidate_words = words[: len(name_words)]
        if len(candidate_words) != len(name_words):
            continue

        candidate_text = " ".join(candidate_words)
        target_text = " ".join(name_words)

        if candidate_text == target_text:
            return True

        # Slightly permissive for short voice-assistant names, but constrained to
        # the opening of a request and paired with a request cue.
        similarity = difflib.SequenceMatcher(None, candidate_text, target_text).ratio()

        if similarity >= 0.72:
            return True

        # Common English ASR spellings of "Ayre" / "Aire".
        # These are accepted only in the name position and with a request cue.
        if (
            len(name_words) == 1
            and name_words[0] in {"ayre", "aire"}
            and candidate_words[0] in {"air", "heir", "ayer", "aire", "ayre"}
        ):
            return True

    return False


def explicitly_addressed(text: str, name: str, aliases: list[str]) -> bool:
    """Determine whether an utterance explicitly or strongly appears directed at Ayre."""
    if not text or not text.strip():
        return False

    # A correctly recognized persona name anywhere in the utterance is decisive.
    if _exact_name_match(text, name, aliases):
        return True

    # Tolerate common ASR errors at the beginning of a direct request.
    if _fuzzy_name_at_start(text, name, aliases):
        return True

    # Also support natural address forms such as:
    # "Hey, can you say hi to my friends?"
    # "Hello, could you introduce yourself?"
    greeting = _GREETING_PREFIX.match(text)
    if greeting:
        remainder = text[greeting.end() :]
        if _DIRECT_REQUEST.search(remainder) and (
            _SECOND_PERSON.search(remainder)
            or re.match(
                r"\s*(?:tell|show|say|help|explain|describe|give|read|"
                r"repeat|summarize|introduce|translate|check|find|look)\b",
                remainder,
                re.I,
            )
        ):
            return True

    return False


def addressed(text: str, name: str, aliases: list[str], follow_up: bool) -> bool:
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
    def __init__(self, core, token: str):
        self.core, self.token = core, token

        intents = discord.Intents.default()
        intents.message_content = True
        self.bot = discord.Bot(intents=intents)

        self.vc: discord.VoiceClient | None = None
        self._voice_lock = asyncio.Lock()
        self.status = "starting"

        # speaker ID -> [user/member/object, PCM chunks, last-packet time, start time]
        self.speech: dict[int, list] = {}
        self.lock = threading.Lock()
        self.reply_lock = asyncio.Lock()

        # A follow-up session is scoped to one speaker.
        self.follow: tuple[int, float] = (0, 0.0)

        # Last detected end time per speaker. Used to identify fast exchanges even
        # when a speaker's previous audio buffer has already been finalized.
        self._last_speaker_end: dict[int, float] = {}

        # A short-lived group-conversation state. While active, ambiguous turns are
        # not sent to the persona unless explicitly addressed.
        self._group_conversation_until = 0.0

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

    def who(self, user, spoken: bool = False) -> str:
        """Label the speaker for the model; mention the owner when appropriate."""
        name = _user_name(user)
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
            return True, "Left the Discord call; back at the desk mic."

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

        if not text:
            return

        user_text = f"{self.who(m.author)}: {text}"
        summary = bool(SUMMARY.search(text))

        if summary:
            history = [x async for x in m.channel.history(limit=50, before=m)]
            log = "\n".join(
                f"{x.author.display_name}: {x.clean_content}"
                for x in reversed(history)
                if x.clean_content
            )
            user_text += (
                "\n\nThe conversation in this channel so far, oldest first:\n"
                f"{log[-6000:]}"
            )

        reply = (
            await self._ask(
                f"discord:{m.channel.id}",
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

        async for ev in self.core.agent.run(session, text, channel):
            if ev.type == "text_delta":
                out.append(ev.text)
            elif ev.type == "error":
                return SORRY

        return TAG.sub("", "".join(out)).strip()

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
            hyp = await asyncio.to_thread(
                self.core.voice.asr.transcribe,
                audio_16k,
            )
            return getattr(hyp, "text", None) or "(nothing audible)"
        except Exception:
            logger.exception("Discord audio attachment ASR failed")
            return "(couldn't transcribe the audio)"

    def _lang(self, text: str) -> str:
        general = self.core.cfg.general
        return (
            general.language
            if general.language != "auto"
            else guess_language(text, general.languages)
        )

    async def voice_note(self, text: str) -> io.BytesIO:
        """Synthesize the reply in the persona's voice as Ogg Opus."""
        lang = self._lang(text)
        engine = self.core.voice.engines.engine_for(lang)
        chunker = ClauseChunker.sentences()
        audio = []

        sentences = [
            *chunker.push(re.sub(r"[*_`#>~|]", "", text)),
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

                # A newly speaking user starts a new speech interval.
                # Compare it with other currently buffered speakers and recent turns.
                rapid_exchange = False
                exchange_gap = self.group_exchange_gap_s
                silence_gap = max(
                    0.0,
                    float(self.cfg.end_of_speech_ms) / 1000.0,
                )

                for other_uid, other in self.speech.items():
                    if other_uid == uid:
                        continue

                    other_last = other[2]
                    # The other user's buffer may still be open because turn-finalization
                    # waits for the configured end-of-speech silence.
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
                # Prefer a resolved Member/User over a placeholder discord.Object.
                old_user = entry[0]
                old_has_name = bool(
                    getattr(old_user, "display_name", None)
                    or getattr(old_user, "name", None)
                )
                new_has_name = bool(
                    getattr(user, "display_name", None) or getattr(user, "name", None)
                )
                if new_has_name and not old_has_name:
                    entry[0] = user

            entry[1].append(pcm)
            entry[2] = now

    def _someone_talking(self) -> bool:
        with self.lock:
            now = time.monotonic()
            return any(now - entry[2] < 0.3 for entry in self.speech.values())

    async def _turns(self, vc) -> None:
        """Finalize independent speaker buffers after end-of-speech silence."""
        while self.vc is vc and vc.is_connected():
            await asyncio.sleep(0.1)

            gap = self.cfg.end_of_speech_ms / 1000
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
                        cutoff = now - max(
                            self.cfg.followup_s * 2,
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
                    "duration≈{:.2f}s group_conversation={}",
                    _user_name(user),
                    len(chunks),
                    len(raw),
                    len(raw) / (VOICE_SAMPLE_RATE * VOICE_BYTES_PER_FRAME),
                    group_at_finalize,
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

            try:
                Path("debug_audio").mkdir(parents=True, exist_ok=True)
                sf.write(
                    "debug_audio/discord_received.wav",
                    pcm,
                    VOICE_SAMPLE_RATE,
                    subtype="PCM_16",
                )
                logger.info(
                    "Saved diagnostic WAV: path=debug_audio/discord_received.wav "
                    "frames={} channels=2 sample_rate={}",
                    len(pcm),
                    VOICE_SAMPLE_RATE,
                )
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

            hyp = await asyncio.to_thread(
                self.core.voice.asr.transcribe,
                audio_16k,
            )

            transcript = (getattr(hyp, "text", None) or "").strip()
            language = getattr(hyp, "language", None) or self.core.cfg.general.language

            logger.info(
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

            persona = self.core.persona
            now = time.monotonic()

            explicit = explicitly_addressed(
                transcript,
                persona.name,
                persona.name_aliases,
            )

            with self.lock:
                follow = (
                    uid is not None
                    and self.follow[0] == uid
                    and now - self.follow[1] < self.cfg.followup_s
                )
                group_active = group_at_finalize or now < self._group_conversation_until

            # Group-chat suppression has priority over implicit follow-up.
            # Explicitly addressing Ayre always overrides it.
            if group_active and not explicit:
                logger.info(
                    "Discord speech ignored: user={} reason=group_conversation "
                    "explicit={} follow_up={} persona={!r}",
                    _user_name(user),
                    explicit,
                    follow,
                    persona.name,
                )
                return

            if not explicit and not follow:
                logger.info(
                    "Discord speech ignored: user={} reason=not_addressed "
                    "persona={!r} follow_up={} group_conversation={}",
                    _user_name(user),
                    persona.name,
                    follow,
                    group_active,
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

            # Refresh immediately after accepting the turn. Waiting for the LLM/TTS
            # to finish must not consume the user's follow-up window.
            if uid is not None:
                self.follow = (uid, time.monotonic())

            async with self.reply_lock:
                if self.vc and self.vc.is_connected():
                    await self._reply(
                        self.who(user, spoken=True),
                        transcript,
                        language,
                    )

                    if uid is not None:
                        self.follow = (uid, time.monotonic())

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

        session = f"discord-voice:{vc.channel.id}"

        async def pieces():
            strip = TagStripper(lambda e: None)

            async for ev in self.core.agent.run(
                session,
                f"{name}: {text}",
                "discord_voice",
            ):
                if ev.type == "text_delta":
                    yield strip.push(ev.text)
                elif ev.type == "error":
                    yield strip.flush() + SORRY

            yield strip.flush()

        await self._speak(pieces(), lang)

    async def _greet(self, channel) -> None:
        """Speak the configured join greeting, or generate a persona-appropriate one."""
        from ah.voice.session import _default_language, make_greeting

        cfg = self.core.cfg
        people = (
            ", ".join(m.display_name for m in channel.members if not m.bot)
            or "nobody yet"
        )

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

    async def _speak(self, pieces, lang: str) -> None:
        """Stream synthesized speech to Discord, sentence by sentence."""
        from livekit import rtc

        vc = self.vc
        if vc is None or not vc.is_connected():
            return

        if not self.core.voice:
            logger.warning("Discord speech output skipped: voice is disabled")
            return

        engine = self.core.voice.engines.engine_for(lang)
        resampler = rtc.AudioResampler(
            engine.sample_rate,
            VOICE_SAMPLE_RATE,
            num_channels=1,
        )
        src = QueueSource()
        chunker = ClauseChunker.sentences()

        def put(frames) -> None:
            for frame in frames:
                mono = np.frombuffer(frame.data, dtype="<i2")
                stereo = np.repeat(mono, 2).astype("<i2", copy=False)
                src.put(stereo.tobytes())

        async def speak(sentence: str) -> None:
            async for chunk in engine.stream(normalize(sentence, lang), lang):
                samples = (np.clip(np.asarray(chunk), -1.0, 1.0) * 32767).astype("<i2")

                put(resampler.push(bytearray(samples.tobytes())))

                if not vc.is_playing():
                    for _ in range(30):
                        if not self._someone_talking():
                            break
                        await asyncio.sleep(0.1)

                    if not vc.is_playing() and vc.is_connected():
                        vc.play(src)

        try:
            async for piece in pieces:
                for sentence in chunker.push(piece):
                    await speak(sentence)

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

        while vc.is_connected() and vc.is_playing():
            await asyncio.sleep(0.1)
