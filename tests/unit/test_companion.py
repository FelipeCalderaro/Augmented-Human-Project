import types

from ah.agent import companion
from ah.config import Config


def test_quiet_hours():
    assert companion.quiet("23-08", 23) and companion.quiet("23-08", 3) and not companion.quiet("23-08", 8)
    assert companion.quiet("13-14", 13) and not companion.quiet("13-14", 14)


def core_with(**voice):
    v = dict(session=True, muted=False, in_discord=False, user_speaking=False, agent_state="idle",
             last_owner_voice=0.0, last_spoke=0.0, away=lambda: False, window_open=lambda: False)
    v.update(voice)
    cfg = Config()
    cfg.companion.quiet_hours, cfg.companion.chance = "", 1.0  # never quiet, always rolls yes
    return types.SimpleNamespace(cfg=cfg, voice=types.SimpleNamespace(**v), profile="desk", last_opener=0.0)


def test_due_only_when_idle_and_present():
    now = 10_000.0
    assert companion.due(core_with(), now)
    assert not companion.due(core_with(last_owner_voice=now - 60), now)  # talked a minute ago
    assert not companion.due(core_with(muted=True), now)
    assert not companion.due(core_with(away=lambda: True), now)  # not at the PC
    assert not companion.due(core_with(window_open=lambda: True), now)  # mid-conversation
