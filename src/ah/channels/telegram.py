"""Phone channel: Telegram (6.17, CAP-05). Our own small Bot API client over aiohttp: long polling getUpdates,
sendMessage, sendVoice, getFile, inline keyboards. No Telegram library.

Only the owner's Telegram user id is accepted (TEL-01); anything else is ignored and logged. Voice notes in are
transcribed locally (TEL-02); a voice note gets a voice note back in the persona's voice (TEL-03). Approvals come
as Yes/No buttons only the owner's taps count for (TEL-04). Polling reconnects with backoff, and Telegram keeps
messages sent while ah-core was down for 24 h (TEL-05).
"""
from __future__ import annotations

import asyncio
import contextlib

import aiohttp
from loguru import logger

from ah.agent import phone
from ah.agent.core import day_key
from ah.config import DATA
from ah.speech import notes
from ah.voice.bridge_llm import TAG

API = "https://api.telegram.org"
SORRY = "Sorry, something went wrong on my side."


# The reply's [[emotion]] as a reaction on the user's message (Telegram's allowed set). 👀 while it works on it.
WORKING = "👀"
REACTIONS = {"neutral": "👌", "warm": "❤", "happy": "😁", "amused": "🤣", "curious": "🤔", "concerned": "🙏",
             "serious": "🫡", "sad": "😢"}


def reaction(raw_reply: str) -> str:
    """The reaction for a reply: its first emotion tag, else a plain 👍."""
    tags = [t for t in TAG.findall(raw_reply) if t in REACTIONS]
    return REACTIONS[tags[0]] if tags else "👍"


async def ask_agent(core, text: str, approve, react=None) -> str:
    """One owner message through the agent on the telegram channel (the bot and the userbot share it). `react`
    (async, an emoji) marks the message: 👀 at once, then the reply's mood when it's done."""
    out = []

    async def mark(emoji: str) -> None:
        if react:
            try:
                await react(emoji)
            except Exception as e:  # a reaction is a nicety: never the reason a reply fails
                logger.debug("Telegram reaction: {}", e)

    await mark(WORKING)
    async with contextlib.aclosing(core.agent.run(day_key("telegram"), text, "telegram")) as events:
        async for ev in events:
            if ev.type == "text_delta":
                out.append(ev.text)
            elif ev.type == "retract" and (said := "".join(out)).endswith(ev.text):  # a claim it took back
                out[:] = [said[:len(said) - len(ev.text)]]
            elif ev.type == "approval_request":
                await approve(ev.data)
            elif ev.type == "error":
                await mark("😢")
                return SORRY
    await mark(reaction("".join(out)))
    return TAG.sub("", "".join(out)).strip() or "…"


class Telegram:
    def __init__(self, core, token: str):
        self.core, self.token = core, token
        self.http: aiohttp.ClientSession | None = None
        self.status = "starting"
        self.me = ""
        self._offset_file = DATA / "telegram_offset"

    @property
    def owner(self) -> str:
        return str(self.core.cfg.telegram.owner_id or "")

    def ready(self) -> bool:
        return self.status == "ready" and bool(self.owner)

    def info(self) -> dict:
        return {"status": self.status, "bot": self.me, "owner_set": bool(self.owner)}

    async def call(self, method: str, data: dict | aiohttp.FormData | None = None, timeout: float = 30) -> dict:
        url = f"{API}/bot{self.token}/{method}"
        kw = {"data": data} if isinstance(data, aiohttp.FormData) else {"json": data or {}}
        async with self.http.post(url, timeout=aiohttp.ClientTimeout(total=timeout), **kw) as r:
            body = await r.json()
        if not body.get("ok"):
            raise RuntimeError(f"Telegram {method}: {body.get('description', r.status)}")
        return body["result"]

    async def run(self) -> None:
        self.http = aiohttp.ClientSession()
        backoff = 1
        try:
            me = await self.call("getMe")
            self.me = "@" + me.get("username", "")
        except Exception as e:
            self.status = f"error: {e}"  # a bad token: no point polling
            logger.error("Telegram: {}", e)
            return
        self.status = "ready"
        logger.info("Telegram: polling as {}", self.me)
        offset = int(self._offset_file.read_text()) if self._offset_file.exists() else 0
        while True:
            try:
                updates = await self.call("getUpdates", {"offset": offset, "timeout": 50,
                                                         "allowed_updates": ["message", "edited_message", "callback_query"]},
                                        timeout=65)
                backoff = 1
                for u in updates:
                    offset = u["update_id"] + 1
                    self._offset_file.write_text(str(offset))
                    asyncio.create_task(self._handle(u))  # an approval wait must not stall polling
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.status = f"reconnecting: {e}"
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
                self.status = "ready"

    async def close(self) -> None:
        if self.http:
            await self.http.close()

    # --- inbound ------------------------------------------------------------------------------------
    async def _handle(self, u: dict) -> None:
        try:
            if "callback_query" in u:
                await self._callback(u["callback_query"])
            elif "message" in u:
                await self._message(u["message"])
            elif "edited_message" in u and str(u["edited_message"].get("from", {}).get("id", "")) == self.owner:
                self._location(u["edited_message"])  # live location moving: update quietly
        except Exception:
            logger.exception("Telegram update {}", u.get("update_id"))

    async def _message(self, m: dict) -> None:
        sender = str(m.get("from", {}).get("id", ""))
        chat = m["chat"]["id"]
        if not self.owner:  # first contact: tell them how to claim the bot
            await self.call("sendMessage", {"chat_id": chat, "text":
                            f"Your Telegram user id is {sender}. Put it in Settings → Integrations → telegram → owner_id."})
            logger.info("Telegram: message from {} while no owner is set", sender)
            return
        if sender != self.owner:
            logger.warning("Telegram: ignored a message from {} (not the owner)", sender)
            return
        if self._location(m):
            s = phone.load()
            await self.call("sendMessage", {"chat_id": chat, "text": f"Got it: you're {s.get('place', 'away')}."
                            + ("" if self.core.cfg.phone.home else " Say \"this is home\" if it is.")})
            return
        text, spoken = m.get("text") or m.get("caption") or "", False
        doc = m.get("document") or {}
        media = (m.get("voice") or m.get("audio") or m.get("video_note") or m.get("video")
                 or (doc if str(doc.get("mime_type", "")).startswith(("audio/", "video/")) else None))
        if media and media.get("file_size", 0) > 20 * 2**20:  # the Bot API won't hand out bigger files
            await self.call("sendMessage", {"chat_id": chat, "text": "That one is over Telegram's 20 MB limit for "
                                                                     "bots; send a shorter clip?"})
            return
        if media:
            await self.call("sendChatAction", {"chat_id": chat, "action": "typing"})
            heard = await notes.transcribe(self.core, await self._download(media["file_id"]))
            text, spoken = f"{text}\n{heard}".strip(), True
        if not text:
            return
        logger.info("Telegram: message from the owner ({}, {} chars)", "voice/audio" if spoken else "text", len(text))
        await self.call("sendChatAction", {"chat_id": chat, "action": "record_voice" if spoken else "typing"})

        async def react(emoji: str) -> None:
            await self.call("setMessageReaction", {"chat_id": chat, "message_id": m["message_id"],
                                                   "reaction": [{"type": "emoji", "emoji": emoji}]})
        reply = await ask_agent(self.core, text, self.ask, react)
        await self.call("sendMessage", {"chat_id": chat, "text": reply[:4096]})
        if spoken and self.core.voice:  # TEL-03: a voice note gets one back
            await self._send_voice(chat, reply)

    def _location(self, m: dict) -> bool:
        """A shared location (or a live-location update): into the phone state. True if there was one."""
        loc = m.get("location")
        if not loc:
            return False
        phone.update(self.core.cfg, {"lat": loc.get("latitude"), "lon": loc.get("longitude")}, "telegram")
        return True

    async def _download(self, file_id: str) -> bytes:
        f = await self.call("getFile", {"file_id": file_id})
        async with self.http.get(f"{API}/file/bot{self.token}/{f['file_path']}") as r:
            return await r.read()

    # --- approvals (TEL-04) ---------------------------------------------------------------------------
    async def ask(self, approval: dict) -> None:
        """Yes/No buttons for a paused tool call; only the owner's tap resolves it."""
        buttons = [{"text": "Yes", "callback_data": f"ap:{approval['id']}:y"},
                   {"text": "No", "callback_data": f"ap:{approval['id']}:n"}]
        if approval.get("can_trust"):  # the trust ledger: approved every time lately
            buttons.append({"text": "Always", "callback_data": f"ap:{approval['id']}:a"})
        await self.call("sendMessage", {"chat_id": self.owner, "text": f"Approve? {approval['summary']}",
                                        "reply_markup": {"inline_keyboard": [buttons]}})

    async def _callback(self, q: dict) -> None:
        if str(q.get("from", {}).get("id", "")) != self.owner:
            await self.call("answerCallbackQuery", {"callback_query_id": q["id"], "text": "Not yours to approve."})
            return
        kind, aid, answer = (q.get("data") or "::").split(":", 2)
        done = kind == "ap" and self.core.agent.resolve(aid, answer in ("y", "a"), always=answer == "a")
        said = {"y": "yes", "a": "yes, and won't ask again"}.get(answer, "no")
        await self.call("answerCallbackQuery", {"callback_query_id": q["id"],
                                                "text": ("Declined" if said == "no" else "Approved") if done else "Already decided or expired."})
        if done and q.get("message"):
            msg = q["message"]
            await self.call("editMessageText", {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                                                "text": f"{msg.get('text', '')}\n→ {said}"})

    async def apply_persona(self, persona) -> None:
        """The bot's display name and description follow the persona too (its @handle can't change). Telegram
        rate-limits these, so only what changed is sent."""
        for method, field, value in (("setMyName", "name", persona.name[:64]),
                                     ("setMyShortDescription", "short_description", (persona.description or "")[:120])):
            stamp = DATA / f"telegram_{field}"
            if stamp.exists() and stamp.read_text("utf-8") == value:
                continue
            try:
                await self.call(method, {field: value})
                stamp.write_text(value, "utf-8")
                logger.info("Telegram: bot {} is now {!r}", field, value)
            except Exception as e:  # a flood wait: retried at the next switch
                logger.warning("Telegram: bot {}: {}", field, e)

    # --- outbound -----------------------------------------------------------------------------------
    async def send_owner(self, text: str, voice: bool = False, silent: bool = False) -> None:
        await self.call("sendMessage", {"chat_id": self.owner, "text": text[:4096], "disable_notification": silent})
        if voice and self.core.voice:
            await self._send_voice(self.owner, text)

    async def send_report(self, summary: str, pdf, text: str, voice: bool) -> bool:
        """Like the userbot's: voice note when away, then the PDF captioned with the summary (or the text)."""
        if voice and self.core.voice:
            await self._send_voice(self.owner, summary)
        if not pdf:
            await self.call("sendMessage", {"chat_id": self.owner, "text": f"{summary}\n\n{text}"[:4096]})
            return True
        form = aiohttp.FormData()
        form.add_field("chat_id", str(self.owner))
        form.add_field("caption", summary[:1024])
        form.add_field("document", pdf.read_bytes(), filename=pdf.name, content_type="application/pdf")
        await self.call("sendDocument", form, timeout=60)
        return True

    async def send_video(self, path: str, caption: str) -> None:
        """An animation (agent/animate.py), playable in the chat."""
        from pathlib import Path

        form = aiohttp.FormData()
        form.add_field("chat_id", str(self.owner))
        form.add_field("caption", caption[:1024])
        form.add_field("supports_streaming", "true")
        form.add_field("video", Path(path).read_bytes(), filename=Path(path).name, content_type="video/mp4")
        await self.call("sendVideo", form, timeout=120)

    async def _send_voice(self, chat, text: str) -> None:
        ogg = await notes.synthesize(self.core, text)
        form = aiohttp.FormData()
        form.add_field("chat_id", str(chat))
        form.add_field("voice", ogg.getvalue(), filename="reply.ogg", content_type="audio/ogg")
        await self.call("sendVoice", form, timeout=60)
