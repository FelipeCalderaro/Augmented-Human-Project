"""Animations for analyses and reports: the agent writes a ManimGX scene (Manim CE's API), it renders to MP4, and the
video goes to the user's Telegram next to the report's PDF. https://github.com/academa-labs/manimgx

No Docker (the PC has no room for its VM): ManimGX runs natively in its own Python 3.13 venv (runtime\\manimgx, set
up by uv on first use, like CosyVoice's), drawing with wgpu on the GPU. The scene is model-written code, so before it
runs, `check` allows only drawing: whitelisted imports, no files, no OS, no eval, no dunder tricks.
"""
from __future__ import annotations

import ast
import shutil
import time

from loguru import logger
from pydantic import BaseModel, Field

from ah import config
from ah.agent.capabilities import _run, slug
from ah.agent.tools import Tool

VENV = config.ROOT / "runtime" / "manimgx" / ".venv"
OUT = config.DATA / "renders"
SIZE = ("-r", "1280x720", "--fps", "30")  # small and quick; a phone screen doesn't need 1080p60
IMPORTS = {"manimgx", "math", "numpy", "random", "itertools", "functools", "colorsys", "typing", "dataclasses"}
CALLS = {"open", "exec", "eval", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals",
         "vars", "input", "breakpoint", "exit", "quit", "help", "memoryview", "type", "object"}
# Reachable through an allowed module (manimgx imports os; numpy reads and writes files).
ATTRS = {"os", "sys", "subprocess", "shutil", "pathlib", "socket", "importlib", "builtins", "ctypes", "io",
         "load", "save", "savez", "savez_compressed", "loadtxt", "savetxt", "genfromtxt", "fromfile", "tofile",
         "memmap", "DataSource", "ctypeslib", "system", "popen", "remove", "unlink", "rmdir", "write_text"}


def normalize(code: str) -> str:
    """Manim CE habits every model has, made to work instead of failing the render: `from manim import *` and bare
    names (WHITE, Write, DOWN), and a render call or `if __name__` block at the end (the scene class is rendered by
    the CLI). Unparseable code is returned as is, for check() to report."""
    code = code.replace("from manim import", "from manimgx import").replace("import manim\n", "import manimgx as manim\n")
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    tree.body = [n for n in tree.body if not isinstance(n, ast.Expr | ast.If)]
    return "from manimgx import *\nimport manimgx as m\n" + ast.unparse(tree) + "\n"


def check(code: str) -> str:
    """Why this scene may not run, or "". ponytail: an AST allowlist, not a real sandbox: it stops file, OS and
    network access a model would write, not a determined escape; a container (deploy/sandbox) when there's room."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"Syntax error, line {e.lineno}: {e.msg}"
    for n in ast.walk(tree):
        if isinstance(n, ast.Import | ast.ImportFrom):
            mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]
            if bad := [x for x in mods if x.split(".")[0] not in IMPORTS]:
                return f"Import not allowed in a scene: {', '.join(bad)} (only {', '.join(sorted(IMPORTS))})"
        elif isinstance(n, ast.Name) and (n.id in CALLS or n.id.startswith("__")):
            return f"Not allowed in a scene: {n.id}"
        elif isinstance(n, ast.Attribute) and (n.attr in ATTRS or (n.attr.startswith("__") and n.attr != "__init__")):
            return f"Not allowed in a scene: .{n.attr}"
    if not any(isinstance(n, ast.ClassDef) for n in tree.body):
        return "No scene: write one class extending m.Scene with construct()."
    return ""


class Scene(BaseModel):
    title: str = Field(description="What it shows, a few words; the video's caption.")
    code: str = Field(description="A Python file with one class extending Scene (or ThreeDScene) and its "
                                  "construct(): Manim CE's API; every Manim name (Text, Write, WHITE, DOWN…) is "
                                  "already imported. Only the class: it's rendered for you, so no render() call. "
                                  "Use Manim's real arguments: next_to(obj, DOWN, buff=0.3), Text(..., weight=BOLD), "
                                  "move_to(ORIGIN) to center, VGroup(a, b).arrange(DOWN). "
                                  "10-30 seconds. Drawing only: no files, images, network or os; numpy and math are "
                                  "fine.")


async def _install() -> str:
    """The venv on first use (a 55 MB wheel, ~1 min), or why it couldn't be made."""
    exe = VENV / "Scripts" / "manimgx.exe"
    if exe.exists():
        return ""
    uv = shutil.which("uv") or str(config.ROOT.parent / "uv.exe")  # installed: beside the app folder
    logger.info("animate: setting up ManimGX in {} (first time)", VENV)
    for args in (("venv", str(VENV), "--python", "3.13", "--allow-existing"),
                 ("pip", "install", "--python", str(VENV / "Scripts" / "python.exe"), "manimgx")):
        code, out = await _run(uv, *args, timeout=900)
        if code:
            return f"Couldn't set up ManimGX: {out[-300:]}"
    return ""


async def render(title: str, code: str) -> tuple[bool, str]:
    """(True, mp4 path) or (False, why), the error's tail for the model to fix its scene."""
    code = normalize(code)
    if why := check(code):
        return False, f"{why}. Fix the scene and try again."
    if why := await _install():
        return False, why
    d = OUT / f"{time.strftime('%Y-%m-%d-%H%M%S')}-{slug(title) or 'scene'}"
    d.mkdir(parents=True)
    (d / "scene.py").write_text(code, "utf-8")
    t0 = time.perf_counter()
    rc, out = await _run(str(VENV / "Scripts" / "manimgx.exe"), "render", "scene.py", *SIZE, cwd=d, timeout=600)
    videos = sorted(d.rglob("*.mp4"), key=lambda p: p.stat().st_mtime)
    if rc or not videos:
        logger.warning("animate {!r}: failed ({}): {}", title, rc, out[-300:])
        return False, (f"The scene didn't render. Fix that line and try again (up to three times); if it still "
                       f"fails, tell them plainly the animation didn't work:\n{out[-1500:]}")
    logger.info("animate {!r}: {} in {:.0f} s", title, videos[-1].name, time.perf_counter() - t0)
    return True, str(videos[-1])


def tools(core) -> list[Tool]:
    async def animate(title: str, code: str) -> tuple[bool, str]:
        ok, out = await render(title, code)
        if not ok:
            return False, out
        ub, tg = getattr(core, "userbot", None), core.telegram
        if ub and await ub.send_video(out, title):
            return True, "Rendered and sent to their Telegram."
        if tg and tg.ready():
            await tg.send_video(out, title)
            return True, "Rendered and sent to their Telegram."
        return True, f"Rendered, but Telegram isn't connected: it's at {out}."

    return [Tool("animate",
                 "Render a short animation (ManimGX, Manim CE's API) and send it to the user's Telegram. Use it in an "
                 "analysis or report when motion explains better than text: a process step by step, a change over "
                 "time, a comparison, a flow between parts, a formula. Not for simple answers. Takes a minute or two; "
                 "on an error, fix the scene from the message and call it again.",
                 animate, Scene, risk="write", channels=frozenset({"background", "text", "telegram"}), timeout_s=900,
                 summary=lambda a: f"Render an animation: {a.get('title')}")]
