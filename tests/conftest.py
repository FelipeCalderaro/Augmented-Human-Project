import os
import tempfile

import pytest

# Tests never touch the real data/ folder (agent.db, memory, skills): ah.config reads AH_DATA at import.
os.environ.setdefault("AH_DATA", tempfile.mkdtemp(prefix="ah-test-data-"))


@pytest.fixture(autouse=True)
def _keep_running_sidecars(monkeypatch):
    """Building a TTS stops voice sidecars it doesn't use: in a test that would stop the real running ones."""
    from ah.speech import tts_engine
    monkeypatch.setattr(tts_engine, "free_sidecars", lambda keep: None)


@pytest.fixture(autouse=True)
def _no_real_model_servers(monkeypatch):
    """Tests never start the real d1 or embedding llama-servers (they see the installed models): one booting in
    the background answered a later test that expected "not installed", and the suite failed only sometimes.
    A test that wants a model patches decide.ask / rank.embed itself."""
    from ah.agent import decide, rank
    monkeypatch.setattr(decide, "model_file", lambda: None)
    monkeypatch.setattr(rank, "model_file", lambda: None)
