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
import re
import time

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


LIVE: dict = {}  # the live share in progress: until, where it last reacted (lat, lon, place, at), busy
# "You'll be back around 18:00" (2026-10-31, twice, after checking the calendar): nobody had said so.
NO_GUESS = ("Never guess where I'm going, why, or when I'll be back or leave: say only what the calendar, the "
            "weather and the map show.")


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    import math

    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


async def live_moved(core, approve, send, now: float | None = None, until: float = 0) -> str:
    """A live-location update. Arriving somewhere (the place changed) gets a reaction at once; moving on, past
    phone.live_move_km and at most every phone.live_every_min (Settings), gets one only if the agent thinks it
    matters (else it answers SKIP). Returns what was sent, "" for nothing. `until`: when the share ends, from the
    update itself, so extending it (15 min → 1 h edits the same message) or an ah-core restart mid-share still
    follows it (2026-10-30: extended to an hour, every update after the first 15 min was ignored)."""
    import time as _t

    now = now or _t.time()
    s = phone.load()
    if until > now and s.get("lat") is not None:
        if not LIVE or now > LIVE.get("until", 0):  # not followed yet: from here on
            LIVE.clear()
            LIVE.update(lat=s["lat"], lon=s["lon"], place=s.get("place", "away"), at=now)
        LIVE["until"] = until
    if not LIVE or LIVE.get("busy") or now > LIVE["until"] or s.get("lat") is None:
        logger.info("live location update: no share being followed ({})", "busy" if LIVE.get("busy") else
                    "ended" if LIVE else "none started since ah-core started")
        return ""
    place, km = s.get("place", "away"), _km(LIVE["lat"], LIVE["lon"], s["lat"], s["lon"])
    arrived = place != LIVE["place"] and place not in ("away", "unknown")
    ph = core.cfg.phone
    quiet = not arrived and (km < ph.live_move_km or now - LIVE["at"] < ph.live_every_min * 60)
    # Updates come every ~30 s: only reactions at INFO (70 "quiet" lines per trip drowned the log, 2026-10-31).
    logger.log("DEBUG" if quiet else "INFO", "live location update: {} ({:.2f} km since the last reaction, "
               "{:.0f} min ago){}", place, km, (now - LIVE["at"]) / 60, ": quiet" if quiet else ": reacting")
    if quiet:
        return ""
    LIVE.update(lat=s["lat"], lon=s["lon"], place=place, at=now, busy=True)
    try:
        from ah.agent import senses

        try:
            where = await senses.address(s["lat"], s["lon"]) or f"{s['lat']}, {s['lon']}"
        except Exception:
            where = f"{s['lat']}, {s['lon']}"
        left = max(0, round((LIVE["until"] - now) / 60))
        what = f"I just got to {place} ({where})" if arrived else f"I've moved about {km:.1f} km since you last looked, now near {where}"
        reply = await ask_agent(core, (
            f"(Live location update, {left} min of sharing left: {what}. If it matters for what's coming up (an event "
            f"and the time to get there, the weather here, something I should know nearby), tell me in one short line. "
            f"{NO_GUESS} If not, answer exactly: SKIP)"), approve)
        if reply.strip().upper().rstrip(".") in ("SKIP", "…", ""):
            return ""
        await send(reply)
        return reply
    finally:
        LIVE["busy"] = False


async def location_turn(core, live_min: int, approve, react=None) -> str:
    """The owner shared their location (live or once): the agent hears where they are and answers in context, rather
    than "Got it: you're away." Live updates after this go into the phone state quietly; arriving somewhere or
    leaving is then a place change the initiative loop can act on."""
    from ah.agent import senses

    s = phone.load()
    lat, lon, where = s.get("lat"), s.get("lon"), ""
    if lat is not None and lon is not None:
        try:
            where = await senses.address(lat, lon) or f"{lat}, {lon}"
        except Exception:  # the address is a nicety; the coordinates still are where they are
            where = f"{lat}, {lon}"
    kind = f"my live location for the next {live_min} min" if live_min else "my location"
    where = where or "no coordinates"
    if live_min and lat is not None:  # its updates over the next minutes are followed by live_moved
        import time as _t

        LIVE.clear()
        LIVE.update(until=_t.time() + live_min * 60, lat=lat, lon=lon, place=s.get("place", "away"), at=_t.time())
        kind += " (I'll keep it on: you'll see where I go)"
    hint = "" if core.cfg.phone.home else " (No home is set yet: if this looks like home, ask whether it is.)"
    return await ask_agent(core, (
        f"(I just shared {kind} with you on Telegram: {s.get('place', 'unknown')}, {where}."
        f"{hint} React briefly and usefully to where I am: what it means for what's coming up (the next event and "
        f"how long to get there, the weather here), or something worth knowing nearby. Don't just repeat the "
        f"address back. {NO_GUESS})"), approve, react)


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
                if self._location(m := u["edited_message"]):  # live location moving: followed, said when it matters
                    send = lambda t: self.call("sendMessage", {"chat_id": self.owner, "text": t[:4096]})  # noqa: E731
                    until = m.get("date", 0) + int((m.get("location") or {}).get("live_period") or 0)
                    asyncio.create_task(live_moved(self.core, self.ask, send, until=until))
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
            await self.call("sendChatAction", {"chat_id": chat, "action": "typing"})
            live = int((m.get("location") or {}).get("live_period") or 0) // 60
            await self.call("sendMessage", {"chat_id": chat, "text": (await location_turn(self.core, live, self.ask))[:4096]})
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
        elif doc or m.get("photo"):  # a document or a picture: kept, and the agent told what it is and where
            from ah.agent import documents

            f = doc or m["photo"][-1]  # the largest size of the photo
            if f.get("file_size", 0) > 20 * 2**20:
                await self.call("sendMessage", {"chat_id": chat, "text": "That file is over Telegram's 20 MB limit "
                                                                         "for bots; send it to my own account instead."})
                return
            await self.call("sendChatAction", {"chat_id": chat, "action": "typing"})
            data = await self._download(f["file_id"])
            note = await documents.keep(self.core, doc.get("file_name") or "photo.jpg", data)
            text = f"{text}\n{note}".strip()
        if not text:
            return
        if await self._answer(text, chat):
            return
        logger.info("Telegram: message from the owner ({}, {} chars)", "voice/audio" if spoken else "text", len(text))
        await self.call("sendChatAction", {"chat_id": chat, "action": "record_voice" if spoken else "typing"})

        async def react(emoji: str) -> None:
            await self.call("setMessageReaction", {"chat_id": chat, "message_id": m["message_id"],
                                                   "reaction": [{"type": "emoji", "emoji": emoji}]})
        reply = await ask_agent(self.core, text, self.ask, react)
        from ah.agent import report

        if await report.as_pdf(self.core, reply, self.send_report):
            return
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
        from ah.agent.core import approval_text
        await self.call("sendMessage", {"chat_id": self.owner, "text": f"{approval_text(approval)}\nTap a button or reply yes or no.",
                                        "reply_markup": {"inline_keyboard": [buttons]}})

    async def _answer(self, text: str, chat) -> bool:
        """A short typed (or spoken, in a voice note) yes / no answers the open approval, like the buttons. Anything
        else is a new message, and the approval stays open until it times out (denied)."""
        from ah.voice.addressing import ALWAYS, approval_answer

        ag = self.core.agent
        pend = ag.pending_approval("telegram") or ag.pending_approval("background")
        if not pend or len(text.split()) > 4 or (yes := approval_answer(text)) is None:
            return False
        always = yes and bool(ALWAYS.search(text)) and pend.risk == "outbound" and ag.trust_offer(pend.tool)
        done = ag.resolve(pend.id, yes, always=always)
        await self.call("sendMessage", {"chat_id": chat, "text": ("Approved." if yes else "Declined.") if done
                                        else "Already decided or expired."})
        return True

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
            wait = getattr(self, "_flood", {}).get(method, 0) - time.time()
            if wait > 0:  # still in Telegram's wait: asking again only gets refused (it logged one per switch)
                logger.debug("Telegram: bot {} change waits {:.0f} more min", field, wait / 60)
                continue
            try:
                await self.call(method, {field: value})
                stamp.write_text(value, "utf-8")
                logger.info("Telegram: bot {} is now {!r}", field, value)
            except Exception as e:  # a flood wait: retried at the first switch after it's over
                if m := re.search(r"retry after (\d+)", str(e)):
                    self._flood = {**getattr(self, "_flood", {}), method: time.time() + int(m[1])}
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
