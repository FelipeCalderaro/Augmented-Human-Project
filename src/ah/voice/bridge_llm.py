"""AgentBridgeLLM (6.9.9): fills LiveKit's LLM slot by streaming from ah-agent. Tools never reach LiveKit.

Cancellation by LiveKit (interruption, rejected preemptive generation) closes the agent run, which closes
the llama-server stream (BR-02, AG-03). Emotion tags are removed here and reported through `on_emotion`
at the position they occurred (6.11, CHK-05).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable

from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions, llm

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
TAG = re.compile(r"\[\[\s*([a-z]+)\s*\]\]")


class AgentBridgeLLM(llm.LLM):
    def __init__(
        self,
        agent: Agent,
        session_id: str = "desktop-voice",
        on_emotion: Callable[[str], None] | None = None,
    ):
        super().__init__()
        self.agent = agent
        self.session_id = session_id
        self.on_emotion = on_emotion or (lambda name: None)
        self.on_tool: Callable[[str, dict], None] = lambda kind, data: None
        self.pending_note = ""  # BR-02: what the user heard before they cut in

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
        if bridge.pending_note:
            text = f"({bridge.pending_note})\n{text}"
        rid = uuid.uuid4().hex
        strip = TagStripper(bridge.on_emotion)
        async for ev in bridge.agent.run(bridge.session_id, text, "voice", run_id=rid):
            if ev.type == "text_delta":
                out = strip.push(ev.text)
            elif ev.type in ("tool_started", "tool_completed"):
                bridge.on_tool(ev.type, ev.data)  # BR-04: the avatar shows what she's doing
                out = ""
            elif ev.type == "done":
                bridge.pending_note = ""
                out = strip.flush()
            else:
                out = strip.flush() or "Sorry, something went wrong on my side."
            if out:
                self._event_ch.send_nowait(
                    llm.ChatChunk(
                        id=rid, delta=llm.ChoiceDelta(role="assistant", content=out)
                    )
                )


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
            if not m:
                break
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
        return out
