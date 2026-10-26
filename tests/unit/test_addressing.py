import pytest

from ah.voice.addressing import (BACKCHANNEL, STOP, Context, addressed, approval_answer, name_only, starts_with,
                                 vocative)

AL = ["air", "ayr"]


@pytest.mark.parametrize("text,want", [
    ("Ayre, what time is it?", True), ("hey Ayre what's up", True), ("what's the weather, Ayre?", True),
    ("Air, me conta uma coisa", True), ("I told Ayre yesterday about it", False), ("the air is cold", False),
])
def test_vocative(text, want):
    assert vocative(text, "Ayre", AL) is want


BT = ["b.t.", "b t", "bee tee", "beaty", "beatty", "bt-7274", "bt7274"]


@pytest.mark.parametrize("text,want", [
    ("BT, status report", True), ("Bee tee, are you there?", True), ("Beatty what's the plan", True),
    ("Beety, how are you", True),  # misheard, near the "beaty" alias
    ("But I think we should go", False), ("Bit of a problem here", False), ("Bet it rains later", False),
])
def test_short_name_bt(text, want):
    """Regression: a two-letter name matched "but" by the loose sound check."""
    from ah.voice.addressing import loose_address
    assert (vocative(text, "BT", BT) or loose_address(text, "BT", BT)) is want


def test_name_only_and_wake():
    assert name_only("Ayre?", "Ayre", AL) and name_only("hey Ayre", "Ayre", AL)
    assert not name_only("Ayre, lights off", "Ayre", AL)
    assert starts_with("Hey Ayre, lights off", "hey ayre") and not starts_with("lights off hey ayre", "hey ayre")


@pytest.mark.parametrize("text,want", [("yes", True), ("Yeah, do it.", True), ("pode", True), ("sim, manda", True),
                                       ("no", False), ("não", False), ("cancel that", False), ("hmm what?", None),
                                       ("no, go ahead", False)])
def test_approval_grammar(text, want):
    assert approval_answer(text) is want


def test_stop_and_backchannel():
    assert STOP.search("stop") and STOP.search("Espera!") and not STOP.search("stop the music in the kitchen")
    assert BACKCHANNEL.search("mm-hm") and BACKCHANNEL.search("yeah") and not BACKCHANNEL.search("yeah but why")


def ctx(**kw):
    base = dict(mode="natural", window_open=False, ptt=False, focused=False, verdict="owner", allow_guests=False)
    return Context(**{**base, **kw})


def test_misheard_names_and_always():
    al = ["air", "aire", "eyre"]  # part of Ayre's own alias list
    for t in ["Eyra, what time is it?", "Ira, can you tell me the weather?", "Ayra me conta uma coisa"]:
        assert addressed(t, "Ayre", al, ctx()), t
    for t in ["Here is the thing", "Are you coming tonight", "the game starts at eight"]:
        assert not addressed(t, "Ayre", al, ctx()), t
    assert addressed("the game starts at eight", "Ayre", al, ctx(mode="always"))
    assert not addressed("hello", "Ayre", al, ctx(mode="always", verdict="other"))  # the TV, once enrolled


def test_addressing_rules():
    q = "what's on my calendar"
    assert not addressed(q, "Ayre", AL, ctx())  # owner, no name, no window
    assert addressed("Ayre, " + q, "Ayre", AL, ctx())
    assert addressed(q, "Ayre", AL, ctx(window_open=True))
    assert addressed(q, "Ayre", AL, ctx(ptt=True))
    assert not addressed("Ayre, " + q, "Ayre", AL, ctx(mode="muted"))
    assert not addressed("Ayre, " + q, "Ayre", AL, ctx(mode="ptt"))
    # the TV says her name: ignored unless guests are allowed
    assert not addressed("Ayre, " + q, "Ayre", AL, ctx(verdict="other"))
    assert addressed("Ayre, " + q, "Ayre", AL, ctx(verdict="other", allow_guests=True))
    # uncertain = owner inside a window, other outside it (SPK-05)
    assert addressed(q, "Ayre", AL, ctx(verdict="uncertain", window_open=True))
    assert not addressed("Ayre, " + q, "Ayre", AL, ctx(verdict="uncertain"))
    # wake word: outside a window the turn must start with the phrase
    assert addressed("hey ayre " + q, "Ayre", AL, ctx(mode="wake_word", wake_phrase="hey ayre"))
    assert not addressed("Ayre, " + q, "Ayre", AL, ctx(mode="wake_word", wake_phrase="hey ayre"))
