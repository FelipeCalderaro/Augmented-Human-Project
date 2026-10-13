from ah.config import SECRET_KEYS, load_secrets


def test_generates_once_and_reuses(tmp_path, monkeypatch):
    for k in SECRET_KEYS:
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    env.write_text("# comment\nLIVEKIT_API_KEY=ahkey", "utf-8")  # no trailing newline
    first = load_secrets(env)
    assert first["LIVEKIT_API_KEY"] == "ahkey"
    assert len(first["LIVEKIT_API_SECRET"]) >= 32 and first["AH_API_TOKEN"]
    assert load_secrets(env) == first  # persisted, not regenerated
    assert "ahkeyAH_" not in env.read_text("utf-8")  # appended on a new line


def test_env_var_wins(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("AH_API_TOKEN=fromfile\n", "utf-8")
    monkeypatch.setenv("AH_API_TOKEN", "fromenv")
    assert load_secrets(env)["AH_API_TOKEN"] == "fromenv"
