"""Manner of speech for emotional TTS (IndexTTS-2): persona baseline + the reply's [[emotion]] tag, sent per
sentence; engines without emotion control get none. And the new engines are registered."""
import types

from ah import persona as personas
from ah.speech import tts_engine as te


def test_payload_blends_reply_emotion_over_persona_baseline():
    bt = {"calm": 0.75, "intensity": 0.45}
    neutral = te.emotion_payload(bt, "neutral")
    assert neutral == {"vector": [0, 0, 0, 0, 0, 0, 0, 0.75], "alpha": 0.45}  # BT at rest: calm, low intensity
    sad = te.emotion_payload(bt, "sad")
    v = dict(zip(te.EMOTION_DIMS, sad["vector"]))
    assert v["sad"] > 0.3 and v["calm"] < 0.75 and sad["alpha"] == 0.45  # the emotion shows, his restraint stays
    assert te.emotion_payload({}, "neutral") is None  # no style, no tag: the engine's own reading
    assert te.emotion_payload({}, "happy")["vector"][0] == 0.45


def test_sidecar_sends_emotion_only_where_supported():
    e = object.__new__(te.IndexTTS2Engine)
    e.style, e.has_emotion = {"calm": 0.6, "melancholic": 0.35, "intensity": 0.6}, True
    te.set_emotion("warm")
    body = e._body("The fire still burns.", "en-US")
    assert body["text"] == "The fire still burns." and len(body["emotion"]["vector"]) == 8
    te.set_emotion("no-such-tag")  # unknown tags fall back to neutral
    assert te._current["emotion"] == "neutral"
    e.has_emotion = False  # Chatterbox / Qwen3: plain requests
    assert "emotion" not in e._body("Hi.", "en-US")
    assert {"chatterbox", "indextts2", "qwen3", "ming"} <= set(te.ENGINES)
    assert all(te.ENGINES[n].slow_start for n in ("chatterbox", "indextts2", "qwen3", "ming"))  # never block voice start
    ports = [e.port for e in te.ENGINES.values() if getattr(e, "port", 0)]
    assert len(ports) == len(set(ports))
    from ah.agent import anilist_auth, calendar  # fixed sign-in redirects: Qwen3 on 8773 broke Google sign-in
    assert not set(ports) & {calendar.REDIRECT_PORT, anilist_auth.PORT, 8766, 8767, 8769, 8775}


def test_sidecar_streams_chunks_as_they_are_made():
    """Ming's sidecar sends audio per decoded chunk (chunked HTTP); the engine reads it as it arrives."""
    import asyncio
    import threading
    import types
    from http.server import ThreadingHTTPServer

    import numpy as np

    from ah.speech import tts_engine as te
    from ah.speech import tts_sidecar as sc

    class Fake:
        sample_rate, languages, emotion = 24000, ["en"], False

        def stream(self, text, lang, emotion):
            for v in (0.25, 0.5):
                yield np.full(240, v, np.float32)

    sc.backend, sc.args = Fake(), types.SimpleNamespace(backend="ming")
    server = ThreadingHTTPServer(("127.0.0.1", 0), sc.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    eng = te.MingEngine.__new__(te.MingEngine)
    eng.url, eng.has_emotion, eng.style = f"http://127.0.0.1:{server.server_address[1]}", False, {}

    async def read():
        return [c async for c in eng.stream("Hello.", "en-US")]
    try:
        audio = np.concatenate(asyncio.run(read()))
    finally:
        server.shutdown()
    assert audio.size == 480 and abs(audio[0] - 0.25) < 1e-3 and abs(audio[-1] - 0.5) < 1e-3


def test_voice_style_round_trips_in_persona_toml():
    p = personas.create("Style Test")
    p.voice_style = {"calm": 0.6, "melancholic": 0.35, "intensity": 0.6}
    personas.save(p)
    assert personas.load(p.id).voice_style == {"calm": 0.6, "melancholic": 0.35, "intensity": 0.6}
    personas.delete(p.id)
