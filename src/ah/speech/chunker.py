"""ClauseChunker: LLM token stream -> speakable chunks as early as possible (6.10, CHK-01..03, CHK-08).

A punctuation mark is a boundary only once the next character is whitespace, which is the one-character
lookahead that keeps "3.5", "1,000", "3:30", "e.g." and URLs whole.
"""
from __future__ import annotations

import re

SENTENCE_END = ".!?…"
CLAUSE_MARK = ",;:—"
CLOSERS = "\"')]”’»"
ABBREVIATIONS = {"e.g", "i.e", "etc", "mr", "mrs", "ms", "dr", "sr", "sra", "srta", "prof", "st", "vs", "jr", "no", "approx"}


class ClauseChunker:
    def __init__(self, first_clause_words: int = 3, first_max_words: int = 8,
                 later_clause_words: int = 12, later_max_words: int = 30):
        self.buf = ""
        self.first = True
        self.limits = (first_clause_words, first_max_words, later_clause_words, later_max_words)

    @classmethod
    def sentences(cls) -> "ClauseChunker":
        """Sentence-sized chunks, the default. Engines like Pocket TTS speak each chunk as a whole utterance
        (capitalized, closed with a full stop), so a clause cut ("Okay then, let me look at your calendar")
        lands with sentence-final intonation and the next piece restarts: it sounds cut off. Only a sentence
        longer than 20 words breaks at a clause mark, and one past 30 at a word."""
        return cls(first_clause_words=20, first_max_words=30, later_clause_words=25, later_max_words=40)

    @classmethod
    def live(cls, first_clause: bool = True) -> "ClauseChunker":
        """Sentences, except that the reply's first piece may end at a comma 6+ words in (tts.first_clause):
        first audio sooner, and only that one comma pays the intonation cost described above."""
        return cls(first_clause_words=6 if first_clause else 20, first_max_words=30, later_clause_words=25,
                   later_max_words=40)

    def push(self, delta: str) -> list[str]:
        """Feed one LLM text delta; returns the chunks completed by it (usually zero or one)."""
        self.buf += delta
        out = []
        while (cut := self._find_cut()) is not None:
            chunk, self.buf = self.buf[:cut].strip(), self.buf[cut:].lstrip()
            if chunk:
                out.append(chunk)
                self.first = False
        return out

    def flush(self) -> list[str]:
        chunk, self.buf = self.buf.strip(), ""
        self.first = True
        return [chunk] if chunk else []

    def _find_cut(self) -> int | None:
        clause_words, max_words = self.limits[:2] if self.first else self.limits[2:]
        words = 0
        in_word = False
        for i, ch in enumerate(self.buf):
            if ch.isspace():
                if in_word:
                    words += 1
                    in_word = False
                    if words >= max_words:
                        return i
                continue
            in_word = True
            nxt = self.buf[i + 1] if i + 1 < len(self.buf) else ""
            if not nxt.isspace():  # end of buffer, or "3.5" / "1,000" / "x.com": not (yet) a boundary
                continue
            if ch in SENTENCE_END and not self._is_abbreviation(i):
                return i + 1
            if ch in CLOSERS and i > 0 and self.buf[i - 1] in SENTENCE_END:  # 'said "hi." Then'
                return i + 1
            if ch in CLAUSE_MARK and words + 1 >= clause_words:
                return i + 1
        return None

    def _is_abbreviation(self, dot: int) -> bool:
        if self.buf[dot] != ".":
            return False
        word = self.buf[:dot].rsplit(None, 1)[-1] if self.buf[:dot].strip() else ""
        return word.lower().lstrip("(\"'") in ABBREVIATIONS or bool(re.fullmatch(r"[A-Za-z]", word))


# --- speakable-text normalizer (CHK-04) -------------------------------------------------------------

_CODE_BLOCK = re.compile(r"```.*?(```|$)", re.S)
_URL = re.compile(r"https?://\S+|www\.\S+")
_MARKDOWN = re.compile(r"[*_#`~>]+|^\s*(?:[-+]|\d+\.)\s+", re.M)
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s?%")
_ORDINAL_EN = re.compile(r"\b(\d+)(st|nd|rd|th)\b")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_CURRENCY = {"en": [("R$", "reais"), ("$", "dollars"), ("€", "euros"), ("£", "pounds")],
             "pt": [("R$", "reais"), ("US$", "dólares"), ("$", "dólares"), ("€", "euros"), ("£", "libras")]}
_LINK = {"en": "a link", "pt": "um link"}


def _n2w(lang: str):
    from num2words import num2words
    nlang = "pt_BR" if lang == "pt" else "en"
    return lambda x, **kw: num2words(x, lang=nlang, **kw)


def _parse_number(s: str, lang: str):
    # en: 1,000.5   pt: 1.000,5
    thousands, decimal = (",", ".") if lang == "en" else (".", ",")
    if re.fullmatch(rf"\d{{1,3}}(\{thousands}\d{{3}})+(\{decimal}\d+)?", s) or thousands not in s:
        s = s.replace(thousands, "").replace(decimal, ".")
    else:  # "3,5" in en or "3.5" in pt: read the separator as a decimal point anyway
        s = s.replace(thousands, ".")
    return float(s) if "." in s else int(s)


_lexicon: dict = {"pattern": None, "said": {}}


def set_pronunciations(words: dict[str, str]) -> None:
    """The pronunciation dictionary (tts.pronunciations + the persona's): {"written": "said"}, whole words, any
    case. ponytail: one active list, set by the TTS facade on start and persona switch, like the current emotion."""
    said = {k.lower(): v for k, v in words.items() if k.strip() and v.strip()}
    keys = sorted(said, key=len, reverse=True)  # "BT-7274" before "BT"
    _lexicon["said"] = said
    _lexicon["pattern"] = re.compile(r"(?<!\w)(" + "|".join(map(re.escape, keys)) + r")(?!\w)", re.I) if keys else None


def normalize(text: str, lang: str = "en-US") -> str:
    """Pronunciations first (before numbers become words), then markdown, emoji and code out; URLs -> "a link";
    numbers, times, currency, percent -> words."""
    if p := _lexicon["pattern"]:
        text = p.sub(lambda m: _lexicon["said"][m[0].lower()], text)
    lang = "pt" if lang.lower().startswith("pt") else "en"
    words = _n2w(lang)
    text = _CODE_BLOCK.sub(" ", text)
    text = _URL.sub(_LINK[lang], text)
    text = _MARKDOWN.sub("", text)
    text = _EMOJI.sub("", text)
    text = _TIME.sub(lambda m: _say_time(int(m[1]), int(m[2]), lang, words), text)
    for sym, name in _CURRENCY[lang]:
        text = re.sub(re.escape(sym) + r"\s?(\d+(?:[.,]\d+)*)", lambda m: _say_money(_parse_number(m[1], lang), name, lang, words), text)
    text = _PERCENT.sub(lambda m: f"{words(_parse_number(m[1], lang))} {'percent' if lang == 'en' else 'por cento'}", text)
    if lang == "en":
        text = _ORDINAL_EN.sub(lambda m: words(int(m[1]), to="ordinal"), text)
    text = _NUMBER.sub(lambda m: words(_parse_number(m[0], lang)), text)
    return re.sub(r"\s+", " ", text).strip()


def _say_money(amount, name: str, lang: str, words) -> str:
    whole, cents = int(amount), round((amount - int(amount)) * 100)
    if not cents:
        return f"{words(whole)} {name}"
    return f"{words(whole)} {name} {'and' if lang == 'en' else 'e'} {words(cents)} {'cents' if lang == 'en' else 'centavos'}"


def _say_time(h: int, m: int, lang: str, words) -> str:
    if lang == "pt":
        return words(h) if m == 0 else f"{words(h)} e {words(m)}"
    if m == 0:
        return f"{words(h)} o'clock"
    return f"{words(h)} oh {words(m)}" if m < 10 else f"{words(h)} {words(m)}"
