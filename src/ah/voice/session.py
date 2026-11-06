"""Voice session (6.1): ah-core joins room `ah` (config) as participant `agent` and runs one AgentSession in-process
(VP-07), with local plugins only (VP-06). Lives as long as ah-core; rejoins if livekit-server restarts (VP-04).

Turn detection: Smart Turn v3.2 as LiveKit's streaming turn detector (6.6), "vad" endpointing if the model is
missing. Speaker check (6.4): a verdict per speech segment from the first 800 ms. Addressing (6.7): every
committed turn passes `on_turn`, which drops what isn't meant for the persona (StopResponse keeps it out of the
context and out of the agent, ADDR-04). Interruptions (6.13): LiveKit's automatic barge-in is off; this class
interrupts on sustained owner speech or a stop word, never on backchannels or the persona's own echo (AEC-03).
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from livekit import api, rtc
from livekit.agents import Agent as LKAgent
from livekit.agents import AgentSession
from livekit.agents.llm import StopResponse
from livekit.agents.voice import room_io
from livekit.plugins import silero
from loguru import logger

from ah.agent.core import Agent
from ah.config import DATA, Config
from ah.speech.asr import NemotronASR
from ah.speech.phrases import PhraseCache
from ah.speech.tts_engine import TTS as Engines
from ah.voice import addressing as addr
from ah.voice.bridge_llm import TAG, AgentBridgeLLM
from ah.voice.s2s import S2S, needs_agent, system_text
from ah.voice.stt_nemotron import NemotronSTT
from ah.voice.tts_plugin import PersonaTTS

AGENT_IDENTITY = "agent"
DESK_IDENTITY = "desk"
SESSION_ID = "desktop-voice"
ENROLL_PHRASES = {  # SPK-01: ten prompted phrases, both languages when both are configured
    "en": ["The quick brown fox jumps over the lazy dog.", "What's on my calendar for tomorrow morning?",
           "Remind me to call the dentist at three.", "Turn the music down a little, please.",
           "I think we should leave a bit earlier today."],
    "pt": ["Que horas é a minha reunião amanhã?", "Me lembra de comprar pão quando eu sair.",
           "O tempo vai abrir no fim de semana?", "Manda uma mensagem dizendo que vou atrasar.",
           "Eu prefiro café sem açúcar de manhã."],
}


def mint_token(key: str, secret: str, room: str, identity: str, name: str, agent: bool = False) -> str:
    t = (api.AccessToken(key, secret).with_identity(identity).with_name(name)
         .with_grants(api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True,
                                      can_publish_data=True, can_update_own_metadata=True)))
    if agent:
        t = t.with_kind("agent")
    return t.to_jwt()


def _default_language(cfg: Config) -> str:
    """The output language: every voice line is in it (general.reply_language)."""
    return cfg.general.reply_language


def _bcp47(lang: str) -> str:
    lang = lang.lower()
    return "pt-BR" if lang.startswith("pt") else "en-US" if lang.startswith("en") else lang


class _Keep(dict):
    def __missing__(self, key):  # unknown {placeholders} stay as written
        return "{" + key + "}"


def fill(line: str, **values) -> str:
    return line.format_map(_Keep(values)).replace(" ,", ",").replace(", .", ".").strip()


def ago(s: float) -> str:
    """ALV-05: "40 minutes", "3 hours", "2 days"."""
    for unit, n in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if s >= n:
            k = int(s // n)
            return f"{k} {unit}{'s' if k > 1 else ''}"
    return "a moment"


async def make_greeting(agent: Agent, cfg: Config, lines: str, situation: str, fallback: list[str], **values) -> str:
    """A configured line (alternatives separated by |) or, when none is set, one in the persona's own words;
    `fallback` if the LLM doesn't answer within 4 s. {name}, {user} and `values` are filled in."""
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


@dataclass
class PendingApproval:
    """BR-05: an approval asked out loud; the next owner turn answers it (APR-02..05)."""
    approval: dict
    reasked: bool = False
    rest: object = None  # the paused reply (async iterator of text), resumed after the answer


class Gate(LKAgent):
    """The persona's LiveKit agent: every committed user turn goes through VoiceSession.on_turn first."""

    def __init__(self, voice: "VoiceSession"):
        super().__init__(instructions="(persona lives in ah-agent)")
        self.voice = voice

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        await self.voice.on_turn(new_message.text_content or "")


class VoiceSession:
    def __init__(self, cfg: Config, agent: Agent, engines: Engines, lk_key: str, lk_secret: str):
        self.cfg, self.agent, self.engines = cfg, agent, engines
        self.lk_key, self.lk_secret = lk_key, lk_secret
        self.lang = _default_language(cfg)  # the output language (phrases, greetings, acknowledgements)
        self.muted = False
        self.in_discord = False  # in a Discord voice call: desk mic off (set_mic)
        self.unloaded = False  # game unload mode: no ASR, so no mic (set_mic)
        self._muted_by_unload = False  # a GPU voice was switched off for the game: speech goes to the phone
        self.agent_state = "idle"
        self.user_speaking = False
        self.working = False  # a tool is running (6.8 `working`)
        self.last_tool = ""
        self.approving = False
        self._last_greet = -1e9
        self.ui = {"focused": False, "ptt": False}  # AVT-06
        self.room: rtc.Room | None = None
        self.session: AgentSession | None = None
        self.verdict = "uncertain"  # the latest speech segment's speaker verdict (6.4)
        self.last_owner_voice = 0.0  # monotonic; presence (6.16)
        self.last_spoke = 0.0  # monotonic: when she last finished speaking (companion)
        self.window_until = 0.0  # ADDR-01: conversation window
        self.committed = asyncio.Event()  # SPEC-05/07: the current turn was accepted by on_turn
        self.committed_text = ""
        self.t_commit = 0.0  # monotonic time the last accepted turn committed (turn log)
        self.pending: PendingApproval | None = None
        self.profile = "desk"  # mirrors Core.profile (conversation window length)
        self.phone_ask = None  # set by ah-core when Telegram is up: async (approval) -> None (APR-06)
        # (kind, **data) -> the live bus, set by ah-core: the console's sphere follows the voice state and events
        # (listening, speaking, emotion, captions) like the floating avatar does over LiveKit.
        self.publish = None
        self.enrolling: dict | None = None
        self._recording: list[np.ndarray] | None = None  # echo test capture
        self._interim = ""
        self._interrupt_task: asyncio.Task | None = None
        self._proactive: asyncio.Queue[str] = asyncio.Queue()
        self.vad = silero.VAD.load(min_speech_duration=cfg.vad.min_speech_duration,
                                   min_silence_duration=cfg.vad.min_silence_duration,
                                   activation_threshold=cfg.vad.activation_threshold,
                                   prefix_padding_duration=cfg.vad.prefix_padding, force_cpu=True)
        self.asr = NemotronASR(cfg)  # shared with offline transcription (ASR-07)
        self.asr.set_names(agent.persona.name, agent.persona.name_aliases)
        self.speaker = self._load_speaker()
        self.turn = self._load_turn()
        self.stt = NemotronSTT(self.asr, self.vad,
                               on_head=self._on_head, on_segment=self._on_segment, on_frame=self._on_frame)
        self.bridge = AgentBridgeLLM(agent, SESSION_ID, voice=self,
                                     on_emotion=self._on_emotion)
        self.tts = PersonaTTS(engines, lang=self.reply_lang, split_clauses=cfg.tts.split_clauses,
                              first_clause=cfg.tts.first_clause)
        self.phrases = PhraseCache(engines)
        self.bridge.on_tool = self._on_tool
        self.s2s = S2S(cfg) if cfg.s2s.enabled else None  # testbed: speech-to-speech answers first
        self.off_desk = None  # async (text) -> None: where desk speech goes while muted (set by ah-core)
        self._turn_audio: list[np.ndarray] = []  # this turn's speech segments, for s2s (memory only, ADDR-04)

    def _load_speaker(self):
        path = self.cfg.models_root / "speaker" / "voxceleb_resnet34_LM.onnx"
        if not (self.cfg.speaker.enabled and path.exists()):
            return None
        from ah.speech.speaker import SpeakerCheck
        return SpeakerCheck(path, self.cfg.speaker.threshold)

    def _load_turn(self):
        path = self.cfg.models_root / "turn" / "smart-turn-v3.2-cpu.onnx"
        if self.cfg.turn.detector != "smart_turn" or not path.exists():
            logger.warning("Smart Turn model missing ({}); using VAD endpointing. Run deploy\\fetch-runtime.ps1", path)
            return None
        from ah.speech.turn import SmartTurn
        return SmartTurn(path, self.cfg.turn.timing()[0],
                         on_prediction=lambda p, ms: logger.debug("smart turn p={:.2f} ({:.0f} ms)", p, ms))  # TURN-05

    async def run(self) -> None:
        asyncio.create_task(self._proactive_loop())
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

        # LiveKit's streaming turn detector wants >= 250 ms of VAD silence before end of speech; the STT keeps
        # its own 96 ms VAD so transcripts (and preemptive replies) still finish early.
        session_vad = self.vad if not self.turn else silero.VAD.load(
            min_speech_duration=self.cfg.vad.min_speech_duration, min_silence_duration=0.25,
            activation_threshold=self.cfg.vad.activation_threshold,
            prefix_padding_duration=self.cfg.vad.prefix_padding, force_cpu=True)
        session = AgentSession(
            stt=self.stt,
            vad=session_vad, llm=self.bridge, tts=self.tts,
            turn_handling={
                # Smart Turn reads the audio; explicit either way: the default is LiveKit's cloud detector (VP-06).
                "turn_detection": self.turn or "vad",
                "endpointing": {"min_delay": self.cfg.turn.tier2_delay_ms / 1000,
                                "max_delay": self.cfg.turn.timing()[1] / 1000},
                # 6.13: automatic barge-in off; _maybe_interrupt decides with the speaker verdict. Audio keeps
                # flowing to STT while she speaks, so stop words and the next turn are still heard.
                "interruption": {"enabled": False, "discard_audio_if_uninterruptible": False},
                # Not with s2s: the agent's early run would share the GPU with it for a turn it may never answer.
                "preemptive_generation": {"enabled": self.cfg.speculation.preemptive_generation and not self.s2s,
                                          "preemptive_tts": self.cfg.speculation.preemptive_tts},
            },
            tts_text_transforms=None,  # our normalizer runs per chunk in PersonaTTS (CHK-04)
            user_away_timeout=None,
        )
        self.session = session
        session.on("agent_state_changed", self._on_agent_state)
        session.on("user_state_changed", self._on_user_state)
        session.on("user_input_transcribed", self._on_transcript)
        session.on("error", lambda ev: logger.error("session error: {}", ev.error))
        session.on("metrics_collected", lambda ev: _write_metrics(self.cfg, ev.metrics))
        await session.start(
            agent=Gate(self),
            room=room,
            room_options=room_io.RoomOptions(participant_identity=DESK_IDENTITY, close_on_disconnect=False),
        )
        self.set_mic()  # a rejoin keeps the mute / Discord state
        asyncio.create_task(self._warm_phrases())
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

    # --- addressing (6.7) ------------------------------------------------------------------------
    def window_open(self) -> bool:
        return time.monotonic() < self.window_until

    def _open_window(self) -> None:
        s = self.cfg.addressing.window_s_game if self.profile == "game" else self.cfg.addressing.window_s_desk
        self.window_until = time.monotonic() + s

    def _turn_verdict(self) -> str:
        """Without an enrollment (or with the check off) every turn counts as the owner's, as before 6.4."""
        if not (self.speaker and self.speaker.enrolled):
            return "owner"
        return self.verdict

    def _context(self) -> addr.Context:
        p = self.agent.persona
        return addr.Context(mode="muted" if self.muted else self.cfg.addressing.mode, window_open=self.window_open(),
                            ptt=self.ui["ptt"], focused=self.ui["focused"], verdict=self._turn_verdict(),
                            allow_guests=self.cfg.speaker.allow_guests,
                            wake_phrase=fill(self.cfg.addressing.wake_phrase, name=p.name))

    def would_address(self, text: str) -> bool:
        """SPEC-07: the bridge asks before a preemptive run spends GPU on speech nobody aimed at her."""
        if self.enrolling or self.pending:  # reading phrases / answering yes-no: never a new reply
            return False
        p = self.agent.persona
        return addr.addressed(text, p.name, p.name_aliases, self._context())

    async def on_turn(self, text: str) -> None:
        """Every committed user turn. Raises StopResponse for anything that must not reach the agent."""
        text = text.strip()
        p = self.agent.persona
        heard, self._turn_audio = self._turn_audio, []  # this turn's audio, whatever happens to the turn
        if self.enrolling:
            raise StopResponse()
        if self.pending:
            await self._answer_approval(text)
            raise StopResponse()
        if addr.STOP.search(text):  # BRG-04: "stop" stops her; it isn't a question
            if self.session:
                self.session.interrupt(force=True)
            raise StopResponse()
        ctx = self._context()
        if not addr.addressed(text, p.name, p.name_aliases, ctx):
            # ADDR-04: what wasn't meant for her isn't kept, so the text is only in DEBUG
            logger.info("turn ignored: not addressed (speaker {}, window {}, mode {})", ctx.verdict,
                        "open" if ctx.window_open else "closed", ctx.mode)
            logger.debug("ignored turn text: {}", text)
            raise StopResponse()
        self._open_window()
        if addr.name_only(text, p.name, p.name_aliases):  # ADDR-03
            logger.info("turn: name only, answering \"Yes?\"")
            await self.say_phrase("yes?")
            raise StopResponse()
        logger.info("turn: \"{}\" (speaker {}, window {})", text, ctx.verdict, "open" if ctx.window_open else "closed")
        self.t_commit = t = time.monotonic()
        asyncio.get_running_loop().create_task(self._watch_reply(t, text))
        if heard and await self._s2s_turn(text, np.concatenate(heard)):
            raise StopResponse()  # the speech-to-speech model answered it; the agent doesn't
        self.committed_text = text
        self.committed.set()

    async def _watch_reply(self, t: float, text: str, after_s: float = 10) -> None:
        """A committed turn that got no spoken reply at all is what "it ignored me" sounds like: say so in the log,
        whatever the cause (an empty run, a stalled model, a lost speech handle). t_commit resets on first audio."""
        await asyncio.sleep(after_s)
        if self.t_commit == t:
            logger.warning("turn: no spoken reply {:.0f} s after \"{}\" (agent state {})", after_s, text,
                           self.agent_state)

    async def _s2s_turn(self, text: str, pcm: np.ndarray) -> bool:
        """Testbed: MiniCPM-o answers in the persona's voice, unless it hands the turn to the agent (False)."""
        s2s, p = self.s2s, self.agent.persona
        if not (s2s and s2s.ready and self.session and p.voice and not self.in_discord):
            return False
        clip = self.cfg.models_root / "voices" / f"{p.voice}.wav"
        if not clip.exists():
            return False
        if needs_agent(text):
            logger.info("s2s: the agent takes this turn (it needs a tool or a lookup)")
            s2s.last = "agent (needs a tool)"
            return False
        from ah.speech.tts_engine import reference_clip

        t0 = self.t_commit  # cleared when the first audio plays
        if s2s.persona != p.id:
            s2s.reset, s2s.persona, s2s.synced = True, p.id, 0
        # Its system text carries the recent history (read when its conversation restarts); otherwise it catches
        # up on what the agent said since its last turn, as text.
        history = [(r, c) for _, r, c in self.agent.recent(SESSION_ID)]
        new = self.agent.recent(SESSION_ID, after=s2s.synced)
        context = [] if s2s.reset else [(r, c) for _, r, c in new]
        reply = await s2s.turn(pcm, system_text(p, self.cfg.general.user_name, history), reference_clip(clip),
                               context)
        s2s.last = "agent (handed off)" if reply is None else "MiniCPM-o"
        if reply is None:
            return False
        s2s.synced = new[-1][0] if new else s2s.synced

        async def audio():
            try:
                async for f in reply.frames():
                    yield f
            finally:  # one history for both: the agent sees what was said here (AG history)
                self.agent.note(SESSION_ID, "user", text)
                if said := reply.spoken_text():
                    self.agent.note(SESSION_ID, "assistant", said)
                    self._to_stream(said, text)
                if last := self.agent.recent(SESSION_ID, 1):  # its own turn: nothing to catch up on
                    s2s.synced = last[-1][0]
                logger.info("s2s: reply done {:.0f} ms after the turn: \"{}\"", (time.monotonic() - t0) * 1000, said)

        self.session.say(reply.text, audio=audio(), allow_interruptions=True, add_to_chat_ctx=False)
        return True

    # --- speaker check, interruptions (6.4, 6.13) ---------------------------------------------------
    def _on_head(self, pcm: np.ndarray) -> None:
        if self.speaker and self.speaker.enrolled:
            asyncio.get_running_loop().create_task(self._verify(pcm))
        else:
            self.last_owner_voice = time.monotonic()

    async def _verify(self, pcm: np.ndarray) -> None:
        self.verdict, score = await asyncio.to_thread(self.speaker.verdict, pcm)
        logger.debug("speaker {} ({:.2f})", self.verdict, score)
        if self.verdict != "other":
            self.last_owner_voice = time.monotonic()

    def _on_user_state(self, ev) -> None:
        self._set_state(user=ev.new_state)
        if ev.new_state == "speaking":
            self.committed.clear()  # a new turn: preemptive runs wait for on_turn again (SPEC-05)
            self._interim = ""
            if self.agent_state == "speaking":
                self._interrupt_task = asyncio.create_task(self._maybe_interrupt())

    async def _maybe_interrupt(self) -> None:
        """BRG-01/AEC-03: sustained speech that isn't a backchannel, from the owner (or an uncertain speaker).
        With an enrollment, wait for the verdict on the first 800 ms so her own echo never cuts her off."""
        enrolled = bool(self.speaker and self.speaker.enrolled)
        await asyncio.sleep(max(self.cfg.bargein.min_speech_ms / 1000, 0.95 if enrolled else 0))
        if not (self.user_speaking and self.agent_state == "speaking" and self.session):
            return
        if (enrolled and self.verdict == "other") or (self._interim and addr.BACKCHANNEL.search(self._interim)):
            return
        logger.info("turn: barge-in, stopped speaking (speaker {})", self.verdict)
        self.session.interrupt(force=True)
        # HAR-01. ponytail: the newest trace; a reply still generating when cut off marks the one before it.
        self.agent.flag_last(SESSION_ID, "interrupted")

    def _on_transcript(self, ev) -> None:
        # Debug only: transcripts of unaddressed speech must not be kept (ADDR-04).
        logger.debug("heard ({}, final={}): {}", ev.language, ev.is_final, ev.transcript)
        self._interim = ev.transcript or ""
        if self.agent_state == "speaking" and addr.STOP.search(self._interim) and self.session:
            logger.info("turn: stop word, stopped speaking")
            self.session.interrupt(force=True)  # BRG-04
            self.agent.flag_last(SESSION_ID, "stopped")
        if (not ev.is_final and ev.transcript and self.cfg.speculation.prefill and not (self.muted or self.in_discord)
                and self.would_address(ev.transcript)):  # SPEC-01, and no GPU work for the TV (SPEC-07)
            # Interims arrive at most every 560 ms, inside SPEC-02's rate cap; a newer prefill replaces a pending one.
            self.agent.prefill(SESSION_ID, ev.transcript)

    def _on_agent_state(self, ev) -> None:
        if self.agent_state == "speaking" and ev.new_state != "speaking":
            self._open_window()  # ADDR-01: the window opens when she finishes speaking
            self.last_spoke = time.monotonic()
        if ev.new_state == "speaking" and self.t_commit:
            logger.info("turn: first audio {:.0f} ms after the turn was committed", (time.monotonic() - self.t_commit) * 1000)
            self.t_commit = 0.0
        self._set_state(agent=ev.new_state)

    # --- approvals by voice (BR-05, APR-01..06) ------------------------------------------------------
    def ask_approval(self, approval: dict) -> None:
        """Ask out loud for a run that can't (background jobs): the next owner turn answers."""
        self.pending = PendingApproval(approval)
        self.approving = True
        self._set_state()
        if self.session:
            from ah.agent.core import approval_text
            self.say_proactive(f"{approval_text(approval, self.lang == 'pt')} {self.phrases.text('yes_or_no', self.lang)}")

    def hold_approval(self, approval: dict, rest) -> None:
        """The bridge spoke the question and ended its reply, so the answer can reach on_turn (LiveKit drops
        user turns while an uninterruptible reply is still open). `rest` is the paused agent run; it resumes as
        a new reply once the owner answers, or denied after `approval_timeout_s_voice` (APR-03)."""
        pend = PendingApproval(approval, rest=rest)
        self.pending = pend
        self.approving = True
        self._set_state()

        async def timeout():
            await asyncio.sleep(self.cfg.agent.approval_timeout_s_voice)
            if self.pending is pend:
                logger.info("turn: approval timed out, denied")
                self._decide(False)

        asyncio.create_task(timeout())

    def _decide(self, yes: bool, always: bool = False) -> None:
        pend, self.pending, self.approving = self.pending, None, False
        self.agent.resolve(pend.approval["id"], yes, always=always and bool(pend.approval.get("can_trust")))
        self._set_state()
        rest = pend.rest
        if rest is not None and self.session:  # the run goes on: the tool runs (or not) and the reply finishes
            self.session.say(rest, allow_interruptions=False)

    async def _answer_approval(self, text: str) -> None:
        pend = self.pending
        owner = self._turn_verdict() != "other"  # APR-05: guests can never approve
        answer = addr.approval_answer(text) if owner else None
        if answer is None and not pend.reasked:
            pend.reasked = True
            await self.say_phrase("reask")
            return
        always = bool(answer) and bool(addr.ALWAYS.search(text))
        logger.info("turn: approval answered {} ({})", "always" if always else "yes" if answer else "no",
                    "heard" if answer is not None else "unclear twice")
        self._decide(bool(answer), always)  # unclear twice: denied (APR-02/03)

    def away(self) -> bool:
        """APR-06: no owner voice and no keyboard/mouse input for `presence.away_after_s`."""
        from ah.agent.desk import last_input_s

        voice = time.monotonic() - self.last_owner_voice if self.last_owner_voice else 1e9
        return min(voice, last_input_s()) > self.cfg.presence.away_after_s

    # --- speech helpers -------------------------------------------------------------------------------
    async def say_phrase(self, key: str) -> None:
        """TTS-06: a cached line, no synthesis time."""
        if not self.session:
            return
        frames = await self.phrases.frames(key, self.lang)

        async def audio():
            for f in frames:
                yield f

        self.session.say(self.phrases.text(key, self.lang), audio=audio(), allow_interruptions=False, add_to_chat_ctx=False)

    async def _warm_phrases(self) -> None:
        for lang in [self.cfg.general.reply_language]:
            for key in ("yes?", "yes_or_no", "reask"):
                try:
                    await self.phrases.frames(key, lang)
                except Exception as e:
                    logger.debug("phrase cache {} {}: {}", key, lang, e)

    def _to_stream(self, said: str, asked: str = "") -> None:
        """Speech outside an agent run (speech-to-speech replies, greetings, queued lines): published as a run so the
        console's Stream and last reply have it too; before, only run-made replies showed up there."""
        said = TAG.sub("", said).strip()
        if not (self.publish and said):
            return
        rid = os.urandom(8).hex()
        self.publish("run", phase="start", run=rid, channel="voice", persona=self.agent.persona.name,
                     text=asked or "(said on its own)")
        self.publish("run", phase="text_delta", run=rid, text=said)
        self.publish("run", phase="done", run=rid)

    def say_proactive(self, text: str) -> None:
        """DM-03: queued, spoken only when nobody is talking (notify, speak, background approvals)."""
        self._proactive.put_nowait(text)

    async def _proactive_loop(self) -> None:
        while True:
            text = await self._proactive.get()
            if self.muted and self.off_desk:  # muted at the desk: reach them another way (Telegram, Discord)
                try:
                    await self.off_desk(TAG.sub("", text))
                    continue
                except Exception as e:
                    logger.warning("muted: couldn't send it elsewhere ({}); waiting for the desk", e)
            while not (self.session and not self.user_speaking and self.agent_state in ("idle", "listening")
                       and not (self.muted or self.in_discord)):
                await asyncio.sleep(0.3)
            logger.info("desk: speaking a queued line ({} chars)", len(text))
            self.session.say(TAG.sub("", text), allow_interruptions=False, add_to_chat_ctx=False)
            self._to_stream(text)
            self._open_window()

    def gate(self):
        """SPEC-05: what the agent awaits before a side effect in a voice run: the turn was committed."""
        async def wait():
            await asyncio.wait_for(self.committed.wait(), 15)
        return wait

    # --- enrollment (SPK-01) and the echo test (AEC-01) ------------------------------------------------
    def start_enrollment(self) -> dict:
        if not self.speaker:
            raise RuntimeError("speaker check unavailable: run deploy\\fetch-runtime.ps1 and enable [speaker]")
        langs = {l.split("-")[0] for l in self.cfg.general.languages} & set(ENROLL_PHRASES)
        phrases = [p for l in sorted(langs) for p in ENROLL_PHRASES[l]]
        phrases = (phrases * 2)[:10]
        self.enrolling = {"phrases": phrases, "clips": [], "result": None}
        return self.enrollment()

    def enrollment(self) -> dict:
        e = self.enrolling
        if not e:
            return {"active": False, "enrolled": bool(self.speaker and self.speaker.enrolled)}
        i = len(e["clips"])
        return {"active": i < len(e["phrases"]), "index": i, "total": len(e["phrases"]),
                "phrase": e["phrases"][i] if i < len(e["phrases"]) else "", "result": e["result"]}

    def _on_segment(self, pcm: np.ndarray) -> None:
        if self.s2s:
            self._turn_audio = [*self._turn_audio, pcm][-6:]  # ponytail: last 6 segments, a turn is rarely more
        # SPK-02: a segment that started ambiguous is checked again on all of it (more speech, steadier score),
        # before the turn commits.
        if self.speaker and self.speaker.enrolled and self.verdict == "uncertain" and len(pcm) > 16000:
            asyncio.get_running_loop().create_task(self._verify(pcm))
        e = self.enrolling
        if not e or len(e["clips"]) >= len(e["phrases"]) or len(pcm) < 16000:
            return
        e["clips"].append(pcm)
        self.event("enroll", **self.enrollment())
        if len(e["clips"]) == len(e["phrases"]):
            asyncio.get_running_loop().create_task(self._finish_enrollment())

    async def _finish_enrollment(self) -> None:
        e = self.enrolling
        e["result"] = await asyncio.to_thread(self.speaker.enroll, e["clips"])
        logger.info("voiceprint enrolled: {}", e["result"])
        self.event("enroll", **self.enrollment())
        await asyncio.sleep(30)  # keep the result readable for the UI, then leave enrollment mode
        if self.enrolling is e:
            self.enrolling = None

    def _on_frame(self, pcm: np.ndarray) -> None:
        if self._recording is not None:
            self._recording.append(pcm)

    async def echo_test(self) -> dict:
        """AEC-01, approximately: play a chirp through the persona's voice track and measure how much of it
        comes back on the desk mic after the browser's echo canceller. Reports dB below the played level."""
        if not self.session or self.muted:
            raise RuntimeError("needs the voice session and an unmuted mic")
        sr = 24000
        t = np.arange(int(sr * 1.5)) / sr
        chirp = 0.25 * np.sin(2 * np.pi * (300 * t + (3000 - 300) / (2 * 1.5) * t ** 2))
        pcm = (chirp * 32767).astype(np.int16)

        async def audio():
            for i in range(0, len(pcm), sr // 50):
                yield rtc.AudioFrame(pcm[i:i + sr // 50].tobytes(), sr, 1, len(pcm[i:i + sr // 50]))

        self._recording = []
        await asyncio.sleep(1.0)
        noise = np.concatenate(self._recording) if self._recording else np.zeros(1, np.float32)
        self._recording = []
        await self.session.say("(echo test)", audio=audio(), allow_interruptions=False, add_to_chat_ctx=False)
        await asyncio.sleep(0.3)
        heard = np.concatenate(self._recording) if self._recording else np.zeros(1, np.float32)
        self._recording = None
        rms = lambda x: float(np.sqrt(np.mean(np.square(x)) + 1e-12))
        played, residual = rms(chirp), max(rms(heard) ** 2 - rms(noise) ** 2, 1e-12) ** 0.5
        db = 20 * np.log10(played / residual)
        return {"echo_below_playback_db": round(float(db), 1), "noise_db": round(20 * np.log10(rms(noise)), 1),
                "pass": bool(db >= 25)}

    # --- greetings -------------------------------------------------------------------------------------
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
        g = self.cfg.general
        # Wall clock in a file, not this process's memory: an ah-core restart within the cooldown stays quiet.
        stamp = DATA / "last_greeting"
        try:
            last = float(stamp.read_text())
        except (OSError, ValueError):
            last = 0.0
        if not g.greet_on_connect or time.time() - last < g.greeting_cooldown_s:
            return
        boot = self._last_greet < 0  # this process's first greeting
        self._last_greet = time.monotonic()
        stamp.write_text(str(time.time()))
        await asyncio.sleep(1.0)  # let the desk's audio tracks connect first
        lang = self.lang.split("-")[0]
        user = g.user_name or "the user"
        if boot:
            text = await make_greeting(self.agent, self.cfg, g.boot_greeting,
                                       f"You just started up and {user} is at the desk. Greet them and say you're ready.",
                                       self.BOOT_GREETINGS.get(lang, self.BOOT_GREETINGS["en"]))
        else:
            last_talk = self.agent.db.execute("SELECT MAX(ts) FROM messages WHERE session_id=?",
                                              (self.agent._key(SESSION_ID),)).fetchone()[0]
            since = f" You last talked {ago(time.time() - last_talk)} ago." if last_talk else ""
            text = await make_greeting(self.agent, self.cfg, g.return_greeting,  # ALV-05
                                       f"{user} just connected again after being away. It's {time.strftime('%A %H:%M')}."
                                       f"{since} Welcome them back in a way that fits the time and the gap.",
                                       self.GREETINGS.get(lang, self.GREETINGS["en"]))
        for _ in range(50):  # wait up to 5 s for silence
            if self.session and self.agent_state not in ("speaking", "thinking") and not self.user_speaking:
                break
            await asyncio.sleep(0.1)
        if self.session and not (self.muted or self.in_discord):
            logger.info("greeting: {}", text)
            self.session.say(text, allow_interruptions=False, add_to_chat_ctx=False)
            self._to_stream(text)
            self._open_window()

    def set_mic(self, muted: bool | None = None, discord: bool | None = None, unloaded: bool | None = None,
                speaker_off: bool | None = None) -> None:
        """The desk mic is off when the user muted it, while the persona is in a Discord call (it hears them
        there; the desk mic would hear the call's audio a second time), or while the models are unloaded for a
        game. speaker_off: a GPU voice can't speak during the game either; muted routes speech to the phone."""
        if muted is not None:
            self.muted, self._muted_by_unload = muted, False
        if discord is not None:
            self.in_discord = discord
        if unloaded is not None:
            self.unloaded = unloaded
        if speaker_off and not self.muted:
            self.muted = self._muted_by_unload = True
        elif speaker_off is False and self._muted_by_unload:
            self.muted = self._muted_by_unload = False
        off = self.muted or self.in_discord or self.unloaded
        if off:
            # No mic, nobody heard: a turn cut off mid-word left "speaking" set for good, and queued speech (the
            # unload line when Cyberpunk started, 2026-10-30) waited for silence forever.
            self.user_speaking = False
        if self.session:
            self.session.input.set_audio_enabled(not off)
            if self.muted:  # not for Discord: the reply saying "joined" is the run that joined
                self.session.interrupt(force=True)
        self._set_state()

    def _on_emotion(self, name: str) -> None:
        """A reply's [[emotion]] tag: on the avatar, and in the voice for engines with emotion control."""
        from ah.speech.tts_engine import set_emotion

        set_emotion(name)
        self.event("emotion", name=name, intensity=1.0)

    def reply_lang(self, text: str) -> str:
        """The voice for a reply: always `general.reply_language`. A voice never speaks another language."""
        return self.cfg.general.reply_language

    def apply_language(self, cfg: Config) -> None:
        """General → Language changed: recognition and the reply voice follow from the next utterance."""
        self.cfg = cfg
        self.engines.cfg = cfg  # volume evening-out and saving apply from the next sentence
        self.asr.set_language(cfg.general.language)
        self.lang = _default_language(cfg)

    async def apply_persona(self, persona) -> None:
        """Hot switch. The agent already uses the new persona; here the ears and the voice follow."""
        if self.session:
            self.session.interrupt(force=True)  # on the event loop: never finish a sentence in the old voice
        self.asr.set_names(persona.name, persona.name_aliases)
        await asyncio.to_thread(self.engines.set_persona, persona)  # a new voice may need cloning: seconds
        asyncio.create_task(self._warm_phrases())

    def _on_tool(self, kind: str, data: dict) -> None:
        """BR-04: tool activity becomes the `working` look and a caption on the avatar."""
        tool = data.get("tool", "")
        label = tool.split("__", 1)[-1].replace("_", " ")
        if kind == "tool_started":
            self.working, self.last_tool = True, tool
            self.event("tool", phase="start", tool=tool, label=label)
        else:
            self.working = False
            self.event("tool", phase="end", tool=tool, label=label, ok=data.get("ok"))
        self._set_state()

    # --- room primitives (7.1) -------------------------------------------------------------------
    def _set_state(self, agent: str | None = None, user: str | None = None) -> None:
        if agent:
            self.agent_state = agent
        if user:
            self.user_speaking = user == "speaking"
        state = ("muted" if self.muted else "discord" if self.in_discord else "approval" if self.approving
                 else "speaking" if self.agent_state == "speaking"
                 else "working" if self.working
                 else "thinking" if self.agent_state == "thinking"
                 else "listening" if self.user_speaking else self._resting_state())
        if self.publish and state != getattr(self, "_bus_state", None):
            self._bus_state = state
            self.publish("voice_state", state=state)
        if self.room and self.room.isconnected() and state != getattr(self, "_shown_state", None):
            self._shown_state = state
            asyncio.ensure_future(self.room.local_participant.set_attributes({"ah.state": state}))

    def _resting_state(self) -> str:
        """Idle, but which kind: gaming, her quiet hours, the user away from the PC, or plain idle. The orb shows
        each its own way (avatar.orb in config). refresh_state() re-checks these every few seconds."""
        from ah.agent.companion import quiet

        if self.profile == "game":
            return "gaming"
        if quiet(self.cfg.companion.quiet_hours, time.localtime().tm_hour):
            return "quiet"
        return "away" if self.away() else "idle"

    def refresh_state(self) -> None:
        """For changes no voice event announces (a game starting, the user walking away)."""
        self._set_state()

    def event(self, kind: str, **payload) -> None:
        """One JSON line on the `ah.events` text stream (7.1), and the same on the live bus for the console."""
        if self.publish:
            self.publish("voice_event", event=kind, **payload)  # not kind=: publish's own first parameter
        if self.room and self.room.isconnected():
            asyncio.ensure_future(self.room.local_participant.send_text(
                json.dumps({"type": kind, **payload}), topic="ah.events"))

    def _register_rpcs(self, room: rtc.Room) -> None:
        lp = room.local_participant

        async def control(data: rtc.RpcInvocationData) -> str:
            cmd = data.payload.strip().strip('"')
            if cmd in ("mute", "unmute"):
                self.set_mic(muted=cmd == "mute")
            elif cmd == "stop":  # BRG-05; runs on other channels stop too
                self.agent.stopped_at = time.perf_counter()
                if self.session:
                    self.session.interrupt(force=True)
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
            if self.ui["ptt"]:
                self._open_window()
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

