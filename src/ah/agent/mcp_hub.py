"""MCP client hub: the agent's tools from MCP servers listed in config/mcp.json (15.3, requested early).

config/mcp.json uses the common `mcpServers` format, plus our own keys per server:
  risk      read | write | outbound | destructive   default for its tools (default "read")
  tools     {"<tool>": {"risk": ..., "enabled": false}}   per-tool overrides
  voice     expose on the voice channel too (default false: keeps the voice prompt short, AG-11)
  timeout_s per-call timeout (default 30)
  disabled  skip the server

Approvals (AG-18): outbound and destructive calls always need the user's yes; the agent asks before calling
(agent/core.py), so the hub only runs what it's given.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from ah.config import ROOT, env_file

CONFIG = ROOT / "config" / "mcp.json"
# Our own servers, run with ah-core's Python: no config needed, read-only, offered on voice too.
BUILTIN = {
    "anilist": {"command": sys.executable, "args": ["-X", "utf8", "-m", "ah.mcp_servers.anilist"],
                "env": {"ANILIST_TOKEN": "${ANILIST_TOKEN}"},  # from .env; the account tools need it
                "risk": "read", "voice": True, "timeout_s": 20,
                "tools": {"anilist_update": {"risk": "write"}}},  # changes the user's own list
}
RISKS = ("read", "write", "outbound", "destructive")


@dataclass
class Tool:
    server: str
    name: str  # as the MCP server knows it
    llm_name: str  # what the model calls it: "<server>__<tool>"
    description: str
    schema: dict
    risk: str
    voice: bool
    timeout_s: float

    def openai(self) -> dict:
        # The first paragraph, at most 400 chars: desktop-commander's run to 1k+ each (usage notes, caveats), and
        # 89 tools in the prompt were 15k of a 9B's ~20k-token context (2026-10-30). The parameters say the rest.
        short = " ".join(re.split(r"\n\s*\n", self.description.strip())[0].split())[:400]
        return {"type": "function", "function": {"name": self.llm_name, "description": short,
                                                 "parameters": self.schema or {"type": "object", "properties": {}}}}


@dataclass
class Server:
    name: str
    status: str = "starting"  # ok | error | disabled
    error: str = ""
    tools: list[Tool] = field(default_factory=list)
    session: object = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


class McpHub:
    """Each server lives in its own task. The MCP clients run anyio task groups, and a task group that fails
    cancels the task that entered it: hosted in ah-core's main task, one dead or slow server (a refused
    connection, a startup timeout) cancelled all of ah-core's startup. In its own task it only fails itself."""

    def __init__(self, path: Path = CONFIG):
        self.path = path
        self.servers: dict[str, Server] = {}
        self.tools: dict[str, Tool] = {}

    def load_config(self) -> dict:
        """config/mcp.json, on top of the built-in servers (an entry with the same name overrides one, e.g.
        "anilist": {"disabled": true})."""
        raw = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        return {**BUILTIN, **raw.get("mcpServers", {})}

    async def start(self) -> None:
        await asyncio.gather(*(self._launch(name, spec) for name, spec in self.load_config().items()))
        self._index()

    async def _launch(self, name: str, spec: dict) -> None:
        srv = self.servers[name] = Server(name)
        if spec.get("disabled"):
            srv.status = "disabled"
            return
        ready = asyncio.get_running_loop().create_future()
        srv.task = asyncio.create_task(self._serve(srv, spec, ready), name=f"mcp:{name}")
        await self._await_ready(srv, ready, float(spec.get("startup_timeout_s", 30)))

    async def add(self, name: str, spec: dict) -> Server:
        """Plugs a server in while running (a capability the agent built): saved to config/mcp.json, started (an
        existing one of that name is restarted with the new spec), indexed, and announced so the Flow view and the
        console's ring grow a row for it."""
        raw = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        raw.setdefault("mcpServers", {})[name] = spec
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(raw, indent=2, ensure_ascii=False), "utf-8")
        if old := self.servers.get(name):
            old.stop.set()
            if old.task:
                old.task.cancel()
        await self._launch(name, spec)
        self._index()
        from ah import flow
        srv = self.servers[name]
        flow.emit("builder", f"mod:{name}", f"plugged in: {len(srv.tools)} tools" if srv.status == "ok" else srv.error,
                  ok=srv.status == "ok")
        return srv

    def _index(self) -> None:
        # AG-08: a stable order keeps the tool block byte-identical between turns.
        self.tools = {t.llm_name: t for s in sorted(self.servers.values(), key=lambda s: s.name) for t in s.tools}

    async def validate(self, timeout_s: float = 5) -> list[dict]:
        """Is each server really there? A connected one must answer a ping; one that doesn't, or that had
        failed, is restarted. Servers are checked in parallel."""
        specs = self.load_config()

        async def check(srv: Server) -> None:
            if srv.status == "ok":
                try:
                    await asyncio.wait_for(srv.session.send_ping(), timeout_s)
                    return
                except Exception as e:
                    logger.warning("MCP {} didn't answer a ping: {}", srv.name, _describe(e))
            if srv.status != "disabled" and srv.name in specs:
                srv.stop.set()
                if srv.task:
                    srv.task.cancel()
                await self._launch(srv.name, specs[srv.name])

        await asyncio.gather(*(check(s) for s in list(self.servers.values())))
        self._index()
        return self.status()

    async def _await_ready(self, srv: Server, ready: asyncio.Future, timeout_s: float) -> None:
        try:
            await asyncio.wait_for(asyncio.shield(ready), timeout_s)
            srv.status = "ok"
            logger.info("MCP {}: {} tools", srv.name, len(srv.tools))
        except Exception as e:  # one broken server never blocks the others
            srv.status = "error"
            srv.error = f"no answer within {timeout_s:.0f} s" if isinstance(e, TimeoutError) else _describe(e)
            srv.tools = []
            if srv.task:
                srv.task.cancel()  # cancels only its own task, where its contexts live
            logger.warning("MCP {} failed: {}", srv.name, srv.error)

    async def _serve(self, srv: Server, spec: dict, ready: asyncio.Future) -> None:
        """Connects, reports ready, then holds the connection open until stop(); entered and exited in this task."""
        try:
            async with AsyncExitStack() as stack:
                await self._connect(srv, spec, stack)
                if not ready.done():
                    ready.set_result(None)
                await srv.stop.wait()
        except BaseException as e:
            if not ready.done():
                ready.set_exception(e if isinstance(e, Exception) else RuntimeError("cancelled"))
            elif not srv.stop.is_set():  # it was working and the connection died
                srv.status, srv.error = "error", f"disconnected: {_describe(e)}"
                logger.warning("MCP {} {}", srv.name, srv.error)
            if isinstance(e, asyncio.CancelledError):
                raise

    async def _connect(self, srv: Server, spec: dict, stack: AsyncExitStack) -> None:
        from mcp import ClientSession, StdioServerParameters

        if "url" in spec:
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

            http = await stack.enter_async_context(create_mcp_http_client(headers=_expand(spec.get("headers", {}))))
            streams = await stack.enter_async_context(streamable_http_client(spec["url"], http_client=http))
        else:
            from mcp.client.stdio import stdio_client

            params = StdioServerParameters(command=spec["command"], args=[_expand(a) for a in spec.get("args", [])],
                                           env={**os.environ, **_expand(spec.get("env", {}))},
                                           cwd=_expand(spec.get("cwd")) or None)
            streams = await stack.enter_async_context(stdio_client(params))
        session = await stack.enter_async_context(ClientSession(streams[0], streams[1]))
        await session.initialize()
        srv.session = session
        listed = await session.list_tools()
        default_risk = spec.get("risk", "read")
        overrides = spec.get("tools", {})
        for t in listed.tools:
            o = overrides.get(t.name, {})
            if o.get("enabled") is False:
                continue
            risk = o.get("risk", default_risk)
            if risk not in RISKS:
                raise ValueError(f"tool {t.name}: risk must be one of {RISKS}")
            srv.tools.append(Tool(server=srv.name, name=t.name, llm_name=_llm_name(srv.name, t.name),
                                  description=t.description or t.title or t.name, schema=t.input_schema or {},
                                  risk=risk, voice=bool(spec.get("voice", False)),
                                  timeout_s=float(spec.get("timeout_s", 30))))

    def schemas(self, channel: str) -> list[dict]:
        return [t.openai() for t in self.tools.values() if channel != "voice" or t.voice]

    async def call(self, llm_name: str, args: dict) -> tuple[bool, str]:
        """Runs a tool and returns (ok, text for the model). Never raises: failures go back to the model."""
        tool = self.tools.get(llm_name)
        if not tool:
            return False, f"Unknown tool {llm_name}."
        srv = self.servers[tool.server]  # approvals for outbound/destructive happen in the agent (AG-18) first
        if srv.status != "ok":
            return False, f"Tool unavailable: the {srv.name} server is not connected ({srv.error})."
        session = srv.session
        from ah import flow
        try:
            res = await asyncio.wait_for(session.call_tool(tool.name, args), timeout=tool.timeout_s)
        except Exception as e:
            flow.emit("tools", f"mod:{srv.name}", f"{tool.name}: {type(e).__name__}", ok=False)
            return False, f"Tool error: {type(e).__name__}: {e}"
        flow.emit("tools", f"mod:{srv.name}", tool.name, ok=not getattr(res, "is_error", False))
        parts = []
        for c in getattr(res, "content", None) or []:
            parts.append(getattr(c, "text", None) or f"[{getattr(c, 'type', 'content')}]")
        if not parts and getattr(res, "structured_content", None) is not None:
            parts.append(json.dumps(res.structured_content, ensure_ascii=False))
        text = "\n".join(parts) or "(no output)"
        return not getattr(res, "is_error", False), text[:16000]

    def status(self) -> list[dict]:
        return [{"name": s.name, "status": s.status, "error": s.error,
                 "tools": [{"name": t.name, "risk": t.risk, "voice": t.voice} for t in s.tools]}
                for s in sorted(self.servers.values(), key=lambda s: s.name)]

    async def close(self, timeout_s: float = 5) -> None:
        """Each server task leaves its own contexts; whatever doesn't within the timeout is cancelled."""
        tasks = [s.task for s in self.servers.values() if s.task and not s.task.done()]
        for s in self.servers.values():
            s.stop.set()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=timeout_s)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)


def _describe(e: BaseException) -> str:
    """The root cause, not anyio's "unhandled errors in a TaskGroup" wrapper."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return f"{type(e).__name__}: {e}"


def _llm_name(server: str, tool: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}__{tool}")[:64]


def _expand(v):
    """${VAR} in config values, from the environment or `.env`, so tokens never sit in mcp.json. ${AH_ROOT} is the
    install folder, so a shipped mcp.json works wherever it's installed."""
    if isinstance(v, dict):
        return {k: _expand(x) for k, x in v.items()}
    if isinstance(v, str):
        env = {"AH_ROOT": str(ROOT), **env_file(), **os.environ}
        return re.sub(r"\$\{(\w+)\}", lambda m: env.get(m[1], m[0]), os.path.expandvars(v))
    return v
