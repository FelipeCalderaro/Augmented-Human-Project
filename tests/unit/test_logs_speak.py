"""Settings → Logs (tail, then only new lines; only files in the logs folder) and Settings → Speak (text in the
persona's voice, saved as WAV)."""
import asyncio
import io
import types

import numpy as np
import soundfile as sf
from aiohttp.test_utils import TestClient, TestServer

from ah.api import server
from ah.config import Config

AUTH = {"Authorization": "Bearer t"}


class Engine:
    name, sample_rate = "fake", 24000

    async def stream(self, text, lang):
        yield np.full(2400, 0.1, np.float32)


def core_with(tmp_path):
    cfg = Config()
    cfg.general.data_dir = str(tmp_path)
    voice = types.SimpleNamespace(engines=types.SimpleNamespace(engine_for=lambda lang: Engine()))
    return types.SimpleNamespace(cfg=cfg, events=server.Events(), voice=voice, persona=types.SimpleNamespace(id="lucy"))


def run(core, test):
    async def go():
        async with TestClient(TestServer(server.make_app(core, "t"))) as c:
            return await test(c)
    return asyncio.run(go())


def test_log_tail_then_only_new_lines(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "core.log").write_text("".join(f"line {i}\n" for i in range(5000)), "utf-8")
    (logs / "secret.txt").write_text("no", "utf-8")
    (tmp_path / "outside.log").write_text("no", "utf-8")

    async def t(c):
        r = await (await c.get("/api/logs", headers=AUTH)).json()
        assert r["file"] == "core.log" and r["files"] == ["core.log"] and r["text"].rstrip().endswith("line 4999")
        assert len(r["text"]) <= server.LOG_TAIL_START  # a tail, not the whole file
        with open(logs / "core.log", "a", encoding="utf-8") as f:
            f.write("ERROR new thing\n")
        r2 = await (await c.get(f"/api/logs?file=core.log&offset={r['offset']}", headers=AUTH)).json()
        assert r2["text"].rstrip() == "ERROR new thing"  # only what's new
        for bad in ("..%2Foutside.log", "secret.txt", "nope.log"):
            assert (await (await c.get(f"/api/logs?file={bad}", headers=AUTH)).json())["text"] == ""
    run(core_with(tmp_path), t)


def test_speak_returns_and_saves_wav(tmp_path):
    async def t(c):
        r = await c.post("/api/speak", json={"text": "Hello, Night City.", "emotion": "warm"}, headers=AUTH)
        assert r.status == 200 and r.headers["Content-Type"] == "audio/wav"
        audio, sr = sf.read(io.BytesIO(await r.read()))
        saved = r.headers["X-Saved-To"]
        assert sr == 24000 and len(audio) == 2400 and "lucy-hello-night-city" in saved
        assert (await c.post("/api/speak", json={"text": " "}, headers=AUTH)).status == 400
        r = await c.post("/api/speak", json={"text": "Not this one", "save": False}, headers=AUTH)
        assert "X-Saved-To" not in r.headers  # saving off: played, not kept...
        s = await c.post("/api/speak/save?text=Kept%20later", data=await r.read(), headers=AUTH)
        assert "lucy-kept-later" in (await s.json())["saved"]  # ...until Save is pressed
        assert (await c.post("/api/speak/save", data=b"not audio", headers=AUTH)).status == 400
    run(core_with(tmp_path), t)
    assert len(list((tmp_path / "tts" / "generated").glob("*.wav"))) == 2
