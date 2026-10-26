"""Fish Speech engine without the model: WAV-stream parsing, voice registration (409 kept, 404 -> files), and the
request it sends. A tiny aiohttp server stands in for tools/api_server.py."""
import asyncio
import struct

import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestServer

from ah.config import Config
from ah.persona import Persona
from ah.speech import tts_engine
from ah.speech.tts_engine import FishSpeechEngine, pcm_chunks


async def parts(*chunks):
    for c in chunks:
        yield c


def test_pcm_chunks_skip_header_and_carry_odd_bytes():
    pcm = struct.pack("<4h", 0, 16384, -16384, 32767)
    data = b"RIFF" + b"\0" * 40 + pcm  # 44-byte header
    async def go():
        return [c async for c in pcm_chunks(parts(data[:30], data[30:47], data[47:]))]  # header and sample split
    out = np.concatenate(asyncio.run(go()))
    assert np.allclose(out, [0, 0.5, -0.5, 32767 / 32768])


def serve(add_status=200):
    seen = {"adds": [], "tts": None}

    async def health(r):
        return web.json_response({"status": "ok"})

    async def add(r):
        form = await r.post()
        seen["adds"].append((form["id"], form["text"], len(form["audio"].file.read())))
        return web.json_response({}, status=add_status)

    async def tts(r):
        seen["tts"] = await r.json()
        resp = web.StreamResponse()
        await resp.prepare(r)
        await resp.write(b"\0" * 44 + struct.pack("<2h", 8192, -8192))
        return resp

    app = web.Application()
    app.router.add_get("/v1/health", health)
    app.router.add_post("/v1/references/add", add)
    app.router.add_post("/v1/tts", tts)
    return app, seen


def engine_for(tmp_path, url):
    cfg = Config()
    cfg.paths.models_root = str(tmp_path)
    cfg.tts.fishspeech_url = url
    v = tmp_path / "voices"
    v.mkdir(exist_ok=True)
    import soundfile as sf
    sf.write(str(v / "bt.wav"), np.zeros(16000, np.float32), 16000)
    (v / "bt.txt").write_text("Pilot, standing by.", "utf-8")
    return FishSpeechEngine(cfg, Persona(id="bt", name="BT", voice="bt"))


def test_registers_voice_and_streams(tmp_path):
    async def go():
        app, seen = serve(add_status=409)  # already saved: fine
        async with TestServer(app) as s:
            url = str(s.make_url("")).rstrip("/")
            e = await asyncio.to_thread(engine_for, tmp_path, url)
            chunks = [c async for c in e.stream("Protocol three.", "en-US")]
        return seen, e, chunks
    seen, e, chunks = asyncio.run(go())
    assert seen["adds"][0][:2] == ("bt", "Pilot, standing by.") and seen["adds"][0][2] > 44
    assert seen["tts"] == {"text": "Protocol three.", "reference_id": "bt", "format": "wav", "streaming": True,
                           "normalize": True, "use_memory_cache": "on"}
    assert np.allclose(np.concatenate(chunks), [0.25, -0.25]) and e.voice_status["en"] == "bt (cloned)"


def test_old_server_gets_reference_files(tmp_path, monkeypatch):
    monkeypatch.setattr(tts_engine, "ROOT", tmp_path)

    async def go():
        app, seen = serve(add_status=404)  # v1.5: no add endpoint
        async with TestServer(app) as s:
            await asyncio.to_thread(engine_for, tmp_path, str(s.make_url("")).rstrip("/"))
    asyncio.run(go())
    ref = tmp_path / "runtime" / "fish-speech" / "references" / "bt"
    assert (ref / "bt.wav").exists() and (ref / "bt.lab").read_text("utf-8") == "Pilot, standing by."


def test_slow_engine_loads_in_background(monkeypatch):
    """Fish compiles for minutes at startup: voice must not wait. The fallback speaks until it's ready."""
    import threading

    gate = threading.Event()

    class Slow(tts_engine.TTSEngine):
        name, slow_start, languages = "slow", True, {"en"}

        def __init__(self, cfg, persona):
            gate.wait(5)

    class Quick(tts_engine.TTSEngine):
        name, languages = "quick", {"en", "pt"}

        def __init__(self, cfg, persona):
            pass

    monkeypatch.setitem(tts_engine.ENGINES, "slow", Slow)
    monkeypatch.setitem(tts_engine.ENGINES, "quick", Quick)
    cfg = Config()
    cfg.tts.engine, cfg.tts.live_engine, cfg.tts.fallback_engine = "slow", "slow", "quick"
    t = tts_engine.TTS(cfg, Persona(id="p", name="P"))  # returns at once
    assert t.engine_for("en-US", live=True).name == "quick"
    gate.set()
    for th in threading.enumerate():
        if th.name == "tts-slow":
            th.join(5)
    assert t.engine_for("en-US", live=True).name == "slow"


def test_no_clip_means_fallback(tmp_path):
    e = object.__new__(FishSpeechEngine)
    e.cfg = Config()
    try:
        e.set_persona(Persona(id="x", name="X", voice=""))
    except RuntimeError as err:
        assert "no voice clip" in str(err)
    else:
        raise AssertionError("a persona without a clip must fall back to the stock engine")
