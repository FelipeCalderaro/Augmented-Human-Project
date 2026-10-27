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


def _age(ts: float | None) -> str:
    if not ts:
        return "never"
    m = round((time.time() - ts) / 60)
    return "just now" if m < 1 else f"{m} min ago" if m < 120 else f"{m / 60:.0f} h ago"


async def self_check(core) -> str:
    """"How's your status?": the whole system, live, in one report: model, plug-in modules, senses, ways in and out,
    voices, and the token budget today and this week (with what it would cost on a paid model)."""
    from ah.agent import budget, context, phone

    cfg, out = core.cfg, []
    out.append(f"Model: {core.agent.model} on {budget.RUNTIMES.get(cfg.llm.backend, cfg.llm.backend)}"
               + (f" ({core.llm_status})" if getattr(core, "llm_status", "") else "") + ".")
    if hub := getattr(core, "hub", None):
        mods = [f"{s['name']} {'ok, ' + str(len(s['tools'])) + ' tools' if s['status'] == 'ok' else s['status']}"
                + (f" ({s['error'][:60]})" if s.get("error") else "") for s in hub.status()]
        out.append(f"Modules (MCP), {sum(s['status'] == 'ok' for s in hub.status())}/{len(mods)} up: " + "; ".join(mods) + ".")
    out.append(f"Own tools: {len(core.agent.tools)}" + (f", {len(cfg.agent.disabled_tools)} switched off" if cfg.agent.disabled_tools else "") + ".")
    senses = getattr(core, "sense_status", None) or {}
    if senses:
        bad = [f"{n} failing ({s.get('said', '')[:60]})" for n, s in senses.items() if not s.get("ok")]
        good = [f"{n} ({_age(s.get('at'))})" for n, s in senses.items() if s.get("ok")]
        out.append(f"Senses: {len(good)} ok" + (f": {', '.join(good)}" if good else "") + (f". Failing: {'; '.join(bad)}" if bad else "") + ".")
    ph = phone.state(cfg)
    out.append(f"Phone: {'stale' if ph.get('stale') else 'fresh'}, last report {ph.get('age_min', '?')} min ago, place {ph.get('place')}.")
    voice = getattr(core, "voice", None)
    ins = [f"voice {'in the room' if voice and voice.session else 'not connected'}" + (" (muted)" if voice and voice.muted else "")]
    for k, label in (("userbot", "Telegram account"), ("telegram", "Telegram bot"), ("discord", "Discord")):
        if x := getattr(core, k, None):
            ins.append(f"{label} {getattr(x, 'status', '?')}")
    out.append("Channels: " + "; ".join(ins) + ".")
    try:
        tts = voice.engines.describe() if voice else {}
        out.append("Voices: " + "; ".join(f"{lang}: {d}" for lang, d in tts.items()) + "." if tts else "Voices: none loaded.")
    except Exception:
        pass
    if reach := context.reach_line(core):
        out.append(reach)
    try:
        today, week = budget.summary(1), budget.summary(7)
        t, w = today["totals"], week["totals"]
        top = max(today["by_source"].items(), key=lambda kv: kv[1]["input"] + kv[1]["output"], default=(None, None))[0]
        sonnet = next((p for p in week["paid"] if "Sonnet" in p["model"]), None)
        out.append(f"Tokens today: {t['input']:,} in, {t['output']:,} out over {t['requests']} requests "
                   f"({today['cache_hit_pct']}% of input from cache, {t['tok_s']} tok/s)"
                   + (f"; most went to {top}" if top else "") + f". This week: {w['input']:,} in, {w['output']:,} out. "
                   f"GPU time today {today['local']['gen_hours']} h."
                   + (f" On {sonnet['model']} this pace would be about ${sonnet['month']:.2f}/month "
                      f"(${sonnet['month_cached']:.2f} with caching)." if sonnet else ""))
    except Exception as e:
        out.append(f"Budget: couldn't read the usage log ({e}).")
    found = problems(core)
    out.append("Problems: " + (" ".join(found.values()) if found else "none found."))
    return "\n".join(out)


def tools(core) -> list:
    from ah.agent.tools import Tool

    async def run_self_check() -> str:
        return await self_check(core)

    from pydantic import BaseModel, Field

    class Fresh(BaseModel):
        reason: str = Field(description="Why: what you were stuck on, or that they asked to start over")

    async def fresh_start(reason: str) -> str:  # the clearing itself happens in the run (core.py): it knows the session
        return ("Started fresh: the earlier conversation in this channel is cleared (your memory, goals and plans "
                "stay). Now handle their latest message on its own merits, with the right tool.")

    return [Tool("fresh_start", "Clear this conversation's history and start over (memory, goals, the board and "
                 "schedules stay). Use it when they ask you to clear or reset your context or start fresh, or when you "
                 "notice you're going in circles: repeating yourself, stuck on an old detail, or not calling the tool "
                 "a request plainly needs.", fresh_start, Fresh),
            Tool("self_check", "A thorough check of yourself, live: the model, every plug-in module (MCP), senses, "
                 "phone, channels in and out, voices, and token usage today and this week (in/out, cache, what it "
                 "would cost on a paid model), plus anything broken. Use it whenever they ask how you are, your "
                 "status, whether everything works, or how many tokens you use.", run_self_check)]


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
