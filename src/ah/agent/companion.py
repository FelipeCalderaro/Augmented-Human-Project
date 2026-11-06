"""Proactive companion: now and then she opens a conversation herself, at the desk. The opener goes into the
voice conversation's history, so the user's answer continues it, and the conversation window opens so they can
answer without her name."""
from __future__ import annotations

import asyncio
import random
import time

from loguru import logger

from ah.agent import memory
from ah.voice.bridge_llm import TAG


def quiet(hours: str, hour: int) -> bool:
    """"23-08": quiet from 23:00 to 07:59 (wraps midnight); "13-14" is one hour; "" never."""
    if not hours.strip():
        return False
    start, end = (int(x) for x in hours.split("-"))
    return start <= hour < end if start < end else hour >= start or hour < end


def due(core, now: float) -> bool:
    c, voice = core.cfg.companion, core.voice
    if not (c.enabled and voice and voice.session) or core.profile == "game" or voice.muted or voice.in_discord:
        return False
    if quiet(c.quiet_hours, time.localtime().tm_hour) or voice.away():
        return False
    if voice.user_speaking or voice.agent_state not in ("idle", "listening") or voice.window_open():
        return False
    # The Mood and the act level: quiet or act 0 never opens a conversation; playful / a high act level do it sooner.
    from ah.agent import mood

    agent = getattr(core, "agent", None)
    mode = agent.mode() if agent is not None and hasattr(agent, "mode") else (
        core.cfg.general.mode if core.cfg.general.mode in mood.NOTES else "focused")
    pace = mood.pacing(core.cfg, mode)
    if mode == "quiet" or pace["daily_max"] == 0:
        return False
    gap = c.min_gap_minutes * pace["cooldown_min"] / max(1e-6, core.cfg.autonomy.cooldown_min)
    idle = now - max(voice.last_owner_voice, voice.last_spoke)
    return (idle > c.idle_minutes * 60 * (0.6 if mode == "playful" else 1) and now - core.last_opener > gap * 60
            and (random.random() < c.chance or bool(memory.due_loops())))  # ALV-03: a follow-up doesn't wait


async def run(core) -> None:
    from ah.voice.session import SESSION_ID

    while True:
        await asyncio.sleep(300)
        try:
            if not due(core, time.monotonic()):
                continue
            core.last_opener = time.monotonic()
            user = core.cfg.general.user_name or "the user"
            loop = next(iter(memory.due_loops()), "")
            topic = (f"follow up on this, which you noted earlier: {loop[2:]}" if loop else
                     "check in, share a thought, or bring up something you remember about them or that you were curious about")
            text = await core.agent.one_line(
                f"(Nobody has said anything for a while; {user} is at the PC. It's {time.strftime('%A %H:%M')}. "
                f"Start a short, natural conversation with {user} as yourself, the way a companion would: {topic}. "
                "One or two spoken sentences; you may ask a question. Don't say you were asked to start a conversation.)",
                max_tokens=80)
            text = TAG.sub("", text).strip().strip('"')
            if not text:
                continue
            if loop:
                memory.drop_loop(loop)  # raised once is enough (ALV-03)
            core.agent.note(SESSION_ID, "assistant", text)  # their answer continues this conversation
            core.voice.say_proactive(text)
            logger.info("companion: started a conversation: \"{}\"", text)
        except Exception as e:
            logger.warning("companion: {}", e)
