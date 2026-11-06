"""The agent's own Telegram account (a "userbot", on a second phone number): a real profile people can find and
call, unlike the bot. Telethon for the account, py-tgcalls for private calls.

- Its name, bio and photo follow the active persona; the handle is fixed (telegram.userbot_handle).
- The owner's DMs to it are answered like the bot's: text, voice notes, shared location, reactions, approvals.
- Calls, both ways: call_user rings the owner's phone, and the owner can call it. Either way it's a conversation:
  what they say is transcribed, answered by the agent and spoken back into the call.

Setup, all from Settings → Integrations: TELEGRAM_API_ID / TELEGRAM_API_HASH (my.telegram.org → API development
tools, logged in with the second number), then the account's phone number and the code Telegram sends it. The
session is kept in data/userbot.session; it's a full login to that account, so keep it private.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import re
import time

import numpy as np
from loguru import logger

from ah import config
from ah.agent import phone
from ah.config import DATA
from ah.speech import notes

SESSION = DATA / "userbot"
RATE = 48000  # the call's audio both ways: 48 kHz mono s16le
FRAME = RATE // 100  # 10 ms, what ntgcalls takes per send_frame
ASK_S = 45  # quiet this long: it asks whether the call is still needed
IDLE_HANG_UP_S = 120  # nobody said anything for this long: hang up
# They ended it themselves: no need to ask before hanging up.
BYE = re.compile(r"\b(bye|goodbye|that'?s all|that'?s it|hang up|see you|talk later|nothing else|tchau|até mais|"
                 r"pode desligar|desliga|só isso|valeu)\b", re.I)
ECHO_TAIL_S = 0.4  # after it speaks, its own voice still comes back over the network for a moment


class Turns:
    """End of what the caller said, from the call's audio level. # ponytail: an energy threshold, since the phone
    already cleans up the audio (noise suppression, echo cancelling); Silero VAD if it cuts people off."""

    def __init__(self, threshold: float = 0.012, end_ms: int = 600, min_ms: int = 300):
        self.threshold, self.end, self.min = threshold, end_ms * RATE // 1000, min_ms * RATE // 1000
        self.buf: list[np.ndarray] = []
        self.voiced = self.quiet = 0

    def push(self, pcm: np.ndarray) -> np.ndarray | None:
        """One chunk of float32 audio in; a finished utterance out, or None."""
        loud = pcm.size and float(np.sqrt(np.mean(np.square(pcm)))) >= self.threshold
        if not self.buf and not loud:
            return None
        self.buf.append(pcm)
        if loud:
            self.voiced, self.quiet = self.voiced + pcm.size, 0
        else:
            self.quiet += pcm.size
        if self.quiet < self.end:
            return None
        out, voiced = np.concatenate(self.buf), self.voiced
        self.buf, self.voiced, self.quiet = [], 0, 0
        return out if voiced >= self.min else None  # a cough, a click: dropped


class Listen:
    """Recognition while they talk: 48 kHz → 16 kHz through a stateful low-pass (no clicks at the 10 ms frame
    edges), pushed to a streaming ASR segment in ~100 ms blocks off the event loop. When they stop, only the last
    chunk and the flush are left: ~0.15 s, where transcribing the whole utterance afterwards took 0.6-1.3 s."""

    def __init__(self, asr):
        from scipy.signal import butter

        self.asr, self.seg, self.q, self.task, self.n = asr, None, [], None, 0
        self.sos = butter(10, 7200, fs=RATE, output="sos")
        self.zi = np.zeros((self.sos.shape[0], 2))

    def feed(self, pcm: np.ndarray) -> None:
        from scipy.signal import sosfilt

        y, self.zi = sosfilt(self.sos, pcm, zi=self.zi)
        self.q.append(y[(-self.n) % 3::3].astype(np.float32))  # every 3rd sample, phase kept across frames
        self.n += pcm.size
        if sum(x.size for x in self.q) >= 1600 and not (self.task and not self.task.done()):
            self.task = asyncio.ensure_future(self._drain())

    async def _drain(self) -> None:
        while self.q:
            block, self.q = np.concatenate(self.q), []
            await asyncio.to_thread(self._push, block)

    def _push(self, x: np.ndarray) -> None:
        if self.seg is None:
            from ah.speech.asr import LANG_IDS, Segment

            self.seg = Segment(self.asr, LANG_IDS["auto"])  # any language, like voice notes
        self.seg.push(x)

    async def finish(self) -> str:
        if self.task:
            await self.task
        await self._drain()
        if self.seg is None:
            return ""
        seg = self.seg
        return await asyncio.to_thread(lambda: (seg.finalize(), seg.hypothesis().text)[1])


def client():
    from telethon import TelegramClient

    return TelegramClient(str(SESSION), int(config.secret("TELEGRAM_API_ID")), config.secret("TELEGRAM_API_HASH"))


class Userbot:
    def __init__(self, core):
        self.core, self.status, self.me, self.name = core, "starting", "", ""
        self.tg = client()
        self.calls = None
        self._phone = ""
        self.in_call = False
        self.speaking = False  # half duplex: what it hears while talking is its own echo, ignored
        self.turns = Turns()
        self.heard_at = 0.0
        self.reply_lock = asyncio.Lock()
        self.rx: dict = {"updates": 0, "outgoing": 0, "frames": 0, "samples": 0, "while_speaking": 0, "heard": 0,
                         "echo_tail": 0, "peak": 0.0, "peak_speaking": 0.0}  # the call's incoming audio, for the logs
        self.listen: Listen | None = None  # streaming recognition of the turn in progress
        self.talk_until = 0.0  # when the audio sent so far finishes playing; then ECHO_TAIL_S of its own echo
        self.pending: dict | None = None  # an approval asked out loud in the call, answered by voice
        self.asked: dict | None = None  # an approval asked in the DM, answered by a "yes" / "no" message
        self.hang_up_after = False  # end_call: hang up once the goodbye has been said
        self.confirm_hangup = False  # it asked "shall I hang up?": their yes ends the call, their no keeps it
        self.last_text = ""  # what they said last in the call (a goodbye lets end_call hang up without asking)
        self.ring: collections.deque = collections.deque(maxlen=100)  # the last 1 s heard while it spoke
        self.barge_ms, self.barged, self.from_barge = 0, False, False
        self.barge_level = 3 * self.turns.threshold  # louder than plain speech: the phone's echo cancelling isn't perfect

    @property
    def owner(self) -> int:
        return int(self.core.cfg.telegram.owner_id or 0)

    def ready(self) -> bool:
        return self.status == "ready"

    def info(self) -> dict:
        return {"status": self.status, "me": self.me, "name": self.name, "in_call": self.in_call}

    async def run(self) -> None:
        try:
            await self.tg.connect()
            if await self.tg.is_user_authorized():
                await self._online()
            else:  # stays connected for the login from Settings
                self.status = "login needed"
        except Exception as e:
            self.status = f"error: {e}"
            logger.error("Telegram userbot: {}", e)

    async def close(self) -> None:
        await self.tg.disconnect()

    # --- login, from Settings (the user types the number and the code; nothing is stored but the session) -----
    async def send_code(self, phone: str) -> str:
        self._phone = phone
        await self.tg.send_code_request(phone)
        self.status = "code sent"
        logger.info("Telegram userbot: login code requested from Settings")
        return self.status

    async def sign_in(self, code: str = "", password: str = "") -> str:
        from telethon.errors import SessionPasswordNeededError

        try:
            if code:
                await self.tg.sign_in(self._phone, code)
            else:
                await self.tg.sign_in(password=password)
        except SessionPasswordNeededError:
            if not password:
                self.status = "password needed"
                logger.info("Telegram userbot: the account has two-step verification; asking for the password")
                return self.status
            await self.tg.sign_in(password=password)
        await self._online()
        return self.status

    async def _online(self) -> None:
        from telethon import events

        me = await self.tg.get_me()
        self.me = "@" + (me.username or str(me.id))
        self.tg.add_event_handler(self._dm, events.NewMessage(incoming=True, func=lambda e: e.is_private))
        self.tg.add_event_handler(self._moved, events.MessageEdited(incoming=True, func=lambda e: e.is_private))
        self.status = "ready"
        await self.apply_persona(self.core.persona)
        logger.info("Telegram userbot: logged in as {}", self.me)
        try:  # calls are optional: the account works without them
            await self._calls()
            logger.info("Telegram userbot: calls ready (py-tgcalls)")
        except Exception:
            logger.exception("Telegram userbot: calls unavailable")

    # --- profile ------------------------------------------------------------------------------------
    async def apply_persona(self, persona) -> None:
        """Name and bio from the persona (bio: 70 characters without Premium), the photo from
        data/personas/<id>/avatar.png (or .jpg) when it changed, and the handle once."""
        from telethon import functions

        from ah.persona import avatar_of

        try:
            await self.tg(functions.account.UpdateProfileRequest(
                first_name=persona.name[:64], last_name="", about=(persona.description or "")[:70]))
            me = await self.tg.get_me()
            self.name = " ".join(filter(None, (me.first_name, me.last_name)))
            if self.name != persona.name[:64]:
                logger.warning("Telegram userbot: name is still {!r} after asking for {!r}", self.name, persona.name)
            handle = self.core.cfg.telegram.userbot_handle.lstrip("@")
            if handle and me.username != handle:
                await self.tg(functions.account.UpdateUsernameRequest(handle))
            img, stamp = avatar_of(persona.id), DATA / "userbot_avatar"
            if img and (digest := hashlib.sha256(img.read_bytes()).hexdigest()) != (
                    stamp.read_text() if stamp.exists() else ""):
                await self.tg(functions.photos.UploadProfilePhotoRequest(file=await self.tg.upload_file(str(img))))
                stamp.write_text(digest)
            logger.info("Telegram userbot: profile is now {}", persona.name)
        except Exception as e:  # a taken handle, flood wait: the rest of the switch stands
            logger.warning("Telegram userbot: profile update: {}", e)

    # --- messages -----------------------------------------------------------------------------------
    async def _dm(self, ev) -> None:
        """The same as the bot: text, voice notes and audio (transcribed; a voice note gets one back), a shared
        location, reactions, and approvals answered with a "yes" / "no" message."""
        if not self.owner:  # first contact: tell them how to claim it
            await ev.reply(f"Your Telegram user id is {ev.sender_id}. Put it in Settings → Integrations → "
                           "telegram → owner_id.")
            logger.info("Telegram userbot: DM from {} while no owner is set", ev.sender_id)
            return
        if ev.sender_id != self.owner:  # ponytail: strangers are ignored; untrusted chat would need its own rules
            logger.info("Telegram userbot: ignored a DM from {}", ev.sender_id)
            return
        if self._location(ev):
            from ah.channels.telegram import location_turn

            live = int(getattr(getattr(ev.message, "media", None), "period", 0) or 0) // 60  # MessageMediaGeoLive
            async with self.tg.action(ev.chat_id, "typing"):
                reply = await location_turn(self.core, live, self.ask)
            await ev.reply(reply[:4096])
            logger.info("Telegram userbot: reacted to a shared location ({})", f"live {live} min" if live else "once")
            return
        text, spoken = ev.raw_text or "", False
        doc = ev.document
        if ev.voice or ev.audio or ev.video_note or ev.video or (
                doc and str(doc.mime_type or "").startswith(("audio/", "video/"))):
            async with self.tg.action(ev.chat_id, "typing"):
                heard = await notes.transcribe(self.core, await ev.download_media(bytes))
            text, spoken = f"{text}\n{heard}".strip(), True
        elif doc or getattr(ev, "photo", None):  # a document or a picture: kept, and the agent told what it is and where
            from ah.agent import documents

            if why := documents.too_big(ev.file.size or 0):
                await ev.reply(why)
                return
            async with self.tg.action(ev.chat_id, "typing"):
                data = await ev.download_media(bytes)
                note = await documents.keep(self.core, ev.file.name or f"photo{ev.file.ext or '.jpg'}", data)
            text = f"{text}\n{note}".strip()
        if not text:
            return
        if self.asked and await self._answer(text, ev):
            return
        from ah.channels.telegram import ask_agent

        logger.info("Telegram userbot: message from the owner ({}, {} chars)", "voice/audio" if spoken else "text",
                    len(text))
        from telethon import functions, types as tl

        async def react(emoji: str) -> None:
            await self.tg(functions.messages.SendReactionRequest(peer=ev.chat_id, msg_id=ev.id,
                                                                 reaction=[tl.ReactionEmoji(emoticon=emoji)]))
        async with self.tg.action(ev.chat_id, "record-audio" if spoken else "typing"):
            reply = await ask_agent(self.core, text, self.ask, react)
        from ah.agent import report

        if await report.as_pdf(self.core, reply, self.send_report):
            logger.info("Telegram userbot: replied with a PDF report ({} chars)", len(reply))
            return
        await ev.reply(reply[:4096])
        if spoken and self.core.voice:  # TEL-03: a voice note gets one back
            await self._send_voice(ev.chat_id, reply)
        logger.info("Telegram userbot: replied ({} chars{})", len(reply), ", voice note" if spoken else "")

    async def _moved(self, ev) -> None:  # live location moving: followed, said only when it matters
        if self._location(ev):
            from ah.channels.telegram import live_moved

            period = int(getattr(getattr(ev.message, "media", None), "period", 0) or 0)  # MessageMediaGeoLive
            until = ev.message.date.timestamp() + period if period else 0  # sent at + period: the end, as extended
            await live_moved(self.core, self.ask, self.send_owner, until=until)

    def _location(self, ev) -> bool:
        """A shared location (or a live-location update) from the owner: into the phone state."""
        geo = getattr(ev.message, "geo", None) if ev.sender_id == self.owner else None
        if not geo:
            return False
        phone.update(self.core.cfg, {"lat": geo.lat, "lon": geo.long}, "telegram")
        return True

    # --- approvals: asked in the DM, answered by a message (the bot's buttons need a bot) -------------
    async def ask(self, approval: dict) -> None:
        self.asked = approval
        always = ", or \"always\"" if approval.get("can_trust") else ""
        from ah.agent.core import approval_text
        await self.tg.send_message(self.owner, f"{approval_text(approval)}\nReply yes or no{always}.")
        logger.info("Telegram userbot: approval asked in the DM: {}", approval.get("summary", ""))

    async def _answer(self, text: str, ev) -> bool:
        """A "yes" / "no" to the open approval. False when the message is something else: then it's a new message,
        and the approval stays open until it times out (and is denied)."""
        from ah.voice.addressing import ALWAYS, approval_answer

        if (yes := approval_answer(text)) is None:
            return False
        pend, self.asked = self.asked, None
        always = yes and bool(ALWAYS.search(text)) and bool(pend.get("can_trust"))
        done = self.core.agent.resolve(pend["id"], yes, always=always)
        await ev.reply(("Approved" if yes else "Declined") if done else "Already decided or expired.")
        logger.info("Telegram userbot: approval answered in the DM: {}", "yes" if yes else "no")
        return True

    async def send_owner(self, text: str, voice: bool = False, silent: bool = False) -> bool:
        if not (self.ready() and self.owner):
            logger.debug("Telegram userbot: can't message the owner ({}, owner set: {})", self.status, bool(self.owner))
            return False
        await self.tg.send_message(self.owner, text[:4096], silent=silent)
        if voice and self.core.voice:
            await self._send_voice(self.owner, text)
        logger.info("Telegram userbot: sent the owner a message ({} chars{})", len(text), ", voice note" if voice else "")
        return True

    async def send_report(self, summary: str, pdf, text: str, voice: bool) -> bool:
        """A report (report.deliver): the summary as a voice note when they're away from the desk, then the PDF
        with the summary as its caption, or the whole text when there's no PDF."""
        if not (self.ready() and self.owner):
            return False
        if voice and self.core.voice:
            try:  # the voice note is extra: a stuck synthesis skips it, never the report (2026-11-05 a delivery hung)
                await asyncio.wait_for(self._send_voice(self.owner, summary), 90)
            except TimeoutError:
                logger.warning("Telegram userbot: the report's voice note took over 90 s; sending the report without it")
        if pdf:
            await asyncio.wait_for(self.tg.send_file(self.owner, str(pdf), caption=summary[:1024], force_document=True), 120)
        else:
            await self.tg.send_message(self.owner, f"{summary}\n\n{text}"[:4096])
        logger.info("Telegram userbot: sent the owner a report ({}{})", "PDF" if pdf else "text", ", voice note" if voice else "")
        return True

    async def send_video(self, path: str, caption: str) -> bool:
        """An animation (agent/animate.py), playable in the chat."""
        if not (self.ready() and self.owner):
            return False
        await self.tg.send_file(self.owner, path, caption=caption[:1024], supports_streaming=True)
        return True

    async def _send_voice(self, chat, text: str) -> None:
        ogg = await notes.synthesize(self.core, text)
        ogg.name = "reply.ogg"
        await self.tg.send_file(chat, ogg, voice_note=True)

    # --- calls --------------------------------------------------------------------------------------
    async def _calls(self) -> None:
        from pytgcalls import PyTgCalls

        self.calls = PyTgCalls(self.tg)
        self.calls.on_update()(self._update)
        await self.calls.start()

    async def _update(self, _, u) -> None:
        from pytgcalls.types import ChatUpdate, Direction, StreamFrames

        if getattr(u, "chat_id", None) != self.owner:
            logger.debug("Telegram call: ignored {} from chat {}", type(u).__name__, getattr(u, "chat_id", None))
            return
        if isinstance(u, StreamFrames):
            self.rx["updates"] += 1
            if u.direction != Direction.INCOMING:
                self.rx["outgoing"] += 1
                return
            for f in u.frames:
                pcm = np.frombuffer(f.frame, "<i2").astype(np.float32) / 32768
                level = float(np.sqrt(np.mean(np.square(pcm)))) if pcm.size else 0.0
                now = time.monotonic()
                if now < self.talk_until:  # its audio is playing on their phone right now
                    self._while_speaking(pcm, level)
                elif now < self.talk_until + ECHO_TAIL_S:  # its own voice coming back over the network
                    self.rx["echo_tail"] += 1
                else:  # silent, even mid-reply (thinking, waiting for a yes): they're heard
                    self._hear(pcm, level)
        elif isinstance(u, ChatUpdate):
            logger.info("Telegram call: {} ({})", u.status, "in a call" if self.in_call else "not in a call")
            if u.status & ChatUpdate.Status.INCOMING_CALL and not self.in_call:
                asyncio.create_task(self._connect(greet=True))  # the owner is calling: pick up
            elif u.status & (ChatUpdate.Status.DISCARDED_CALL | ChatUpdate.Status.BUSY_CALL):
                self.in_call = False
                self._log_audio("call ended")

    def _hear(self, pcm: np.ndarray, level: float) -> None:
        """One 10 ms frame of what they say: end-of-turn detection, and streaming recognition from the first
        loud frame on."""
        self.rx["frames"] += 1
        self.rx["samples"] += pcm.size
        self.rx["peak"] = max(self.rx["peak"], level)
        was = bool(self.turns.buf)
        said = self.turns.push(pcm)
        if (self.turns.buf or said is not None) and self.core.voice:
            if self.listen is None:
                self.listen = Listen(self.core.voice.asr)
            self.listen.feed(pcm)
        if said is not None:
            listen, self.listen = self.listen, None
            asyncio.create_task(self._heard(said, listen))
        elif was and not self.turns.buf:  # a click or a cough: dropped
            self.listen = None

    def _while_speaking(self, pcm: np.ndarray, level: float) -> None:
        """Barge-in: their voice for bargein.min_speech_ms while it speaks stops it, and what they said so far
        (kept in a 1 s ring) starts their turn. The level adapts: an "interruption" that turns out to be nothing
        was its own echo, so the next one needs to be louder."""
        if self.barged:  # stopping: from here on it's their turn
            return self._hear(pcm, level)
        self.rx["while_speaking"] += 1
        self.rx["peak_speaking"] = max(self.rx["peak_speaking"], level)
        self.ring.append(pcm)
        self.barge_ms = self.barge_ms + 10 if level >= self.barge_level else 0
        if self.barge_ms >= self.core.cfg.bargein.min_speech_ms and not self.barged:
            logger.info("Telegram call: barge-in (level {:.3f} ≥ {:.3f}); stopping", level, self.barge_level)
            self.barged, self.from_barge = True, True
            ring, self.ring = list(self.ring), collections.deque(maxlen=100)
            for p in ring[-(self.barge_ms // 10 + 20):]:  # their words so far, plus 200 ms before
                self._hear(p, float(np.sqrt(np.mean(np.square(p)))))

    def _log_audio(self, why: str) -> None:
        """What the call's incoming audio looked like: no frames at all, frames too quiet, or speech heard."""
        r, rate = self.rx, self.rx["samples"] / RATE
        logger.info("Telegram call audio ({}): {} frame updates, {} incoming frames ≈ {:.1f} s, loudest {:.4f} "
                    "(speech threshold {}), {} frames while speaking (loudest {:.4f}, barge-in at {:.3f}), {} echo-tail "
                    "frames ignored, {} outgoing-direction updates, {} utterances heard", why, r["updates"],
                    r["frames"], rate, r["peak"], self.turns.threshold, r["while_speaking"], r["peak_speaking"],
                    self.barge_level, r["echo_tail"], r["outgoing"], r["heard"])
        if r["frames"] == 0:
            logger.warning("Telegram call: no incoming audio reached the agent (record stream not delivering frames)")
        elif r["peak"] < self.turns.threshold:
            logger.warning("Telegram call: incoming audio never crossed the speech threshold; lower Turns.threshold")

    async def _connect(self, greet: bool = False) -> None:
        """Rings (or answers) the owner, both ways: its voice out as external frames, theirs in as frames."""
        from ntgcalls import MediaSource
        from pytgcalls.types import CallConfig, RecordStream
        from pytgcalls.types.raw import AudioParameters, AudioStream, Stream

        params = AudioParameters(RATE, 1)
        self.rx = {k: 0.0 if k.startswith("peak") else 0 for k in self.rx}
        t0 = time.monotonic()
        try:
            logger.info("Telegram call: {} the owner", "answering" if greet else "ringing")
            await self.calls.play(self.owner, Stream(microphone=AudioStream(MediaSource.EXTERNAL, "", params)),
                                  CallConfig(timeout=45))
            logger.info("Telegram call: connected after {:.1f} s; starting to listen", time.monotonic() - t0)
            await self.calls.record(self.owner, RecordStream(True, params))
        except Exception:
            logger.exception("Telegram call: couldn't connect")
            raise
        self.in_call, self.heard_at, self.turns = True, time.monotonic(), Turns()
        logger.info("Telegram userbot: in a call with the owner (listening)")
        asyncio.create_task(self._idle_hang_up())
        asyncio.create_task(self._audio_report())
        if greet:  # they called: say something, so the line isn't silent
            from ah.voice.session import make_greeting

            text = await make_greeting(self.core.agent, self.core.cfg, "",
                                       "The user just called you on Telegram; you picked up.",
                                       ["Hey, {user}. I'm here."])
            await self.say(text)

    async def _audio_report(self) -> None:
        """5 s into the call, then every 30 s: is their audio arriving and loud enough to count as speech?"""
        await asyncio.sleep(5)
        while self.in_call:
            self._log_audio("so far")
            await asyncio.sleep(30)

    async def _idle_hang_up(self) -> None:
        """Quiet for ASK_S: is the call still needed? Their yes hangs up (_heard). Nothing at all for IDLE_HANG_UP_S:
        it says so and hangs up."""
        while self.in_call:
            await asyncio.sleep(5)
            if self.speaking or self.reply_lock.locked():
                continue
            quiet = time.monotonic() - self.heard_at
            if quiet > IDLE_HANG_UP_S:
                logger.info("Telegram call: nothing said for {} s; hanging up", IDLE_HANG_UP_S)
                await self.say("I haven't heard anything for a while, so I'll hang up. Call me if you need me.")
                await self.hang_up()
            elif quiet > ASK_S and not self.confirm_hangup and not self.pending:
                logger.info("Telegram call: quiet for {} s; asking whether it's still needed", ASK_S)
                self.confirm_hangup = True
                await self.say("Are we done? Shall I hang up?")

    async def hang_up(self) -> None:
        self._log_audio("hanging up")
        self.in_call, self.hang_up_after, self.pending, self.confirm_hangup = False, False, None, False
        with contextlib.suppress(Exception):
            await self.calls.leave_call(self.owner)

    async def call_owner(self, reason: str) -> str:
        if not (self.ready() and self.owner and self.calls):
            return "The Telegram account isn't logged in, or telegram.owner_id isn't set."
        if not self.core.voice:
            return "Voice is off in ah-core, so there's nothing to say on a call."
        try:
            if not self.in_call:
                await self._connect()  # returns once they pick up
        except Exception as e:
            logger.warning("Telegram userbot: call: {}", e)
            if type(e).__name__ == "UserPrivacyRestrictedError":  # the owner's own setting: tell them where
                return (f"The call didn't go through: the user's Telegram privacy settings don't allow calls from "
                        f"{self.me}. They can fix it on their phone: Telegram → Settings → Privacy and Security → "
                        f"Calls → Always allow → add {self.me}.")
            return f"The call didn't go through ({type(e).__name__}: {e})."
        logger.info("Telegram call: the owner picked up; saying why ({} chars)", len(reason))
        from ah.agent.core import day_key

        # The call's own conversation starts with why it called: their "yes" or "what?" is answered knowing it.
        self.core.agent.note(day_key("telegram-call"), "assistant", f"(I called them on Telegram.) {reason}")
        asyncio.create_task(self.say(reason))
        return "Calling: they picked up; saying it now, and the call stays open for a conversation."

    async def _heard(self, pcm: np.ndarray, listen: Listen | None = None) -> None:
        from ah.speech.notes import to_16k

        self.heard_at = time.monotonic()
        self.rx["heard"] += 1
        t0 = time.monotonic()
        if listen:  # streamed while they talked: only the tail is left
            text = (await listen.finish()).strip()
            if not text and self.pending:
                # Streaming gave nothing for a short "yes" three times running (2026-10-30, 1.1-1.4 s each) while
                # an approval waited: once more over the whole clip before giving up.
                hyp = await asyncio.to_thread(self.core.voice.asr.transcribe, to_16k(pcm, RATE), True)
                text = (getattr(hyp, "text", "") or "").strip()
        else:
            hyp = await asyncio.to_thread(self.core.voice.asr.transcribe, to_16k(pcm, RATE), True)
            text = (getattr(hyp, "text", "") or "").strip()
        logger.info("Telegram call: heard {:.1f} s of speech; ASR {} done {:.2f} s after the end → {} chars",
                    pcm.size / RATE, "streaming" if listen else "batch", time.monotonic() - t0, len(text))
        from ah import flow

        flow.emit("call", "ch:voice", f"heard {pcm.size / RATE:.1f} s, ASR {time.monotonic() - t0:.2f} s", ok=bool(text))
        logger.debug("Telegram call ASR: {!r}", text)  # ADDR-04: what's said is only logged when debugging
        from_barge, self.from_barge = self.from_barge, False
        from ah.voice.addressing import ALWAYS, approval_answer

        if text:
            self.last_text = text
        if text and self.confirm_hangup:  # it asked "shall I hang up?"
            self.confirm_hangup = False
            # A short answer only: "no, wait, what about tomorrow?" is a new question, answered below.
            if len(text.split()) <= 4 and (yes := approval_answer(text)) is not None:
                logger.info("Telegram call: {} to hanging up", "yes" if yes else "no")
                await self.say("Okay. Bye." if yes else "Okay, I'm here.")
                if yes:
                    await self.hang_up()
                return
        if text and self.pending:  # it asked for a go-ahead in the call: this answers it

            if (yes := approval_answer(text)) is not None:
                pend, self.pending, self.asked = self.pending, None, None  # the DM's copy is answered too
                always = yes and bool(ALWAYS.search(text)) and bool(pend.get("can_trust"))
                done = self.core.agent.resolve(pend["id"], yes, always=always)
                logger.info("Telegram call: approval answered by voice: {} ({})", "yes" if yes else "no",
                            "applied" if done else "already decided")
                return  # the paused reply goes on by itself
        if text:
            if self.reply_lock.locked():  # they spoke while it was still answering: that answer stops
                self.barged = True
            await self.reply(text, ended_at=t0 - self.turns.end / RATE)
        elif from_barge:  # it stopped talking for its own echo: the next interruption has to be louder
            self.barge_level *= 1.5
            logger.info("Telegram call: that barge-in was echo; barge-in level now {:.3f}", self.barge_level)
        elif self.pending:  # silence back made them repeat "yes" with nothing happening
            logger.info("Telegram call: ASR returned nothing while asking; asking again")
            await self.say("Sorry, I didn't catch that. Yes or no?")
        else:
            logger.info("Telegram call: ASR returned nothing; not answering")

    async def reply(self, text: str, ended_at: float | None = None) -> None:
        """What the owner said in the call → the agent → spoken back, sentence by sentence. A "Hmm." when the reply
        isn't coming agent.filler_ms after they stopped talking (on the call it was 4 s of silence and they hung
        up), and if they hang up mid-answer, the answer arrives as a message instead."""
        import random

        from ah.agent.core import day_key
        from ah.voice.bridge_llm import FILLERS, TagStripper

        start = ended_at or time.monotonic()
        deadline = start + self.core.cfg.agent.filler_ms / 1000
        said: list[str] = []
        # On a phone call long answers hurt most: it can't be skimmed, and replies of 10-15 s were the norm.
        turn = f"(On a phone call with you: answer in one or two short spoken sentences.)\n{text}"

        async def pieces():
            strip = TagStripper(lambda *_: None)
            async with contextlib.aclosing(self.core.agent.run(day_key("telegram-call"), turn, "voice")) as events:
                nxt = asyncio.ensure_future(anext(events, None))
                if self.core.cfg.agent.filler_ms and not (
                        await asyncio.wait({nxt}, timeout=max(0.0, deadline - time.monotonic())))[0]:
                    logger.info("Telegram call: reply not ready {:.2f} s after they stopped; filler",
                                time.monotonic() - start)
                    yield random.choice(getattr(getattr(self.core.agent, "persona", None), "lines", {}).get("filler") or FILLERS["en"]) + " "
                while (ev := await nxt) is not None:
                    if ev.type == "text_delta":
                        if not said:
                            logger.info("Telegram call: agent's first words {:.2f} s after they stopped",
                                        time.monotonic() - start)
                        said.append(piece := strip.push(ev.text))
                        yield piece
                    elif ev.type == "approval_request":  # asked out loud; the bot's buttons work too
                        logger.info("Telegram call: approval asked in the call: {}", ev.data.get("summary", ""))
                        self.pending = ev.data
                        await self.core.ask_approval(ev.data)
                        always = " Or always?" if ev.data.get("can_trust") else ""
                        yield f" {ev.data.get('summary', 'Should I go ahead')}. Yes or no?{always} "
                    elif ev.type == "error":
                        logger.warning("Telegram call: the agent failed: {}", getattr(ev, "text", ev.data))
                        yield "Sorry, something went wrong on my side."
                    nxt = asyncio.ensure_future(anext(events, None))
            said.append(rest := strip.flush())
            yield rest

        logger.info("Telegram call: answering")
        async with self.reply_lock:
            await self._speak(pieces())
        self.pending = None
        if not self.in_call and (answer := "".join(said).strip()):
            logger.info("Telegram call: they hung up before the answer; sending it as a message")
            await self.send_owner(answer)
        if self.hang_up_after and self.in_call:  # end_call during this reply: the goodbye has been said
            logger.info("Telegram call: ending the call (the agent decided it was done)")
            await self.hang_up()

    def end_call(self) -> str:
        """end_call: hangs up after the reply in progress (its goodbye) has been spoken, if they said goodbye;
        otherwise only with their yes."""
        if not self.in_call:
            return ""
        if not BYE.search(self.last_text):
            self.confirm_hangup = True
            return ("Not hung up yet: they didn't say goodbye. Ask them in this reply whether to hang up (\"Shall I "
                    "hang up?\"); their yes ends the call.")
        self.hang_up_after = True
        if not self.reply_lock.locked():  # nothing being said: now
            asyncio.ensure_future(self.hang_up())
        return "Hanging up the Telegram call after this reply."

    async def say(self, text: str) -> None:
        async def one():
            yield text

        async with self.reply_lock:
            await self._speak(one())

    async def _speak(self, pieces) -> None:
        from scipy.signal import resample_poly

        from ah.speech.chunker import ClauseChunker, normalize
        from pytgcalls.types import Device

        lang = self.core.cfg.general.reply_language
        engine = self.core.voice.engines.engine_for(lang, live=True)
        chunker, due = ClauseChunker.live(self.core.cfg.tts.first_clause), 0.0
        self.speaking, t0, frames = True, time.monotonic(), 0
        self.barged, self.barge_ms = False, 0
        self.ring.clear()

        async def out(sentence: str) -> None:
            nonlocal due, frames
            if not self.in_call or self.barged:  # hung up: the rest is still read (reply() may send it), not spoken
                return
            if not frames:
                logger.info("Telegram call: first sentence after {:.2f} s ({})", time.monotonic() - t0,
                            type(engine).__name__)
            async for chunk in engine.stream(normalize(sentence, lang), lang):
                pcm = np.asarray(chunk, np.float32)
                if engine.sample_rate != RATE:
                    pcm = resample_poly(pcm, RATE, engine.sample_rate)
                data = (np.clip(pcm, -1, 1) * 32767).astype("<i2")
                for i in range(0, len(data), FRAME):
                    if not self.in_call or self.barged:
                        logger.info("Telegram call: {} while speaking", "interrupted" if self.barged else "hung up")
                        return
                    due = max(due, time.monotonic())  # behind (a slow sentence): the clock restarts, no burst
                    await self.calls.send_frame(self.owner, Device.MICROPHONE, data[i:i + FRAME].tobytes())
                    due, frames = due + 0.01, frames + 1
                    self.talk_until = due
                    if (ahead := due - time.monotonic()) > 0.2:  # real time, at most 200 ms buffered
                        await asyncio.sleep(ahead - 0.2)

        try:
            async for piece in pieces:
                if self.barged:  # they're talking: stop the reply too, not just the audio
                    break
                for sentence in chunker.push(piece):
                    await out(sentence)
            for sentence in chunker.flush():
                await out(sentence)
            if not self.barged:
                await asyncio.sleep(max(0.0, due - time.monotonic()))  # let the buffer play out
            logger.info("Telegram call: spoke {:.1f} s of audio in {:.1f} s", frames / 100, time.monotonic() - t0)
        except Exception:
            logger.exception("Telegram userbot: speaking in the call")
        finally:
            if hasattr(pieces, "aclose"):
                await pieces.aclose()  # an interrupted reply ends its run (and frees the session)
            self.speaking, self.heard_at = False, time.monotonic()
            if self.barged:  # their turn is already being heard: the rest of this audio shouldn't block it
                self.talk_until = 0.0
            else:
                self.turns = Turns()
