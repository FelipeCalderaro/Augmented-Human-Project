"""Speech-to-speech testbed (s2s.enabled): MiniCPM-o 4.5 answers desk-voice turns end to end, from the user's
audio, in the persona's cloned voice and character, so laughter, tone and timing aren't lost to text in between.

Frontend/backend split: it has no tools and no memory, so for anything that needs one (an action, a lookup, a fact
it isn't sure of, the date) it answers only HANDOFF, and the turn goes to the agent like any other. Both sides
share one history: its turns are noted in the agent's conversation, and after a handoff its own conversation is
restarted from that history, so neither loses what the other said.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import AsyncIterator
from pathlib import Path

import numpy as np
from livekit import rtc
from loguru import logger

from ah.config import ROOT, Config
from ah.persona import Persona, render

OUT_RATE = 24000
HANDOFF = re.compile(r"^\W*hand\W*off", re.I)
DECIDE_CHARS = 8  # enough reply text to tell an answer from HANDOFF
DECIDE_TIMEOUT_S = 8.0  # no decision by then: the agent answers instead

RULES = """
# Speaking here
You are speaking out loud, in a live conversation. Keep replies short and natural: one to three sentences.
Always speak English, whatever language you hear.

You cannot use tools, look anything up, remember things or change anything on the PC here. When the user asks you
to do something (a reminder, the calendar, the weather, a message, Discord, music, anything on the PC, their anime
list), asks you to look something up, asks about today's date or time, or asks anything you can't answer with
certainty, reply with exactly one word and nothing else: HANDOFF
Otherwise, just talk, as yourself.
"""


def system_text(persona: Persona, user_name: str, history: list[tuple[str, str]]) -> str:
    """The persona's character plus the rules above, and the conversation so far (both sides' turns)."""
    text = render(persona.soul, persona, user_name) + "\n" + RULES
    if history:
        text += "\n# The conversation so far\n" + "\n".join(
            f"{user_name or 'User'}: {c}" if r == "user" else f"You: {c}" for r, c in history)
    return text


# Turns that need the agent, decided from the transcript before the speech model sees them: asked to HANDOFF by its
# prompt alone, it once answered "what's on my calendar tomorrow?" with a made-up meeting. ponytail: keywords, not a
# classifier; its own HANDOFF stays as the second net for what they miss.
NEEDS_AGENT = re.compile(
    r"\b(remind|reminder|schedule|calendar|agenda|meeting|appointment|alarm|timer|weather|forecast|news|today|"
    r"tomorrow|tonight|yesterday|date|time|o'?clock|send|message|text|greet|call|discord|telegram|join|leave|"
    r"play|pause|skip|music|song|spotify|volume|open|close|launch|start|stop|search|look (?:it |that )?up|google|"
    r"find|check|anime|manga|anilist|list|note|notes|remember|forget|memory|file|folder|email|mail|price|cost|"
    r"how much|score|who won|latest|lembr|amanhã|hoje|horas|tempo|clima|mand[ae]|envi[ae]|toca|abr[ae]|"
    r"procur|pesquis)\b", re.I)


def needs_agent(transcript: str) -> bool:
    """An action, a lookup, the date or time, the user's own data: the agent's tools, not chat."""
    return bool(NEEDS_AGENT.search(transcript))


def decide(text: str, done: bool) -> str | None:
    """'handoff', 'speak', or None while the reply's first words can't tell yet."""
    t = text.strip()
    if HANDOFF.match(t) or (done and not t):
        return "handoff"
    if len(t) >= DECIDE_CHARS or done:
        return "speak"
    return None


class S2S:
    def __init__(self, cfg: Config):
        self.cfg, self.url = cfg, cfg.s2s.url.rstrip("/")
        self.proc: subprocess.Popen | None = None
        self.ready = False
        self.status = "loading"  # Settings rail: loading | ready | failed: <why>; and `last`, the latest turn's route
        self.last = ""
        self.reset = True  # the next turn restarts its conversation (start, persona switch, a broken turn)
        self.persona = ""  # whose conversation it holds
        self.synced = 0  # newest agent message id it has seen (said itself, or caught up on as context)
        threading.Thread(target=self._start, daemon=True, name="s2s").start()

    def _start(self) -> None:
        try:
            if not self._healthy():
                home = ROOT / "runtime" / "minicpmo"
                py = home / ".venv" / "Scripts" / "python.exe"
                if not py.exists():
                    raise RuntimeError("MiniCPM-o not installed: run deploy\\setup-s2s.ps1")
                log = Path(os.path.expandvars(self.cfg.general.data_dir)) / "logs" / "s2s.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                cmd = [str(py), str(Path(__file__).parents[1] / "speech" / "s2s_sidecar.py"),
                       "--model-dir", str(self.cfg.models_root / self.cfg.s2s.model),
                       "--port", self.url.rsplit(":", 1)[1], "--quant", self.cfg.s2s.quant]
                logger.info("s2s: starting MiniCPM-o sidecar, log {}", log)
                with open(log, "ab") as f:
                    self.proc = subprocess.Popen(cmd, cwd=home, stdout=f, stderr=subprocess.STDOUT,
                                                 creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
                deadline = time.monotonic() + 900
                while not self._healthy():
                    if self.proc.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError(f"MiniCPM-o sidecar didn't start (logs\\s2s.log)")
                    time.sleep(2)
            self.ready, self.status = True, "ready"
            logger.info("s2s: MiniCPM-o ready; desk voice turns go to it first")
        except Exception as e:
            self.status = f"failed: {e}"
            logger.warning("s2s: {}; the agent answers every turn", e)

    def _healthy(self) -> bool:
        try:
            with urllib.request.urlopen(self.url + "/health", timeout=2) as r:
                return r.status == 200
        except OSError:
            return False

    async def turn(self, pcm16k: np.ndarray, system: str, ref_wav: Path,
                   context: list[tuple[str, str]] = ()) -> "Reply | None":
        """Sends the user's turn, after `context` (what was said elsewhere since its last turn); returns the reply
        once its first words show it isn't a HANDOFF, else None."""
        import aiohttp

        body = {"system": system, "ref_wav": str(ref_wav), "reset": self.reset,
                "context": [{"role": r, "text": t} for r, t in context],
                "audio": base64.b64encode((np.clip(pcm16k, -1, 1) * 32767).astype("<i2").tobytes()).decode()}
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_read=30))
        try:
            resp = await session.post(self.url + "/turn", json=body)
            resp.raise_for_status()
            lines = resp.content.__aiter__()
            first, text = [], ""
            async with asyncio.timeout(DECIDE_TIMEOUT_S):
                while True:
                    msg = json.loads(await anext(lines, b'{"done": true}'))
                    if "error" in msg:
                        raise RuntimeError(msg["error"])
                    done = bool(msg.get("done"))
                    if not done:
                        first.append(msg)
                        text += msg.get("text", "")
                    verdict = decide(text, done)
                    if verdict:
                        break
        except BaseException as e:
            await session.close()
            self.reset = True
            if isinstance(e, TimeoutError):
                logger.info("s2s: no reply within {:.0f} s; the agent answers", DECIDE_TIMEOUT_S)
                return None
            if not isinstance(e, (asyncio.CancelledError, KeyboardInterrupt)):
                logger.warning("s2s: turn failed ({}); handing it to the agent", e)
                return None
            raise
        if verdict == "handoff":
            resp.close()
            await session.close()  # closing stops the sidecar's reply (and it restarts its conversation)
            logger.info("s2s: it handed the turn to the agent")
            return None
        return Reply(self, session, resp, lines, first, text, done)


class Reply:
    """A reply being spoken: its audio as LiveKit frames, its text so far. Closing it stops the sidecar."""

    def __init__(self, s2s: S2S, session, resp, lines, first: list[dict], text: str, done: bool):
        self.s2s, self.session, self.resp, self.lines = s2s, session, resp, lines
        self.first, self.text, self.done = first, text, done

    async def frames(self) -> AsyncIterator[rtc.AudioFrame]:
        step = OUT_RATE // 50  # 20 ms frames (AUD-05)
        rest = np.zeros(0, np.int16)
        try:
            pending = list(self.first)
            while True:
                if pending:
                    msg = pending.pop(0)
                elif self.done:
                    break
                else:
                    msg = json.loads(await anext(self.lines, b'{"done": true}'))
                    if msg.get("done") or "error" in msg:
                        self.done = True
                        continue
                    self.text += msg.get("text", "")
                pcm = np.concatenate([rest, np.frombuffer(base64.b64decode(msg.get("audio", "")), "<i2")])
                cut = len(pcm) - len(pcm) % step
                for i in range(0, cut, step):
                    yield rtc.AudioFrame(pcm[i:i + step].tobytes(), OUT_RATE, 1, step)
                rest = pcm[cut:]
            if len(rest):
                yield rtc.AudioFrame(rest.tobytes(), OUT_RATE, 1, len(rest))
        finally:
            self.s2s.reset = not self.done  # barged in: its conversation stopped mid-reply
            await self.session.close()

    def spoken_text(self) -> str:
        return re.sub(r"\s+", " ", self.text).strip()
