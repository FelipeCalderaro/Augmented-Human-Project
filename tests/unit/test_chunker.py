import re

import pytest

from ah.speech.chunker import ClauseChunker, normalize

# (reply, expected chunks). Each case is streamed three ways: char by char, by word-ish tokens, all at once.
CASES = [
    ("Hi.", ["Hi."]),
    ("Yes. I can do that.", ["Yes.", "I can do that."]),
    ("Sure, I'll check.", ["Sure, I'll check."]),  # clause mark after 1 word: too early (CHK-01)
    ("Okay then, let me look at your calendar for tomorrow.",
     ["Okay then, let me look at your calendar", "for tomorrow."]),  # 8-word cap... first chunk
    ("One two three, four five.", ["One two three,", "four five."]),
    ("One two three four five six seven eight nine ten.",
     ["One two three four five six seven eight", "nine ten."]),
    ("It costs 3.5 dollars. Fine.", ["It costs 3.5 dollars.", "Fine."]),
    ("About 1,000 people came. Wow.", ["About 1,000 people came.", "Wow."]),
    ("Meet at 3:30 today. Ok.", ["Meet at 3:30 today.", "Ok."]),
    ("Bring snacks, e.g. chips and dip. Done.", ["Bring snacks, e.g. chips and dip.", "Done."]),
    ("Dr. Silva called. Twice.", ["Dr. Silva called.", "Twice."]),
    ("A Sra. Costa ligou. Duas vezes.", ["A Sra. Costa ligou.", "Duas vezes."]),
    ("Well... maybe. Let's see.", ["Well...", "maybe.", "Let's see."]),
    ("See example.com/a.b for that. Ok.", ["See example.com/a.b for that.", "Ok."]),
    ('She said "hi." Then left.', ['She said "hi."', "Then left."]),
    ("Really? Yes! Great.", ["Really?", "Yes!", "Great."]),
    ("Claro, vou verificar agora mesmo. Pronto.", ["Claro, vou verificar agora mesmo.", "Pronto."]),
    ("Tudo bem; amanhã às 9:15 tem dentista, depois nada.",
     ["Tudo bem; amanhã às 9:15 tem dentista,", "depois nada."]),
    # later chunks: clause mark only after 12+ words (CHK-02)
    ("Done. First, the meeting moved to Friday, and then the dentist cancelled.",
     ["Done.", "First, the meeting moved to Friday, and then the dentist cancelled."]),
    ("Done. " + " ".join(["word"] * 35) + ".",
     ["Done.", " ".join(["word"] * 30), " ".join(["word"] * 5) + "."]),
    ("No trailing punctuation at all", ["No trailing punctuation at all"]),
]


def stream(text, mode):
    if mode == "chars":
        return list(text)
    if mode == "tokens":
        return re.findall(r"\s*\S{1,4}", text)
    return [text]


@pytest.mark.parametrize("mode", ["chars", "tokens", "whole"])
@pytest.mark.parametrize("text,expected", CASES)
def test_chunk_boundaries(text, expected, mode):
    c = ClauseChunker()
    out = []
    for delta in stream(text, mode):
        out += c.push(delta)
    out += c.flush()
    assert out == expected


@pytest.mark.parametrize("text,expected", [
    ("Okay then, let me look at your calendar for tomorrow.", ["Okay then, let me look at your calendar for tomorrow."]),
    ("Sure, I'll check. Done, it's on Friday.", ["Sure, I'll check.", "Done, it's on Friday."]),
    ("Dr. Silva called at 3:30, about the 1,000 forms. Twice.", ["Dr. Silva called at 3:30, about the 1,000 forms.", "Twice."]),
    (" ".join(["word"] * 22) + ", and the rest of it.", [" ".join(["word"] * 22) + ",", "and the rest of it."]),
])
def test_sentence_mode_keeps_sentences_whole(text, expected):
    for mode in ("chars", "tokens"):
        c = ClauseChunker.sentences()
        out = [chunk for d in stream(text, mode) for chunk in c.push(d)] + c.flush()
        assert out == expected


def test_first_chunk_emitted_before_input_ends():  # STR-01 for this stage
    c = ClauseChunker()
    text = "Sure thing, Felipe. I'll put it on your calendar for tomorrow morning."
    for i, ch in enumerate(text):
        if c.push(ch):
            assert i < len(text) - 1
            return
    raise AssertionError("no chunk before end of input")


@pytest.mark.parametrize("text,lang,expected", [
    ("**Sure!** Here's `code`", "en-US", "Sure! Here's code"),
    ("Look at https://x.com/a now", "en-US", "Look at a link now"),
    ("Veja https://x.com", "pt-BR", "Veja um link"),
    ("At 3:30 or 3:05 or 3:00", "en-US", "At three thirty or three oh five or three o'clock"),
    ("Às 9:15", "pt-BR", "Às nove e quinze"),
    ("It's $5 or 50%", "en-US", "It's five dollars or fifty percent"),
    ("Custa R$ 1.000,50", "pt-BR", "Custa mil reais e cinquenta centavos"),
    ("Only $2.99", "en-US", "Only two dollars and ninety-nine cents"),
    ("The 2nd of 1,000 items, 3.5 each", "en-US", "The second of one thousand items, three point five each"),
    ("Great 👍", "en-US", "Great"),
])
def test_normalize(text, lang, expected):
    assert normalize(text, lang) == expected
