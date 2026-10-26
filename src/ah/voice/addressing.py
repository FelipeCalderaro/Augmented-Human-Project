"""Addressing policy (6.7), barge-in words (6.13) and the voice approval grammar (APR-02): pure decisions on
text that is already there (ADDR-06: within 5 ms of commit, never waiting on a model).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_YES = r"yes|yeah|yep|yup|sure|ok(?:ay)?|do it|go ahead|go for it|confirm(?:ed)?|please do|sim|pode|manda|confirma|claro|isso|vai"
_NO = r"no|nope|nah|cancel|stop|don't|do not|never mind|não|nao|cancela|para|deixa|nem"
YES = re.compile(rf"^\W*(?:{_YES})\b", re.I)
ALWAYS = re.compile(r"\b(always|from now on|don't ask again|sempre|não pergunt[ae] mais)\b", re.I)  # trust ledger
NO = re.compile(rf"^\W*(?:{_NO})\b", re.I)
# BRG-04: said while she speaks, these stop her without starting a turn.
STOP = re.compile(r"^\W*(?:stop|wait|hold on|enough|shh+|quiet|para|espera|chega|silêncio)\W*$", re.I)
# BRG-01: backchannels never interrupt.
BACKCHANNEL = re.compile(r"^\W*(?:m+-?h+m+|uh-?huh|uhum|aham|yeah|yes|yep|right|ok(?:ay)?|sure|sei|tá|ta|sim|"
                         r"hm+|ah|oh|i see|got it|cool|nice|uh+|um+|é)\W*$", re.I)


def approval_answer(text: str) -> bool | None:
    """APR-02: yes / no by a fixed grammar, None when it's neither (re-ask once, then deny)."""
    if NO.search(text) and not ALWAYS.search(text):  # "no, go ahead" is ambiguous: a no first wins, failing closed
        return False
    if YES.search(text) or ALWAYS.match(text.strip(" .!")):  # "always" alone is a yes
        return True
    return None


def names_pattern(name: str, aliases: list[str]) -> str:
    return "|".join(re.escape(n) for n in sorted({name, *aliases}, key=len, reverse=True) if n)


def vocative(text: str, name: str, aliases: list[str]) -> bool:
    """The name at the start (optionally after a greeting), at the end, or set off by commas: "Ayre, ...",
    "hey Ayre ...", "... right, Ayre?". Not "I told Ayre yesterday"."""
    names = names_pattern(name, aliases)
    if not names:
        return False
    greet = r"(?:hey|hi|ok(?:ay)?|ei|oi|olá|ola|e aí|tchau|bye)"
    return bool(re.search(rf"^\W*(?:{greet}\W+)?(?:{names})\b", text, re.I)
                or re.search(rf"(?:^|[,;])\s*(?:{names})\s*(?:[,;.!?]|$)", text, re.I)
                or re.search(rf"\b(?:{names})\W*$", text, re.I))


def _sound(word: str) -> str:
    """A rough sound key: y as i, no h, no doubled letters, no trailing e ("Ayre" ~ "eira" ~ "air")."""
    w = re.sub(r"(.)\1+", r"\1", word.lower().replace("y", "i").replace("h", ""))
    return w.rstrip("e") or w


# Common words that sound like short names; never taken for one. # ponytail: grow it from the turn log.
_GREETING = r"(?:hey|hi|ok(?:ay)?|ei|oi|olá|ola|e aí)"
NOT_A_NAME = {"are", "here", "her", "era", "eye", "error", "area", "our", "hour", "ar", "aí", "ai", "ei",
              "titanfall", "titanic", "titans",  # near "Titan" (BT-7274), never him
              "but", "bet", "bit", "bat", "bot", "beat", "boat", "best", "beta",  # near "bete" (BT in Portuguese)
              "guarda", "guardar", "guardo", "guardei", "guardou",  # "keep" in Portuguese, near "guardiã" (Fire Keeper)
              "little", "light", "lights", "lit", "list", "lift", "lili", "lily", "lilly",  # near "Lilith"
              "lucky", "luck", "lucy's"}  # near "Lucy"
_FIRST_WORD = re.compile(rf"^\W*(?:{_GREETING}\W+)?(\w+)", re.I)


def loose_address(text: str, name: str, aliases: list[str]) -> bool:
    """The name as an accent or the recognizer bends it, but only as the first word ("Eyra, what's…",
    "Ayra me conta…"); or a request the Discord matcher recognizes ("hey, can you…")."""
    import difflib

    from ah.channels.discord_bot import explicitly_addressed

    m = _FIRST_WORD.match(text)
    word = m.group(1).lower() if m else ""
    if word in NOT_A_NAME:  # "Are you coming?" is said to someone else, whatever it sounds like
        return False
    if len(word) >= 3:
        # Keys of two sounds ("BT" -> "bt") are matched exactly only: "but", "bit", "bet" all come within 0.65.
        targets = [t for t in (_sound(n) for n in (name, *aliases) if n and " " not in n) if len(t) > 2]
        w = _sound(word)  # and a word two sounds shorter than the name isn't it ("bet" for "beaty")
        # Short names have many near neighbours ("Lena": lean, lend, line; "Tanya": thank): they need a closer match.
        need = lambda t: 0.8 if 3 < len(t) <= 5 else 0.65
        if any(len(w) >= len(t) - 1 and difflib.SequenceMatcher(None, w, t).ratio() >= need(t) for t in targets):
            return True
    return explicitly_addressed(text, name, aliases)


def name_only(text: str, name: str, aliases: list[str]) -> bool:
    """ADDR-03: just the name ("Ayre?", "hey Ayre"): answer "Yes?" at once and open a window."""
    names = names_pattern(name, aliases)
    return bool(names and re.fullmatch(rf"\W*(?:(?:hey|hi|ei|oi)\W+)?(?:{names})\W*", text, re.I))


def starts_with(text: str, phrase: str) -> bool:
    words = re.findall(r"\w+", phrase.lower())
    return bool(words) and re.findall(r"\w+", text.lower())[: len(words)] == words


@dataclass
class Context:
    mode: str  # natural | wake_word | ptt | muted
    window_open: bool
    ptt: bool
    focused: bool
    verdict: str  # owner | other | uncertain
    allow_guests: bool
    wake_phrase: str = ""


def addressed(text: str, name: str, aliases: list[str], c: Context) -> bool:
    """ADDR-01/02/05 and SPK-05. `uncertain` counts as the owner inside a conversation window, as other
    outside it; `other` needs guests allowed and the name."""
    if c.mode == "muted" or not text.strip():
        return False
    if c.ptt:
        return True
    if c.mode == "ptt":
        return False
    speaker = c.verdict if c.verdict != "uncertain" else ("owner" if c.window_open else "other")
    if c.mode == "always":  # every turn from the owner (the speaker check still keeps the TV out once enrolled)
        return speaker != "other" or c.allow_guests
    named = vocative(text, name, aliases) or loose_address(text, name, aliases)
    if speaker == "other":
        return c.allow_guests and named
    if c.window_open or c.focused:
        return True
    if c.mode == "wake_word":
        return starts_with(text, c.wake_phrase)
    return named
