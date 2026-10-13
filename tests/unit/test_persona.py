import pytest

from ah import persona as ps


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "PERSONAS", tmp_path / "personas")
    ps.seed()
    return ps


def test_bundled_personas_seed_and_load(store):
    ayre = store.load("ayre")
    assert ayre.name == "Ayre" and ayre.voice == "ayre" and "{user_name}" in ayre.soul
    assert "_template" not in [p.id for p in store.list_all()]


def test_create_edit_roundtrip(store):
    p = store.create("Mira Okafor", "Dry-witted navigator.")
    assert p.id == "mira-okafor" and p.soul.startswith("# {name}")
    assert store.create("Mira Okafor").id == "mira-okafor-2"  # ids never collide
    p.voice, p.name_aliases, p.kokoro_voices = "mira", ["meera"], {"en-US": "bf_emma"}
    store.save(p)
    back = store.load("mira-okafor")
    assert (back.voice, back.name_aliases, back.kokoro_voices, back.description) == \
        ("mira", ["meera"], {"en-US": "bf_emma"}, "Dry-witted navigator.")


def test_render_fills_names():
    p = ps.Persona(name="Mira")
    assert ps.render("{name} helps {user_name}.", p, "Felipe") == "Mira helps Felipe."
    assert ps.render("{name} helps {user_name}.", p, "") == "Mira helps the user."


@pytest.mark.parametrize("bad", ["../etc", "A B", "", "x/y"])
def test_rejects_unsafe_ids(store, bad):
    with pytest.raises(ValueError):
        store.load(bad)
