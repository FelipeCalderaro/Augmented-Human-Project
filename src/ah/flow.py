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


def emit(src: str, dst: str, what: str = "", ok: bool = True) -> None:
    ev = {"src": src, "dst": dst, "what": str(what)[:160], "ok": bool(ok), "ts": time.time()}
    RECENT.append(ev)
    if _publish:
        try:
            _publish("flow", **ev)
        except Exception:  # a slow or closed viewer never breaks the system it watches
            pass
