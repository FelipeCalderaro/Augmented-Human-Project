import pytest

from ah.voice.bridge_llm import TagStripper


@pytest.mark.parametrize("deltas,text,emotions", [
    (["[[warm]] Hello."], "Hello.", ["warm"]),
    (["[", "[wa", "rm]", "] Hel", "lo."], "Hello.", ["warm"]),
    (["Hi. [[sad]] Oh."], "Hi. Oh.", ["sad"]),
    (["[[bogus]] Hi"], "Hi", []),
    (["[[warm] I am here."], "I am here.", ["warm"]),  # half-closed, as Gemma writes it
    (["[[warm]", "] I am here."], "I am here.", ["warm"]),  # second bracket in a later delta
    (["a [b] c"], "a [b] c", []),
    (["ends with ["], "ends with [", []),
])
def test_strip(deltas, text, emotions):
    got = []
    s = TagStripper(got.append)
    out = "".join(s.push(d) for d in deltas) + s.flush()
    assert out == text and got == emotions
