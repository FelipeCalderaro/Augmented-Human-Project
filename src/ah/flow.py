"""The flow bus: each part of the system says when information moves to another part (a sense refreshed into
the Now block, a turn reaching the agent, a tool called, a message delivered), so Settings → Flow can draw it as
nodes and wires, live. Summaries only, never what anyone said; the last FLOW_KEEP stay in memory for a new view.

Node ids are short and fixed (the UI lays them out): sense:<name>, signal:<kind>, ch:<channel>, out:<channel>,
context, initiative, gate, agent, tools, notify, scheduler, commitments, doctor, call, webhook.
"""
from __future__ import annotations

import time
from collections import deque

FLOW_KEEP = 300
RECENT: deque[dict] = deque(maxlen=FLOW_KEEP)
_publish = None  # Events.publish, set by ah-core


def connect(publish) -> None:
    global _publish
    _publish = publish


MODELS: dict[str, deque] = {}  # per ML model, its last outputs: Settings → Models draws the floor plan from these


def model(name: str, what: str = "", ms: float | None = None, ok: bool = True, detail=None, **values) -> None:
    """An ML model ran: its short result (`what`), how long it took, its numbers (P, score, tokens…) and an
    optional `detail` for the drill-in (the LLM's tokens with their alternatives, d1's question set). Names:
    vad, asr, speaker, turn, d1, llm, embed, tts, rank."""
    ev = {"name": name, "what": str(what)[:200], "ms": round(ms, 1) if ms is not None else None, "ok": bool(ok),
          "values": {k: round(v, 4) if isinstance(v, float) else v for k, v in values.items()
                     if isinstance(v, (int, float, str, bool))}, "detail": detail, "ts": time.time()}
    MODELS.setdefault(name, deque(maxlen=60)).append(ev)
    if _publish:
        try:
            _publish("model", **ev)
        except Exception:  # a slow or closed viewer never breaks the system it watches
            pass


def emit(src: str, dst: str, what: str = "", ok: bool = True) -> None:
    ev = {"src": src, "dst": dst, "what": str(what)[:160], "ok": bool(ok), "ts": time.time()}
    RECENT.append(ev)
    if _publish:
        try:
            _publish("flow", **ev)
        except Exception:  # a slow or closed viewer never breaks the system it watches
            pass
