"""Skills (6.9.6): data/skills/<name>/SKILL.md, YAML front matter (name, description) then instructions, the
same open format other agents use. The prompt lists name + description (block [5]); load_skill returns the body.
"""
from __future__ import annotations

import shutil

from pydantic import BaseModel

from ah.agent.tools import Tool
from ah.config import DATA, ROOT

BUNDLED = ROOT / "persona" / "skills"
DIR = DATA / "skills"


def seed() -> None:
    """Bundled skills are copied to data/skills, and updated there when the bundled one changes, unless the user
    edited their copy (it no longer matches what was last copied, kept as .bundled). Copies from before .bundled
    existed are updated once, the old one kept as SKILL.md.bak."""
    for src in BUNDLED.glob("*/SKILL.md") if BUNDLED.exists() else []:
        dst = DIR / src.parent.name / "SKILL.md"
        mark, new = dst.with_name(".bundled"), src.read_text("utf-8")
        if dst.exists():
            mine = dst.read_text("utf-8")
            if mine == new or (mark.exists() and mark.read_text("utf-8") != mine):  # current, or the user's own
                continue
            if not mark.exists():
                shutil.copy(dst, dst.with_suffix(".md.bak"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(new, "utf-8")
        mark.write_text(new, "utf-8")


def parse(text: str) -> tuple[dict, str]:
    """Front matter as `key: value` lines (values may contain colons, which strict YAML rejects unquoted)."""
    if text.startswith("---"):
        _, front, body = text.split("---", 2)
        meta = {k.strip(): v.strip().strip("'\"") for k, _, v in
                (line.partition(":") for line in front.splitlines()) if k.strip() and v.strip()}
        return meta, body.strip()
    return {}, text.strip()


def catalog() -> dict[str, str]:
    out = {}
    for f in sorted(DIR.glob("*/SKILL.md")):
        meta, _ = parse(f.read_text("utf-8"))
        out[str(meta.get("name") or f.parent.name)] = str(meta.get("description", "")).strip()
    return out


def prompt_block() -> str:
    skills = catalog()
    if not skills:
        return ""
    lines = "\n".join(f"- {n}: {d}" for n, d in skills.items())
    return f"# Skills\nWhen a request matches one, call load_skill(name) and follow it.\n{lines}"


class Load(BaseModel):
    name: str


async def load_skill(name: str) -> tuple[bool, str]:
    for f in DIR.glob("*/SKILL.md"):
        meta, body = parse(f.read_text("utf-8"))
        if name in (meta.get("name"), f.parent.name):
            return True, body
    return False, f"No skill named {name}. Available: {', '.join(catalog())}."


TOOLS = [Tool("load_skill", "Load a skill's instructions by name (listed under Skills).", load_skill, Load)]
