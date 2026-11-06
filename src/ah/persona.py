"""Personas: who the agent is. The system is generic; a persona supplies the character.

Each persona is a folder `data/personas/<id>/`:
  persona.toml   name, description, voice clip, stock fallback voices, ASR name aliases, avatar color
  SOUL.md        the character prompt (block [1] of every prompt, 6.9.3); {name} and {user_name} are filled in

Bundled personas (`persona/personas/<id>/`) are copied in on first run and then belong to the user. The active
one is `[persona] active` in config/ah.toml. Memory about the user is shared by all personas; conversation
history is kept per persona.
"""
from __future__ import annotations

import re
import shutil
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from ah.config import DATA, ROOT, toml_value, write_atomic

BUNDLED = ROOT / "persona" / "personas"
TEMPLATE = "_template"
PERSONAS = DATA / "personas"
AVATAR_EXTS = ("png", "jpg", "jpeg")


def avatar_of(pid: str) -> Path | None:
    """The persona's picture (data/personas/<id>/avatar.png or .jpg): Discord and Telegram profiles use it."""
    return next((p for p in (PERSONAS / pid / f"avatar.{e}" for e in AVATAR_EXTS) if p.exists()), None)
FIELDS_DOC = {
    "name": "What the persona is called, and the word that addresses it.",
    "description": "One line shown in Settings.",
    "voice": "Reference clip models\\voices\\<voice>.wav to clone; empty uses the stock voices below.",
    "pocket_stock_voice": "Pocket TTS stock voice when there is no clip or cloning is unavailable.",
    "kokoro_voices": "Kokoro voice per language (the always-available fallback engine).",
    "name_aliases": "How speech recognition tends to mishear the name; mapped back to the name when vocative.",
    "color": "Avatar tint.",
    "voice_style": ("Manner of speech for engines with emotion control (IndexTTS-2): a baseline mix of happy, angry, "
                    "sad, afraid, disgusted, melancholic, surprised, calm (0-1), and intensity (0-1). Each reply's "
                    "emotion is blended over it."),
    "model": ("Preferred language model (its id in Settings -> Models), loaded when this persona is active and no "
              "game holds the GPU; empty uses the desk model."),
    "pronunciations": ("How to say words the voice gets wrong, as {\"written\" = \"said\"}: whole words, any case "
                       "(\"C.C.\" = \"See See\"). Added to the shared list in Settings -> Speech."),
    "tone": "The emotion its voice falls back to when a reply carries no [[emotion]] tag (neutral, warm, serious...).",
    "reminder": ("One line on how it sounds, repeated right before each message: a long chat drifts back to a "
                 "generic assistant voice without it."),
    "lines": ("Its own wording of the stock lines, one picked at random: filler (a reply is slow), ack (a tool is "
              "slow), empty (it has nothing to say), error (something broke)."),
    "max_sentences": "Most sentences one spoken reply may have; the rest isn't said (its tools still run).",
    "bond": ("How close it is with the user: assistant, friend or partner (Settings -> Persona -> Relationship). "
             "The wellbeing rules hold in every mode."),
    "work": ("Words that only come up when it talks about its story from outside (a regex, any case: \"NieR\"); a "
             "sentence with one is dropped and the reply asked again. Empty when the title is a word of its own "
             "world (Sword Art Online)."),
}


class Persona(BaseModel):
    id: str = ""
    name: str
    description: str = ""
    voice: str = ""
    pocket_stock_voice: str = "alba"
    kokoro_voices: dict[str, str] = Field(default_factory=lambda: {"en-US": "af_heart", "pt-BR": "pf_dora"})
    name_aliases: list[str] = Field(default_factory=list)
    color: str = "#ff4f3a"
    voice_style: dict[str, float] = Field(default_factory=dict)
    pronunciations: dict[str, str] = Field(default_factory=dict)
    model: str = ""
    tone: str = "neutral"
    reminder: str = ""
    lines: dict[str, list[str]] = Field(default_factory=dict)
    max_sentences: int = 3
    bond: Literal["assistant", "friend", "partner"] = "friend"
    work: str = ""
    soul: str = ""  # SOUL.md, kept beside persona.toml

    def toml(self) -> str:
        lines = []
        for key, doc in FIELDS_DOC.items():
            lines.append(f"# {doc}")
            lines.append(f"{key} = {toml_value(getattr(self, key))}")
        return "\n".join(lines) + "\n"


def render(text: str, persona: Persona, user_name: str) -> str:
    """Fills {name} and {user_name}; any other braces are left as written."""
    return text.replace("{name}", persona.name).replace("{user_name}", user_name or "the user")


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "persona"


def seed() -> None:
    """Copies bundled personas the user doesn't have yet; after that they are the user's to edit."""
    PERSONAS.mkdir(parents=True, exist_ok=True)
    for src in BUNDLED.iterdir():
        if src.is_dir() and src.name != TEMPLATE and not (PERSONAS / src.name).exists():
            shutil.copytree(src, PERSONAS / src.name)


def _path(pid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", pid or ""):
        raise ValueError(f"invalid persona id {pid!r}")
    return PERSONAS / pid


def load(pid: str) -> Persona:
    d = _path(pid)
    if not (d / "persona.toml").exists():
        raise FileNotFoundError(f"no persona {pid!r} in {PERSONAS}")
    raw = tomllib.loads((d / "persona.toml").read_text("utf-8"))
    soul = (d / "SOUL.md").read_text("utf-8") if (d / "SOUL.md").exists() else ""
    return Persona(id=pid, soul=soul, **raw)


def list_all() -> list[Persona]:
    if not PERSONAS.exists():
        return []
    return [load(d.name) for d in sorted(PERSONAS.iterdir()) if (d / "persona.toml").exists()]


def save(p: Persona) -> Persona:
    d = _path(p.id)
    d.mkdir(parents=True, exist_ok=True)
    write_atomic(d / "persona.toml", p.toml())
    write_atomic(d / "SOUL.md", p.soul)
    return p


def create(name: str, description: str = "") -> Persona:
    """A new persona from the template, under a free id derived from the name."""
    base, n = slug(name), 2
    pid = base
    while _path(pid).exists():
        pid, n = f"{base}-{n}", n + 1
    tpl = BUNDLED / TEMPLATE
    raw = tomllib.loads((tpl / "persona.toml").read_text("utf-8"))
    raw.update(name=name.strip(), description=description.strip())
    p = save(Persona(id=pid, soul=(tpl / "SOUL.md").read_text("utf-8"), **raw))
    if (tpl / "eval.json").exists():  # its checks (scripts/persona_eval.py), filled in by whoever writes the character
        shutil.copy(tpl / "eval.json", _path(pid) / "eval.json")
    return p


def delete(pid: str) -> None:
    shutil.rmtree(_path(pid))
