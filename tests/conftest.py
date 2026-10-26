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
