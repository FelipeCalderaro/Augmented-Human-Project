"""AgentBridgeLLM (6.9.9): fills LiveKit's LLM slot by streaming from ah-agent. Tools never reach LiveKit.

Cancellation by LiveKit (interruption, rejected preemptive generation) closes the agent run, which closes
the llama-server stream (BR-02, AG-03). Emotion tags are removed here and reported through `on_emotion`
at the position they occurred (6.11, CHK-05).
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions, llm
from loguru import logger

from ah.agent.core import Agent

EMOTIONS = {
    "neutral",
    "warm",
    "happy",
    "amused",
    "curious",
    "concerned",
    "serious",
    "sad",
}
TAG = re.compile(r"\[\[\s*([a-z]+)\s*\]\]?")  # Gemma sometimes closes with one bracket: "[[warm] Hi"


ACKS = {  # ACK-01: said when a tool is slow and nothing has been said yet in this turn
    "calendar": {"en": "Checking your calendar.", "pt": "Vou ver sua agenda."},
    "web": {"en": "One moment, looking that up.", "pt": "Um momento, vou procurar."},
    "": {"en": "One moment.", "pt": "Um momento."},
}
EMPTY = {"en": "Sorry, I lost that. Could you say it again?", "pt": "Desculpa, me perdi. Pode repetir?"}
# Said when a committed turn has no reply text after agent.filler_ms: silence past ~1 s reads as not heard.
FILLERS = {"en": ["Hmm.", "Right.", "Let me see."], "pt": ["Hmm.", "Certo.", "Deixa eu ver."]}
# At most one filler or ACK this often: 50 of 531 replies opened with one (24-26 Oct), 37 of them with no tool, just
# a reply landing near its 1.4 s median; turn after turn it became a tic. A rare slow reply still gets one.
STOCK_GAP_S = 120
CALENDAR_TOOLS ={"list_events", "get_event", "find_free_slots", "create_event", "update_event", "delete_event"}


class Must(str):
    """Spoken whatever the sentence cap: an approval question, the "sent it to your phone" line, an error."""


# The rules say one to three short sentences; Qwen 3.5 9B still spoke five, mostly clarifying questions (2026-10-31).
# Past this many the rest isn't said (the run still finishes: its tools and approvals go on).
MAX_SENTENCES = 3
END = re.compile(r"(?<!\d)[.!?…]+(?=\s|$)")  # ponytail: "3." split from ".5" across chunks counts as an end


def capped(count: int, piece: str, limit: int = MAX_SENTENCES) -> tuple[str, int]:
    """(what of `piece` may still be said, sentences ended so far)."""
    for m in END.finditer(piece):
        count += 1
        if count >= limit:
            return piece[:m.end()], count
    return piece, count


@dataclass
class Hold:
    """Yielded instead of text when the run waits for a spoken yes/no (BR-05)."""
    approval: dict


@dataclass
class PhoneAsk:
    """The user is away: the approval goes to Telegram instead (APR-06)."""
    approval: dict


class AgentBridgeLLM(llm.LLM):
    def __init__(
        self,
        agent: Agent,
        session_id: str = "desktop-voice",
        on_emotion: Callable[[str], None] | None = None,
        voice=None,
    ):
        super().__init__()
        self.agent = agent
        self.session_id = session_id
        self.voice = voice  # VoiceSession: addressing, commit gate, approvals, language
        self.on_emotion = on_emotion or (lambda name: None)
        self.on_tool: Callable[[str, dict], None] = lambda kind, data: None
        self.pending_note = ""  # BR-02: what the user heard before they cut in
        self.tools_used: list[str] = []
        self.last_stock = -1e9  # when a filler or ACK was last said (STOCK_GAP_S)

    def _lang(self) -> str:
        return (getattr(self.voice, "lang", "en") or "en").split("-")[0]

    def _stock(self, kind: str, default: str | list[str]) -> str:
        """The persona's own wording of a stock line (persona.lines), else the default: "Hmm. Right. Let me see."
        in every voice sounded like the same machine under each character."""
        pick = getattr(getattr(self.agent, "persona", None), "lines", {}).get(kind) or default
        return random.choice(pick) if isinstance(pick, list) else pick

    async def pieces(self, text: str, rid: str) -> AsyncIterator[str | Hold]:
        """The run's speakable text: tags stripped (6.11), tool events to the avatar (BR-04), an
        acknowledgement for a slow tool (ACK-01/02), and approvals spoken or sent to the phone (BR-05, APR-06)."""
        tone = getattr(getattr(self.agent, "persona", None), "tone", "neutral")
        # [[neutral]] is the model's "nothing special": the persona's own usual voice. 2B's eval replies were 90% tagged,
        # nearly all neutral, so a [[serious]] character spoke flat (2026-10-31).
        strip = TagStripper(lambda e: self.on_emotion(tone if e == "neutral" else e))
        self.on_emotion(tone)  # its usual voice until the reply's own tag says otherwise
        self.tools_used = []  # for the turn log
        if self.voice:  # a run cancelled mid-tool never sent tool_completed: "Checking your calendar." with no tool
            self.voice.working = False
        gate = self.voice.gate() if self.voice else None
        events = self.agent.run(self.session_id, text, "voice", run_id=rid, gate=gate).__aiter__()
        said, acked = False, False
        nxt: asyncio.Future | None = None
        try:
            cfg = self.agent.cfg.agent
            while True:
                nxt = asyncio.ensure_future(events.__anext__())
                waiting = time.monotonic()
                while True:  # nothing said yet: a filler once the turn is committed, an ACK when a tool is slow
                    quiet = (self.voice and not said and not acked
                             and time.monotonic() - self.last_stock >= STOCK_GAP_S)
                    done, _ = await asyncio.wait({nxt}, timeout=0.05 if quiet else None)
                    if done:
                        break
                    now, v = time.monotonic(), self.voice
                    if v.working and now - waiting >= cfg.ack_delay_ms / 1000:
                        tool = v.last_tool
                        family = "calendar" if tool in CALENDAR_TOOLS else "web" if tool.startswith("web__") else ""
                        line = ACKS[family].get(self._lang(), ACKS[family]["en"])
                        line = self._stock("ack", line) if not family else line
                    elif (cfg.filler_ms and v.committed.is_set() and v.t_commit  # this turn, not a stale one
                          and now - v.t_commit >= cfg.filler_ms / 1000):
                        line = self._stock("filler", FILLERS.get(self._lang(), FILLERS["en"]))
                    else:
                        continue
                    acked = said = True
                    self.last_stock = now
                    yield Must(line + " ")  # stock words, not one of the reply's sentences
                try:
                    ev = nxt.result()
                except StopAsyncIteration:
                    if not said:  # a run that ends with nothing to say sounded like being ignored
                        yield self._stock("empty", EMPTY.get(self._lang(), EMPTY["en"]))
                    return
                for out in self._handle(ev, strip):
                    if isinstance(out, PhoneAsk):
                        await self.voice.phone_ask(out.approval)
                    elif isinstance(out, Hold):
                        yield out
                    elif out:
                        said = said or bool(out.strip())
                        yield out
        finally:  # LiveKit cancelled the reply (barge-in, rejected preemption): stop the run too (AG-03)
            if self.voice:
                self.voice.working = False
            if nxt is not None and not nxt.done():
                nxt.cancel()
                with contextlib.suppress(BaseException):
                    await nxt
            # Close the run even when it is paused between two events: an abandoned agent.run() generator
            # keeps the session lock, and the next turn waited on it forever.
            with contextlib.suppress(BaseException):
                await events.aclose()

    def _handle(self, ev, strip: "TagStripper") -> list:
        """One agent event → what to say (strings), a Hold for a spoken yes/no, or a PhoneAsk."""
        if ev.type == "text_delta":
            return [strip.push(ev.text)]
        if ev.type in ("tool_started", "tool_completed"):
            self.on_tool(ev.type, ev.data)
            if ev.type == "tool_completed":
                self.tools_used.append(f"{ev.data['tool']} ({'ok' if ev.data['ok'] else 'failed'}, {ev.data['ms']} ms)")
            return []
        if ev.type == "approval_request":
            pt = self._lang() == "pt"
            if self.voice and self.voice.away() and self.voice.phone_ask:  # APR-06
                return [PhoneAsk(ev.data), strip.flush(),
                        Must("Mandei essa pergunta pro seu celular." if pt else "I've sent that question to your phone.")]
            ask = ("Sim, não, ou sempre?" if pt else "Yes, no, or always?") if ev.data.get("can_trust") else \
                ("Sim ou não?" if pt else "Yes or no?")
            from ah.agent.core import approval_text
            return [strip.flush(), Must(f" {approval_text(ev.data, pt)} {ask}"), Hold(ev.data)]
        if ev.type == "done":
            self.pending_note = ""
            return [strip.flush()]
        if ev.type == "error":
            return [strip.flush() or Must(self._stock("error", "Sorry, something went wrong on my side."))]
        # Anything else (retract: already spoken; thinking: for the screen) says nothing. Every unknown type used
        # to be read as an error: since `retract` existed, a corrected voice reply ended in "Sorry, something went
        # wrong on my side."
        return []

    def continuation(self, inner: AsyncIterator[str | Hold]) -> AsyncIterator[str]:
        """The rest of a run after an approval, as plain text for session.say(); another approval holds again."""
        async def gen():
            async for item in inner:
                if isinstance(item, Hold):
                    self.voice.hold_approval(item.approval, self.continuation(inner))
                    return
                yield item
        return gen()

    @property
    def model(self) -> str:
        return self.agent.model

    @property
    def provider(self) -> str:
        return "ah-agent"

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools=None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        **_,
    ) -> llm.LLMStream:
        return _BridgeStream(
            self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options
        )


class _BridgeStream(llm.LLMStream):
    async def _run(self) -> None:
        bridge: AgentBridgeLLM = self._llm
        user = next(
            (
                m
                for m in reversed(self._chat_ctx.items)
                if getattr(m, "type", "") == "message" and m.role == "user"
            ),
            None,
        )
        text = (user.text_content or "").strip() if user else ""
        if not text:
            return
        voice = bridge.voice
        if voice and not voice.would_address(text):
            # SPEC-07: a preemptive run for speech that doesn't look addressed (the TV, a guest) waits for
            # on_turn to accept the turn before spending GPU on it. A rejected turn leaves it parked until LiveKit
            # supersedes it; if a later turn is accepted first, that commit isn't for this text: do nothing.
            await voice.committed.wait()
            if voice.committed_text.strip().lower() != text.strip().lower():
                return
        if bridge.pending_note:
            text = f"({bridge.pending_note})\n{text}"
        rid = uuid.uuid4().hex
        t0, first_ms, said, ended, cut = time.perf_counter(), None, [], 0, 0
        kind = "committed" if voice and voice.committed.is_set() else "preemptive"
        logger.debug("reply {}: start ({})", rid[:6], kind)
        inner = bridge.pieces(text, rid)
        limit = MAX_SENTENCES  # the persona's own, lower cap is applied in the agent (core.Scrub) for every voice
        try:
            async for item in inner:
                if isinstance(item, Hold):
                    # The question has been said; end this reply so the answer reaches on_turn, and resume the
                    # run from there (LiveKit drops user turns while an uninterruptible reply is still open).
                    logger.info("reply {}: asked for approval: {}", rid[:6], item.approval["summary"])
                    voice.hold_approval(item.approval, bridge.continuation(inner))
                    return
                if not isinstance(item, Must):
                    if ended >= limit:
                        cut += len(item)
                        continue
                    item, ended = capped(ended, item, limit)
                if item.strip():
                    if first_ms is None:
                        first_ms = (time.perf_counter() - t0) * 1000
                    said.append(item)
                    self._event_ch.send_nowait(
                        llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(role="assistant", content=item)))
        except asyncio.CancelledError:
            logger.info("reply {}: cancelled after {:.0f} ms ({})", rid[:6], (time.perf_counter() - t0) * 1000, kind)
            raise
        logger.info("reply {}: first text {} ms, done {:.0f} ms{}{}: \"{}\"", rid[:6],
                    "-" if first_ms is None else f"{first_ms:.0f}", (time.perf_counter() - t0) * 1000,
                    f", tools {', '.join(bridge.tools_used)}" if bridge.tools_used else "",
                    f", {cut} chars past {limit} sentences not said" if cut else "", "".join(said).strip())


class TagStripper:
    """Removes [[emotion]] tags from a token stream, holding back at most a partial tag."""

    def __init__(self, on_emotion: Callable[[str], None]):
        self.buf = ""
        self.on_emotion = on_emotion

    def push(self, delta: str) -> str:
        self.buf += delta
        out = []
        while True:
            m = TAG.search(self.buf)
            if not m or (m.end() == len(self.buf) and not m[0].endswith("]]")):
                break  # "[[warm]" at the end: the next delta may bring the second "]"
            out.append(self.buf[: m.start()])
            if m[1] in EMOTIONS:
                self.on_emotion(m[1])  # unknown tags are dropped silently (6.11)
            self.buf = self.buf[m.end() :].lstrip(" ")
        start = self.buf.rfind("[[")
        if start == -1 and self.buf.endswith("["):
            start = len(self.buf) - 1
        if start != -1 and len(self.buf) - start < 16 and "]]" not in self.buf[start:]:
            out.append(self.buf[:start])  # could be the start of a tag: hold it
            self.buf = self.buf[start:]
        else:
            out.append(self.buf)
            self.buf = ""
        return "".join(out)

    def flush(self) -> str:
        out, self.buf = self.buf, ""

        def drop(m) -> str:  # a tag held at the very end of the reply
            if m[1] in EMOTIONS:
                self.on_emotion(m[1])
            return ""

        text, n = TAG.subn(drop, out)
        return text.lstrip(" ") if n else out
