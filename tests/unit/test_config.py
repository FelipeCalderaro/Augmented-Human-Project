"""Config (Section 10): TOML + env overrides, save/load round trip, .env secrets edited in place."""
import tomllib

from ah import config
from ah.config import Config


def test_env_overrides_parse_json_and_keep_strings(tmp_path, monkeypatch):
    p = tmp_path / "ah.toml"
    p.write_text('[companion]\nidle_minutes = 10\n[general]\nuser_name = "Ann"\n', "utf-8")
    monkeypatch.setenv("AH_COMPANION__IDLE_MINUTES", "30")
    monkeypatch.setenv("AH_DISCORD__GUILD_IDS", '["123456789012345678"]')
    monkeypatch.setenv("AH_GENERAL__USER_NAME", "Bob")  # not JSON: stays a string
    c = config.load(p)
    assert c.companion.idle_minutes == 30 and c.general.user_name == "Bob"
    assert c.discord.guild_ids == ["123456789012345678"]  # snowflakes stay exact strings


def test_save_load_roundtrip(tmp_path):
    c = Config()
    c.general.boot_greeting = 'Hi "{user}" | Hello'
    c.games.exe_allowlist = ["a.exe", "b c.exe"]
    c.phone.home = "-23.5,-46.6"
    p = tmp_path / "ah.toml"
    config.save(c, p)
    tomllib.loads(p.read_text("utf-8"))  # valid TOML
    assert config.load(p) == c


def test_toml_value_inline_tables():
    assert config.toml_value({"a": 1, "b": [True, "x"]}) == '{ "a" = 1, "b" = [true, "x"] }'


def test_set_secret_replaces_or_appends(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("# keep me\nA=1\nTELEGRAM_BOT_TOKEN=old\n", "utf-8")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)  # set_secret also exports; undone after the test
    monkeypatch.delenv("OTHER", raising=False)
    config.set_secret("TELEGRAM_BOT_TOKEN", "new", env)
    config.set_secret("OTHER", "x", env)
    text = env.read_text("utf-8")
    assert "# keep me" in text and text.count("TELEGRAM_BOT_TOKEN=") == 1
    assert config.env_file(env) == {"A": "1", "TELEGRAM_BOT_TOKEN": "new", "OTHER": "x"}


def test_defaults_are_valid_and_complete():
    c = Config()
    assert c.general.reply_language == "en-US" and c.harness.enabled and c.phone.stale_minutes == 180
    assert set(Config.model_validate(c.model_dump()).model_dump()) == set(c.model_dump())
