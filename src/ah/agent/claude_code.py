"""A stronger model on demand: Claude Code, headless (`claude -p`), on the user's Claude subscription: the token
from `claude setup-token` (run once, logged in with their account) as CLAUDE_CODE_OAUTH_TOKEN in .env. It uses the
subscription's usage, never API credits: an ANTHROPIC_API_KEY in the environment is removed for the call.

Every use asks first, every time: the task (and any files it reads) leave this PC, and it uses the subscription's
limits. The tool is never offered "always" (meta always_ask). Without files it only answers; with files it may read
and edit inside the workspace folder, never run commands. The one exception is the user's own setting,
claude.think_in_background (off by default): background runs then use it for thinking without asking, no files,
within a daily budget.
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import shutil
import time
from pathlib import Path

from loguru import logger
from pydantic import BaseModel, Field

from ah import config
from ah.agent.tools import Tool


class AskClaude(BaseModel):
    task: str = Field(description="The whole task, self-contained: Claude doesn't see this conversation")
    files: bool = Field(False, description="Let it read and edit files in the workspace folder; else it only answers")


def executable(path: str) -> str:
    """The Claude Code CLI: the configured path or PATH, else the copy the Claude desktop app ships.
    # ponytail: the bundled copy moves with each app update; install the CLI on PATH to pin it."""
    if found := shutil.which(path):
        return found
    bundled = glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\Claude-Data\*\claude-code\*\*\claude.exe"))
    return max(bundled, key=os.path.getmtime) if bundled else ""


async def ask(cfg, task: str, files: bool = False) -> tuple[bool, str]:
    token, exe = config.secret("CLAUDE_CODE_OAUTH_TOKEN"), executable(cfg.claude.path)
    if not token:
        return False, ("Claude isn't connected: run `claude setup-token` once and paste the token in Settings → "
                       "Integrations → Claude.")
    if not exe:
        return False, "Claude Code isn't installed (the `claude` command). Install it, or set claude.path."
    args = [exe, "-p", task, "--output-format", "json"]
    if cfg.claude.model:
        args += ["--model", cfg.claude.model]
    if files:  # edits allowed, commands still refused (headless: anything needing a prompt is denied)
        args += ["--permission-mode", "acceptEdits"]
    workspace = Path(os.path.expandvars(str(cfg.paths.workspace)))
    workspace.mkdir(parents=True, exist_ok=True)
    # The subscription token only: an API key or auth token would take precedence and bill API credits instead.
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    t0 = time.monotonic()
    logger.info("claude: asking ({} chars, model {}, files {})", len(task), cfg.claude.model or "default", files)
    proc = await asyncio.create_subprocess_exec(*args, cwd=workspace, env=env, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), cfg.claude.timeout_min * 60)
    except TimeoutError:
        proc.kill()
        return False, f"Claude didn't finish within {cfg.claude.timeout_min} min."
    try:
        r = json.loads(out)
    except ValueError:
        return False, f"Claude Code failed: {(err or out).decode(errors='replace')[:300]}"
    logger.info("claude: {} in {:.0f} s", "error" if r.get("is_error") else "done", time.monotonic() - t0)
    if r.get("is_error"):
        return False, f"Claude: {r.get('result', 'failed')}"
    return True, str(r.get("result", ""))[:8000]


USES: dict[str, int] = {}  # date -> calls today, for the background budget


def standing(cfg, channel: str, args: dict) -> bool:
    """claude.think_in_background (off by default; the user turns it on): background runs may ask Claude without
    asking the user, read-only (no workspace files), up to claude.background_daily_max calls a day."""
    return (cfg.claude.think_in_background and channel == "background" and not args.get("files")
            and USES.get(time.strftime("%Y-%m-%d"), 0) < cfg.claude.background_daily_max)


def tools(core) -> list[Tool]:
    async def ask_claude(task: str, files: bool) -> tuple[bool, str]:
        day = time.strftime("%Y-%m-%d")
        USES[day] = USES.get(day, 0) + 1
        return await ask(core.cfg, task, files)

    return [Tool(
        "ask_claude", "Hand a hard task to Claude, a much stronger model in the cloud (the user's Claude "
        "subscription): deep analysis, tricky code, long documents, careful writing. Only when it's beyond you or "
        "the user asks for Claude. Write the task fully: it can't see this conversation. Always asks the user first.",
        ask_claude, AskClaude, risk="outbound", timeout_s=3600,
        channels=frozenset({"text", "telegram", "background"}),  # minutes of work: from voice, delegate it
        summary=lambda a: f"Send to Claude (cloud, your subscription){' with workspace files' if a.get('files') else ''}: "
                          f"{a.get('task', '')[:140]}",
        meta={"always_ask": True, "standing": lambda channel, args: standing(core.cfg, channel, args)})]
