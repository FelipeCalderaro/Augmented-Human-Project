"""Self-extension (the "plugins" layer of Harness²-style self-improvement): when the agent lacks a capability, it can
build one, with the user's yes, and plug it in as a new MCP server without a restart.

- Asked first, every time: build_capability is always_ask (never "always"), so each new project (or a rework of an
  existing one) is approved by the user before anything starts. One build at a time, a few a day: no runaway.
- Built by Claude Code (the user's subscription, set up in Settings → Integrations → Claude), headless, many turns,
  inside a Docker container that sees only the project's folder (data/capabilities/<name>, mounted at /work).
- The project's contract (SPEC.md): a FastMCP server in server.py over stdio, its tests in test_server.py, its
  dependencies installed into /work/.deps. The build counts only when the tests pass in a fresh container.
- It runs sandboxed too: the hub starts it with `docker run -i` on the same image, so code the agent wrote never runs
  on the PC itself. Its tools start at risk "write": each use asks until the user trusts it.
- Plugging in announces it ("builder" → "mod:<name>" on the flow), so the Flow view and the console's ring grow a
  row for it; every call of its tools lights that row.
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import time
from pathlib import Path

from loguru import logger
from pydantic import BaseModel, Field

from ah import config
from ah.agent.tools import Tool

IMAGE = "ah-sandbox:1"
DOCKERFILE = config.ROOT / "deploy" / "sandbox"
HOME = config.DATA / "capabilities"
BUILD_MIN, MAX_TURNS, DAILY_MAX = 45, 80, 3
_state = {"busy": "", "day": "", "count": 0}

SPEC = """# {name}

## What it's for
{purpose}

## Details
{details}

## Contract (don't change it)
- An MCP server in `server.py`, using FastMCP (`from mcp.server.fastmcp import FastMCP`), run with
  `python server.py` and speaking MCP over stdio. Tools with clear names, docstrings and typed arguments: an agent
  reads them to decide when to call each. Return short plain text or small JSON.
- Tests in `test_server.py` (pytest) that call the tool functions directly; they must pass.
- Dependencies in `requirements.txt`, installed with `pip install --target /work/.deps -r requirements.txt`
  (PYTHONPATH=/work/.deps is set when it runs). The base image already has `mcp` and `pytest`.
- Secrets never go in files: read them from environment variables and say which in README.md.
- You're in a sandbox that only sees this folder. Don't try to reach the host.
- Finish with a README.md: what it does, its tools, any environment variables it needs.
"""


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40]


async def _run(*args: str, cwd: Path | None = None, env: dict | None = None, timeout: float = 600) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*args, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 124, f"timed out after {timeout / 60:.0f} min"
    return proc.returncode or 0, out.decode(errors="replace")


def mount(d: Path) -> list[str]:
    return ["-v", f"{d}:/work", "-w", "/work", "-e", "PYTHONPATH=/work/.deps"]


def server_spec(d: Path) -> dict:
    """How the hub runs it: in the sandbox image, stdio through `docker run -i`, asking before each use."""
    return {"command": "docker", "args": ["run", "-i", "--rm", *mount(d), IMAGE, "python", "server.py"],
            "risk": "write", "startup_timeout_s": 90, "timeout_s": 60, "built": time.strftime("%Y-%m-%d %H:%M")}


async def ready(cfg) -> str:
    """Why a build can't start, or ""."""
    if not config.secret("CLAUDE_CODE_OAUTH_TOKEN"):
        return "Claude isn't connected: run `claude setup-token` once and paste the token in Settings → Integrations → Claude."
    code, out = await _run("docker", "info", "--format", "{{.ServerVersion}}", timeout=30)
    if code:
        return "Docker isn't running: start Docker Desktop, then ask again."
    return ""


async def build(core, name: str, purpose: str, details: str) -> tuple[bool, str]:
    """The whole build: image, spec, Claude Code in the sandbox, tests in a fresh container, plug in."""
    from ah import flow

    d = HOME / slug(name)
    rework = (d / "server.py").exists()
    card = core.board.add(f"{'Improve' if rework else 'Build'} capability: {name}", project="Capabilities",
                          notes=purpose, status="doing") if getattr(core, "board", None) else None

    def step(what: str, ok: bool = True) -> None:
        logger.info("capability {}: {}", name, what)
        flow.emit("builder", "builder", f"{name}: {what}", ok=ok)

    def done(ok: bool, text: str) -> tuple[bool, str]:
        if card:
            core.board.update(card, status="done" if ok else "waiting", notes=f"{purpose}\n\n{text}"[:3900])
        step(text[:200], ok)
        return ok, text

    if code := (await _run("docker", "image", "inspect", IMAGE, timeout=60))[0]:
        step("building the sandbox image (first time, a few minutes)")
        code, out = await _run("docker", "build", "-t", IMAGE, str(DOCKERFILE), timeout=1800)
        if code:
            return done(False, f"The sandbox image didn't build: {out[-400:]}")
    d.mkdir(parents=True, exist_ok=True)
    (d / "SPEC.md").write_text(SPEC.format(name=name, purpose=purpose, details=details or "(none)"), "utf-8")
    task = (f"{'Improve the existing capability in this folder' if rework else 'Build the capability'} described "
            "in SPEC.md, following its contract exactly. Install the dependencies as it says, run the tests until "
            "they pass, then write README.md. Work only in /work.")
    env = {**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": config.secret("CLAUDE_CODE_OAUTH_TOKEN")}
    env = {k: v for k, v in env.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}  # subscription only
    args = ["docker", "run", "--rm", *mount(d), "-e", "CLAUDE_CODE_OAUTH_TOKEN", IMAGE,
            "claude", "-p", task, "--dangerously-skip-permissions", "--max-turns", str(MAX_TURNS), "--output-format", "json"]
    if core.cfg.claude.model:
        args[-4:-4] = ["--model", core.cfg.claude.model]
    step("Claude Code is building it in the sandbox")
    code, out = await _run(*args, env=env, timeout=BUILD_MIN * 60)
    (d / "build.log").write_text(out, "utf-8")
    if code or not (d / "server.py").exists():
        return done(False, f"The build didn't finish ({'code ' + str(code)}): {out[-400:]}")
    step("testing it in a fresh sandbox")
    code, out = await _run("docker", "run", "--rm", *mount(d), IMAGE, "python", "-m", "pytest", "-q", timeout=600)
    if code:
        return done(False, f"Its tests failed, so it isn't plugged in. Folder: {d}\n{out[-600:]}")
    srv = await core.hub.add(slug(name), server_spec(d)) if core.hub else None
    if not srv or srv.status != "ok":
        return done(False, f"Built and tested, but it didn't start: {srv.error if srv else 'no MCP hub'}")
    tools = ", ".join(t.name for t in srv.tools)
    return done(True, f"{name} is plugged in, with {len(srv.tools)} tools: {tools}. Each use asks you first until you "
                      f"trust it. Folder: {d}")


def tools(core) -> list[Tool]:
    class Build(BaseModel):
        name: str = Field(description="Short name for the capability, e.g. 'spotify control' (an existing name reworks it)")
        purpose: str = Field(description="What it must let you do, and why the user needs it: the goal, in plain words")
        details: str = Field("", description="APIs, accounts, edge cases, anything that helps build it right")

    async def build_capability(name: str, purpose: str, details: str) -> tuple[bool, str]:
        if why := await ready(core.cfg):
            return False, why
        day = time.strftime("%Y-%m-%d")
        if _state["day"] != day:
            _state.update(day=day, count=0)
        if _state["busy"]:
            return False, f"Already building {_state['busy']}: one project at a time."
        if _state["count"] >= DAILY_MAX:
            return False, f"That's {DAILY_MAX} builds today, the daily limit. Tomorrow, or raise it in capabilities.py."
        _state.update(busy=name, count=_state["count"] + 1)

        async def run():
            try:
                ok, text = await build(core, name, purpose, details)
            except Exception as e:  # never silent: the user approved it and waits for an answer
                logger.exception("capability build")
                ok, text = False, f"The build of {name} failed: {e}"
            finally:
                _state["busy"] = ""
            await core.notify(text if ok else f"Building {name} didn't work. {text}", "normal")

        asyncio.create_task(run(), name=f"build:{slug(name)}")
        return True, (f"Started building {name} in the sandbox (Claude Code, up to {BUILD_MIN} min). It's on the board; "
                      "I'll tell them when it's plugged in or if it fails.")

    return [Tool("build_capability", "Build yourself a new capability you don't have yet (or improve one you built): "
                 "a plug-in module written and tested by Claude Code in an isolated sandbox, then plugged into your "
                 "tools without a restart. For when the user needs something no tool of yours can do. Always asks the "
                 "user first; one build at a time.", build_capability, Build, risk="outbound", timeout_s=120,
                 channels=frozenset({"voice", "text", "telegram", "background"}),
                 summary=lambda a: f"Build a new capability with Claude Code in a sandbox: {a.get('name')}: "
                                   f"{a.get('purpose', '')[:160]}",
                 meta={"always_ask": True})]
