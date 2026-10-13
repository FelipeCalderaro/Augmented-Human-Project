"""Voice session (6.1): ah-core joins room `ah` (config) as participant `agent` and runs one AgentSession in-process
(VP-07), with local plugins only (VP-06). Lives as long as ah-core; rejoins if livekit-server restarts (VP-04).

Phase 1 shortcuts, each replaced later by the component the spec names:
  turn detection  "vad" endpointing        -> SmartTurnController in manual mode (6.6)
  interruptions   LiveKit "vad" mode       -> InterruptController with speaker check (6.13)
  addressing      everything is addressed  -> AddressingGate (6.7)
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

from livekit import api, rtc
from livekit.agents import Agent as LKAgent
from livekit.agents import AgentSession
from livekit.agents.voice import room_io
from livekit.plugins import silero
from loguru import logger

from ah.agent.core import Agent
from ah.config import Config
from ah.speech.tts_engine import TTS as Engines
from ah.voice.bridge_llm import TAG, AgentBridgeLLM
from ah.speech.asr import NemotronASR
from ah.voice.stt_nemotron import NemotronSTT
from ah.voice.tts_plugin import PersonaTTS

AGENT_IDENTITY = "agent"
DESK_IDENTITY = "desk"
SESSION_ID = "desktop-voice"


def mint_token(key: str, secret: str, room: str, identity: str, name: str, agent: bool = False) -> str:
    t = (api.AccessToken(key, secret).with_identity(identity).with_name(name)
         .with_grants(api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True,
                                      can_publish_data=True, can_update_own_metadata=True)))
    if agent:
        t = t.with_kind("agent")
    return t.to_jwt()


def _default_language(cfg: Config) -> str:
    lang = cfg.general.language
    return lang if lang != "auto" else cfg.general.languages[0]


def _bcp47(lang: str) -> str:
    lang = lang.lower()
    return "pt-BR" if lang.startswith("pt") else "en-US" if lang.startswith("en") else lang


class _Keep(dict):
    def __missing__(self, key):  # unknown {placeholders} stay as written
        return "{" + key + "}"


def fill(line: str, **values) -> str:
    return line.format_map(_Keep(values)).replace(" ,", ",").replace(", .", ".").strip()


async def make_greeting(agent: Agent, cfg: Config, lines: str, situation: str, fallback: list[str], **values) -> str:
    """A configured line (alternatives separated by |) or, when none is set, one in the persona's own words;
    `fallback` if the LLM doesn't answer within 4 s. {name}, {user} and `values` are filled in."""
    import random

    values = {"name": agent.persona.name, "user": cfg.general.user_name, **values}
    options = [line.strip() for line in lines.split("|") if line.strip()]
    if options:
        return fill(random.choice(options), **values)
    try:
        text = await asyncio.wait_for(agent.one_line(
            f"({situation} One short spoken sentence, in your own words and in character. "
            "Vary the wording from time to time; don't ask a question.)"), 4.0)
    except Exception as e:
        logger.debug("greeting from the LLM failed ({}); using a fixed line", e)
        text = ""
    return TAG.sub("", text).strip().strip('"') or fill(random.choice(fallback), **values)


class VoiceSession:
    def __init__(self, cfg: Config, agent: Agent, engines: Engines, lk_key: str, lk_secret: str):
        self.cfg, self.agent, self.engines = cfg, agent, engines
        self.lk_key, self.lk_secret = lk_key, lk_secret
        self.lang = _default_language(cfg)  # the reply voice's language until speech says otherwise
        self.muted = False
        self.in_discord = False  # in a Discord voice call: desk mic off (set_mic)
        self.agent_state = "idle"
        self.user_speaking = False
        self.working = False  # a tool is running (6.8 `working`)
        self._last_greet = -1e9
        self.ui ={"focused": False, "ptt": False}  # AVT-06, consumed by addressing in Phase 4
        self.room: rtc.Room | None = None
        self.session: AgentSession | None = None
        self.vad = silero.VAD.load(min_speech_duration=cfg.vad.min_speech_duration,
                                   min_silence_duration=cfg.vad.min_silence_duration,
                                   activation_threshold=cfg.vad.activation_threshold,
                                   prefix_padding_duration=cfg.vad.prefix_padding, force_cpu=True)
        self.asr = NemotronASR(cfg)  # shared with offline transcription (ASR-07)
        self.asr.set_names(agent.persona.name, agent.persona.name_aliases)
        self.stt = NemotronSTT(self.asr, self.vad, on_language=lambda l: setattr(self, "lang", _bcp47(l)))
        self.bridge = AgentBridgeLLM(agent, SESSION_ID, on_emotion=lambda e: self.event("emotion", name=e, intensity=1.0))
        self.tts = PersonaTTS(engines, lang=lambda: self.lang, split_clauses=cfg.tts.split_clauses)
        self.bridge.on_tool = self._on_tool

    async def run(self) -> None:
        while True:
            try:
                await self._run_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("voice session: {}; rejoining", e)
            await asyncio.sleep(1)  # VP-04: rejoin within 2 s

    async def _run_once(self) -> None:
        room = rtc.Room()
        disconnected = asyncio.Event()
        room.on("disconnected", lambda *_: disconnected.set())
        token = mint_token(self.lk_key, self.lk_secret, self.cfg.livekit.room, AGENT_IDENTITY, self.agent.persona.name, agent=True)
        await room.connect(self.cfg.livekit.url, token)
        self.room = room
        self._register_rpcs(room)
        logger.info("joined room {} as {}", self.cfg.livekit.room, AGENT_IDENTITY)

        session = AgentSession(
            stt=self.stt,
            vad=self.vad, llm=self.bridge, tts=self.tts,
            turn_handling={
                "turn_detection": "vad",  # explicit: the default is LiveKit's cloud detector (VP-06)
                "endpointing": {"min_delay": 0.2, "max_delay": self.cfg.turn.max_silence_ms / 1000},
                "interruption": {
                    # Until speaker check (6.4) exists, anything audible can interrupt: residual echo of
                    # the persona's own voice, a cough, the TV. So: half a second of speech, at least one
                    # transcribed word, and resume when no words follow (a false interruption).
                    "mode": "vad", "min_duration": self.cfg.bargein.min_speech_ms / 1000,
                    "min_words": self.cfg.bargein.min_words,
                    "resume_false_interruption": True, "false_interruption_timeout": 1.5,
                },
                "preemptive_generation": {"enabled": self.cfg.speculation.preemptive_generation,
                                          "preemptive_tts": self.cfg.speculation.preemptive_tts},
            },
            tts_text_transforms=None,  # our normalizer runs per chunk in PersonaTTS (CHK-04)
            user_away_timeout=None,
        )
        self.session = session
        session.on("agent_state_changed", lambda ev: (logger.debug("agent {}", ev.new_state),
                                                      self._set_state(agent=ev.new_state)))
        session.on("user_state_changed", lambda ev: (logger.debug("user {}", ev.new_state),
                                                     self._set_state(user=ev.new_state)))
        # Debug only: transcripts of unaddressed speech must not be kept (ADDR-04).
        session.on("user_input_transcribed", self._on_transcript)
        session.on("error", lambda ev: logger.error("session error: {}", ev.error))
        session.on("metrics_collected", lambda ev: _write_metrics(self.cfg, ev.metrics))
        await session.start(
            agent=LKAgent(instructions="(persona lives in ah-agent)"),
            room=room,
            room_options=room_io.RoomOptions(participant_identity=DESK_IDENTITY, close_on_disconnect=False),
        )
        self.set_mic()  # a rejoin keeps the mute / Discord state
        # Greet when the desk joins, and right away if it was already in the room when the agent came up.
        room.on("participant_connected",
                lambda p: asyncio.ensure_future(self._greet()) if p.identity == DESK_IDENTITY else None)
        if any(p.identity == DESK_IDENTITY for p in room.remote_participants.values()):
            asyncio.ensure_future(self._greet())
        try:
            await disconnected.wait()
        finally:
            self.session = None
            await session.aclose()
            await room.disconnect()

    # Gender-neutral on purpose: the persona and the user can be anyone.
    GREETINGS = {
        "en": ["Welcome back, {user}. I'm ready.", "Welcome back, {user}. Ready when you are.",
               "Good to have you back, {user}. I'm ready.", "There you are, {user}. I'm ready."],
        "pt": ["Que bom ter você de volta, {user}. Tudo pronto.", "De volta, {user}? Tudo pronto por aqui.",
               "Oi de novo, {user}. Quando quiser, é só falar."],
    }
    BOOT_GREETINGS = {
        "en": ["Hi, {user}. I'm up and ready.", "Morning, {user}. All systems ready.", "I'm here, {user}. Ready when you are."],
        "pt": ["Oi, {user}. Tudo pronto por aqui.", "Cheguei, {user}. Quando quiser, é só falar."],
    }

    async def _greet(self) -> None:
        """A hello on the first connection after ah-core starts, "welcome back" on later ones: configured lines
        or the persona's own words, in its voice. Not part of any conversation's history; skipped within the
        cooldown, and never spoken over anyone."""
        import time as _t

        g = self.cfg.general
        if not g.greet_on_connect or _t.monotonic() - self._last_greet < g.greeting_cooldown_s:
            return
        boot = self._last_greet < 0
        self._last_greet = _t.monotonic()
        await asyncio.sleep(1.0)  # let the desk's audio tracks connect first
        lang = self.lang.split("-")[0]
        user = g.user_name or "the user"
        if boot:
            text = await make_greeting(self.agent, self.cfg, g.boot_greeting,
                                       f"You just started up and {user} is at the desk. Greet them and say you're ready.",
                                       self.BOOT_GREETINGS.get(lang, self.BOOT_GREETINGS["en"]))
        else:
            text = await make_greeting(self.agent, self.cfg, g.return_greeting,
                                       f"{user} just connected again after being away. Welcome them back and say you're ready.",
                                       self.GREETINGS.get(lang, self.GREETINGS["en"]))
        for _ in range(50):  # wait up to 5 s for silence
            if self.session and self.agent_state not in ("speaking", "thinking") and not self.user_speaking:
                break
            await asyncio.sleep(0.1)
        if self.session and not (self.muted or self.in_discord):
            logger.info("greeting: {}", text)
            self.session.say(text, allow_interruptions=True, add_to_chat_ctx=False)

    def set_mic(self, muted: bool | None = None, discord: bool | None = None) -> None:
        """The desk mic is off when the user muted it or while the persona is in a Discord call (she hears
        them there; the desk mic would hear the call's audio a second time)."""
        if muted is not None:
            self.muted = muted
        if discord is not None:
            self.in_discord = discord
        off = self.muted or self.in_discord
        if self.session:
            self.session.input.set_audio_enabled(not off)
            if self.muted:  # not for Discord: the reply saying "joined" is the run that joined
                self.session.interrupt()
        self._set_state()

    def apply_language(self, cfg: Config) -> None:
        """General → Language changed: recognition and the reply voice follow from the next utterance."""
        self.cfg = cfg
        self.asr.set_language(cfg.general.language)
        self.lang = _default_language(cfg)

    async def apply_persona(self, persona) -> None:
        """Hot switch. The agent already uses the new persona; here the ears and the voice follow."""
        if self.session:
            self.session.interrupt()  # on the event loop: never finish a sentence in the old voice
        self.asr.set_names(persona.name, persona.name_aliases)
        await asyncio.to_thread(self.engines.set_persona, persona)  # a new voice may need cloning: seconds

    def _on_tool(self, kind: str, data: dict) -> None:
        """BR-04: tool activity becomes the `working` look and a caption on the avatar."""
        tool = data.get("tool", "")
        label = tool.split("__", 1)[-1].replace("_", " ")
        if kind == "tool_started":
            self.working = True
            self.event("tool", phase="start", tool=tool, label=label)
        else:
            self.working = False
            self.event("tool", phase="end", tool=tool, label=label, ok=data.get("ok"))
        self._set_state()

    def _on_transcript(self, ev) -> None:
        # Debug only: transcripts of unaddressed speech must not be kept (ADDR-04).
        logger.debug("heard ({}, final={}): {}", ev.language, ev.is_final, ev.transcript)
        if not ev.is_final and ev.transcript and self.cfg.speculation.prefill and not (self.muted or self.in_discord):
            # SPEC-01: warm the voice slot with his words while he is still talking. Interims arrive at
            # most every 560 ms, inside SPEC-02's rate cap; a newer prefill replaces a pending one.
            self.agent.prefill(SESSION_ID, ev.transcript)

    # --- room primitives (7.1) -------------------------------------------------------------------
    def _set_state(self, agent: str | None = None, user: str | None = None) -> None:
        if agent:
            self.agent_state = agent
        if user:
            self.user_speaking = user == "speaking"
        state = ("muted" if self.muted or self.in_discord else "speaking" if self.agent_state == "speaking"
                 else "working" if self.working
                 else "thinking" if self.agent_state == "thinking"
                 else "listening" if self.user_speaking else "idle")
        if self.room and self.room.isconnected():
            asyncio.ensure_future(self.room.local_participant.set_attributes({"ah.state": state}))

    def event(self, kind: str, **payload) -> None:
        """One JSON line on the `ah.events` text stream (7.1)."""
        if self.room and self.room.isconnected():
            asyncio.ensure_future(self.room.local_participant.send_text(
                json.dumps({"type": kind, **payload}), topic="ah.events"))

    def _register_rpcs(self, room: rtc.Room) -> None:
        lp = room.local_participant

        async def control(data: rtc.RpcInvocationData) -> str:
            cmd = data.payload.strip().strip('"')
            if cmd in ("mute", "unmute"):
                self.set_mic(muted=cmd == "mute")
            elif cmd == "stop" and self.session:  # BRG-05
                self.session.interrupt()
            elif cmd == "new_conversation":  # AG-13
                self.agent.new_session(SESSION_ID)
            else:
                return json.dumps({"ok": False, "error": f"unknown command {cmd!r}"})
            return json.dumps({"ok": True})

        async def focus(data: rtc.RpcInvocationData) -> str:
            self.ui["focused"] = bool(json.loads(data.payload or "{}").get("focused"))
            return "{}"

        async def ptt(data: rtc.RpcInvocationData) -> str:
            self.ui["ptt"] = bool(json.loads(data.payload or "{}").get("down"))
            return "{}"

        async def ignore(data: rtc.RpcInvocationData) -> str:
            return "{}"

        lp.register_rpc_method("ah.control", control)
        lp.register_rpc_method("ah.focus", focus)
        lp.register_rpc_method("ah.ptt", ptt)
        lp.register_rpc_method("ah.click", ignore)
        lp.register_rpc_method("ah.audio_out", ignore)


def _write_metrics(cfg: Config, metrics) -> None:
    # ponytail: raw LiveKit metrics per stage; the joined per-turn record of 9.3 comes with ah-bench latency.
    d = Path(os.path.expandvars(cfg.general.data_dir)) / "metrics"
    d.mkdir(parents=True, exist_ok=True)
    rec = metrics.model_dump(mode="json") if hasattr(metrics, "model_dump") else {"repr": repr(metrics)}
    with open(d / f"turns-{time.strftime('%Y-%m-%d')}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
