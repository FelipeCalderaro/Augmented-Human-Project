"""The doctor: the agent noticing when it is itself broken, fixing what it can, and saying in plain words what the
user has to do about the rest, once. An autonomous system that degrades silently is worse than none.

Every CHECK_S: senses failing FAILS_BEFORE_TELLING times in a row, channels that dropped, voices fallen back to
stock. It reconnects the agent's Telegram account by itself; for the rest, one low-urgency message per problem
per day (notify), and a log line when it recovers.
"""
from __future__ import annotations

import asyncio
import re
import time

from loguru import logger

CHECK_S = 600
FAILS_BEFORE_TELLING = 3  # a sense refreshes every 5-30 min: three failures in a row isn't a blip

# (which senses, what the error says) -> what to tell the user. First match wins.
HINTS = [
    (("agenda", "new_events", "mail", "travel"), r"invalid_grant|401|unauthori[sz]ed|revoked",
     "The sign-in of one of your Google accounts expired or was revoked. Reconnect it in Settings → Integrations → Google."),
    (("agenda", "new_events", "mail", "travel"), r"403|insufficient|scope",
     "Google refused access to your calendar or email. Remove the account in Settings → Integrations → Google and add it again."),
    (("money",), r"LOGIN_ERROR|OUTDATED|consent|401|403",
     "A bank's Open Finance consent expired. Reconnect that bank on meu.pluggy.ai."),
    (("friends", "wishlist"), r"401|403|private",
     "Steam rejected the key, or your profile went private. Check Settings → Integrations → Steam."),
    (("anime",), r"401|invalid|expired",
     "Your AniList sign-in expired. Reconnect AniList in Settings → Integrations."),
    (("weather",), r".", "The weather service isn't answering; I'll keep trying."),
]
NAMES = {"agenda": "your calendar", "new_events": "new calendar events", "mail": "your email", "travel": "travel times",
         "money": "your bank accounts", "friends": "Steam friends", "wishlist": "your Steam wishlist",
         "anime": "your anime list", "pc": "the PC's health", "weather": "the weather"}


def hint(sense: str, error: str) -> str:
    for senses, pattern, text in HINTS:
        if sense in senses and re.search(pattern, error, re.I):
            return text
    return f"I can't read {NAMES.get(sense, sense)} right now; it's failed several times in a row ({error[:80]})."


def problems(core) -> dict[str, str]:
    """{key: what to tell the user} for everything broken right now."""
    out = {}
    for name, s in (getattr(core, "sense_status", None) or {}).items():
        if not s.get("ok") and s.get("fails", 0) >= FAILS_BEFORE_TELLING:
            out[f"sense:{name}"] = hint(name, s.get("said", ""))
    tg, ub, dc = (getattr(core, k, None) for k in ("telegram", "userbot", "discord"))
    if tg and str(getattr(tg, "status", "")).startswith("error"):
        out["telegram"] = "My Telegram bot can't log in (the token was likely revoked). Paste a new one from @BotFather in Settings → Integrations."
    if ub and str(getattr(ub, "status", "")).startswith("error"):
        out["userbot"] = "My Telegram account lost its connection and reconnecting didn't help. Check Settings → Integrations → Telegram account."
    if ub and getattr(ub, "status", "") == "login needed":
        out["userbot"] = "My Telegram account was logged out. Log it in again in Settings → Integrations → Telegram account."
    if dc and str(getattr(dc, "status", "")).startswith(("error", "login")):
        out["discord"] = "My Discord bot can't connect (the token may have been reset). Check Settings → Integrations → Discord."
    voice = getattr(core, "voice", None)
    try:
        tts = voice.engines.describe() if voice else {}
    except Exception:
        tts = {}
    if any("stock" in str(d) for lang, d in tts.items() if lang.startswith("en")):
        out["voice"] = "I'm speaking with a stock voice: the persona's cloned voice didn't load. Settings → Speech shows why."
    return out


class Doctor:
    def __init__(self, core):
        self.core = core
        self.told: dict[str, float] = {}  # problem -> when the user was told (once a day per problem)
        self.retried: dict[str, float] = {}

    async def heal(self, found: dict[str, str]) -> None:
        """What it can fix itself: reconnect the Telegram account (at most every 30 min)."""
        ub = getattr(self.core, "userbot", None)
        if "userbot" in found and ub and str(ub.status).startswith("error") and \
                time.time() - self.retried.get("userbot", 0) > 1800:
            self.retried["userbot"] = time.time()
            logger.info("doctor: reconnecting the Telegram account")
            await ub.run()
            if ub.ready():
                found.pop("userbot")

    async def check(self, now: float | None = None) -> list[str]:
        """One round; returns the messages sent (for tests and logs)."""
        from ah.agent import desk

        from ah import flow

        now = now or time.time()
        found = problems(self.core)
        flow.emit("doctor", "doctor", f"{len(found)} problem(s)" if found else "all healthy", ok=not found)
        await self.heal(found)
        for key in [k for k in self.told if k not in found]:
            logger.info("doctor: {} recovered", key)
            del self.told[key]
        sent = []
        for key, text in found.items():
            if now - self.told.get(key, 0) > 86400:
                self.told[key] = now
                logger.warning("doctor: {}: {}", key, text)
                flow.emit("doctor", "notify", key, ok=False)
                await desk.notify(self.core, text, "low")
                sent.append(text)
        return sent

    async def run(self) -> None:
        await asyncio.sleep(CHECK_S)  # let everything start first
        while True:
            try:
                await self.check()
            except Exception:
                logger.exception("doctor")
            await asyncio.sleep(CHECK_S)
