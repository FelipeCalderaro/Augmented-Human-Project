"""ah-bench. Only `tts` so far: the measurable half of the TTS bake-off (TTS-05, TTS-12).

  ah-bench tts [--engines kokoro,pocket,cosyvoice] [--persona <id>] [--lines file.txt]

Per engine and line: time to first audio, synthesis time, real-time factor. WAVs go to out/tts/<engine>/
for Felipe's blind ranking; a summary goes to out/tts/summary.json.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from ah import config
from ah import persona as persona_store
from ah.speech.chunker import normalize
from ah.speech.tts_engine import ENGINES

# First-chunk-sized lines (3-8 words, TTS-05) and full sentences, in a companion's register.
LINES = {
    "en-US": [
        "Yes, I'm here.",
        "Checking your calendar.",
        "Felipe, you sound tired tonight.",
        "Your dentist appointment is tomorrow at 3:30.",
        "I moved the meeting to Friday, and let Marina know you'll be late.",
        "I can't confirm that yet, the calendar didn't answer. Want me to try again?",
    ],
    "pt-BR": [
        "Sim, estou aqui.",
        "Verificando sua agenda.",
        "Felipe, você parece cansado hoje.",
        "Sua consulta no dentista é amanhã às 15:30.",
        "Mudei a reunião para sexta e avisei a Marina que você vai se atrasar.",
        "Ainda não consigo confirmar, a agenda não respondeu. Quer que eu tente de novo?",
    ],
}


async def bench_engine(engine, lines: dict[str, list[str]], out: Path) -> list[dict]:
    rows = []
    for lang, texts in lines.items():
        if not engine.supports(lang):
            print(f"  {engine.name}: {lang} not supported, skipped")
            continue
        async for _ in engine.stream(normalize("Warming up.", lang), lang):  # first call pays lazy init
            pass
        for i, text in enumerate(texts):
            spoken = normalize(text, lang)
            t0 = time.perf_counter()
            ttfa, chunks = None, []
            async for chunk in engine.stream(spoken, lang):
                if ttfa is None:
                    ttfa = time.perf_counter() - t0
                chunks.append(chunk)
            total = time.perf_counter() - t0
            audio = np.concatenate(chunks) if chunks else np.zeros(1, np.float32)
            dur = len(audio) / engine.sample_rate
            sf.write(out / engine.name / f"{lang}-{i:02d}.wav", audio, engine.sample_rate)
            rows.append({"engine": engine.name, "lang": lang, "text": text, "words": len(spoken.split()),
                         "ttfa_ms": round(ttfa * 1000), "synth_ms": round(total * 1000),
                         "audio_s": round(dur, 2), "rtf": round(total / dur, 3)})
            r = rows[-1]
            print(f"  {lang} ttfa {r['ttfa_ms']:5d} ms  rtf {r['rtf']:.2f}  {text}")
    return rows


def rss_mb() -> float:
    import ctypes
    from ctypes import wintypes

    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + \
                   [(n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                    "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                    "PagefileUsage", "PeakPagefileUsage")]
    pmc = PMC(cb=ctypes.sizeof(PMC))
    ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
    return pmc.WorkingSetSize / 2**20


async def tts(args) -> None:
    cfg = config.load()
    persona = persona_store.load(args.persona or cfg.persona.active)
    lines = LINES
    if args.lines:
        lines = {}
        for line in Path(args.lines).read_text("utf-8").splitlines():
            if "\t" in line:
                lang, text = line.split("\t", 1)
                lines.setdefault(lang, []).append(text)
    out = Path("out/tts")
    summary = []
    for name in args.engines.split(","):
        (out / name).mkdir(parents=True, exist_ok=True)
        before = rss_mb()
        t0 = time.perf_counter()
        engine = ENGINES[name](cfg, persona)
        load_s = time.perf_counter() - t0
        ram = rss_mb() - before  # in-process engines only; the CosyVoice sidecar's memory is its own
        print(f"{name}: loaded in {load_s:.1f} s, +{ram:.0f} MB RAM in this process")
        try:
            rows = await bench_engine(engine, lines, out)
        finally:
            engine.close()
        short = [r["ttfa_ms"] for r in rows if r["words"] <= 8]
        summary.append({"engine": name, "load_s": round(load_s, 1), "ram_mb": round(ram),
                        "ttfa_ms_median_short": statistics.median(short) if short else None,
                        "rtf_median": statistics.median(r["rtf"] for r in rows) if rows else None,
                        "rows": rows})
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), "utf-8")
    print("\nengine      ttfa(short, p50)   rtf p50   ram")
    for s in summary:
        print(f"{s['engine']:<11} {s['ttfa_ms_median_short'] or '-':>10} ms      {s['rtf_median'] or '-':>6}   {s['ram_mb']} MB")
    print("TTS-05 target: ttfa <= 200 ms, rtf <= 0.3")


UTTERANCES = [("en-US", "am_adam", "Hi {name}, how are you doing today?"),
              ("en-US", "am_adam", "What is the capital of France?"),  # inside the conversation window
              ("pt-BR", "pm_alex", "{name}, me conta uma curiosidade rápida."),
              ("en-US", "am_adam", "Thanks. That's all for now."),
              # After the window closes, speech without her name must get no reply (6.7).
              ("en-US", "am_adam", "WAIT_WINDOW The game starts at eight tonight, don't forget the snacks.")]


async def loop(args) -> None:
    """End-to-end through the real room: joins as the desk participant, speaks synthesized utterances,
    and measures end of speech -> first audible sample of the persona's reply (the in-room half of 9.4;
    the virtual-cable version adds the UI's capture and playout)."""
    from livekit import rtc

    from ah.speech.tts_engine import KokoroEngine
    from ah.voice.session import AGENT_IDENTITY, DESK_IDENTITY, mint_token

    cfg = config.load()
    persona = persona_store.load(cfg.persona.active)
    voice = KokoroEngine(cfg, persona)
    room = rtc.Room()
    heard: asyncio.Queue = asyncio.Queue()

    async def listen(track):
        try:
            async for ev in rtc.AudioStream(track, sample_rate=24000, num_channels=1):
                pcm = np.frombuffer(ev.frame.data, np.int16)
                heard.put_nowait((time.perf_counter(), float(np.sqrt(np.mean((pcm / 32768.0) ** 2))) if pcm.size else 0.0))
        except Exception as e:
            print(f"  listener failed: {e!r}")

    def on_track(track, pub, p):
        print(f"  subscribed to {p.identity} {track.kind}")
        if track.kind == rtc.TrackKind.KIND_AUDIO and p.identity == AGENT_IDENTITY:
            asyncio.ensure_future(listen(track))

    room.on("track_subscribed", on_track)
    s = config.load_secrets()
    token = mint_token(s["LIVEKIT_API_KEY"], s["LIVEKIT_API_SECRET"],
                       cfg.livekit.room, DESK_IDENTITY, "bench")
    await room.connect(cfg.livekit.url, token)
    src = rtc.AudioSource(24000, 1, queue_size_ms=40)
    await room.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("mic", src),
                                               rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
    frame_n = 240  # 10 ms

    async def play(pcm: np.ndarray):
        pcm16 = (np.clip(pcm, -1, 1) * 32767).astype(np.int16)
        for i in range(0, len(pcm16), frame_n):
            chunk = pcm16[i:i + frame_n]
            if len(chunk) < frame_n:
                chunk = np.pad(chunk, (0, frame_n - len(chunk)))
            await src.capture_frame(rtc.AudioFrame(chunk.tobytes(), 24000, 1, frame_n))

    silence = np.zeros(24000, np.float32)
    await play(silence)
    # Joining as the desk triggers the persona's greeting: report it, and let it finish before measuring.
    t_join, greeted, quiet_since = time.perf_counter(), None, time.perf_counter()
    while time.perf_counter() - t_join < 12 and time.perf_counter() - quiet_since < (1.5 if greeted else 8):
        try:
            t, rms = await asyncio.wait_for(heard.get(), 0.5)
            if rms > 0.01:
                greeted = greeted or t
                quiet_since = t
        except asyncio.TimeoutError:
            pass
    print(f"  greeting: {'heard ' + str(round((greeted - t_join) * 1000)) + ' ms after joining' if greeted else 'none'}")
    results = []
    for lang, kvoice, text in UTTERANCES:
        text = text.format(name=persona.name)
        if text.startswith("WAIT_WINDOW "):
            text = text.removeprefix("WAIT_WINDOW ")
            print(f"  (waiting {cfg.addressing.window_s_desk + 2} s for the conversation window to close)")
            for _ in range(cfg.addressing.window_s_desk + 2):
                await play(np.zeros(24000, np.float32))
        audio = voice.kokoro.create(text, voice=kvoice, lang=voice.LANG_CODES[lang[:2]])[0]
        while not heard.empty():
            heard.get_nowait()
        await play(audio)
        t_end = time.perf_counter()
        first = None
        frames, peak = 0, 0.0
        feeder = asyncio.ensure_future(play(np.zeros(24000 * 15, np.float32)))  # keep the mic open, silent
        try:
            while time.perf_counter() - t_end < 12:
                try:
                    t, rms = await asyncio.wait_for(heard.get(), 1)
                except asyncio.TimeoutError:
                    continue
                frames, peak = frames + 1, max(peak, rms)
                if rms > 0.01 and t > t_end:
                    first = t
                    break
            # let her finish: wait for 1.5 s of silence
            quiet_since = time.perf_counter()
            while time.perf_counter() - quiet_since < 1.5:
                try:
                    t, rms = await asyncio.wait_for(heard.get(), 0.5)
                    if rms > 0.01:
                        quiet_since = t
                except asyncio.TimeoutError:
                    pass
        finally:
            feeder.cancel()  # let the cancelled capture settle: the next capture_frame failed with InvalidState
            await asyncio.gather(feeder, return_exceptions=True)
            await asyncio.sleep(0.1)
        ms = round((first - t_end) * 1000) if first else None
        results.append(ms)
        print(f"  {ms if ms is not None else 'no reply':>8} ms  {text}   ({frames} frames, peak rms {peak:.3f})")
    await room.disconnect()
    ok = [r for r in results if r is not None]
    if ok:
        print(f"end of speech -> first audio: median {statistics.median(ok):.0f} ms over {len(ok)} turns (C-5: < 1000 ms)")


def main() -> None:
    from ah import ensure_utf8

    ensure_utf8("ah.bench")
    p = argparse.ArgumentParser(prog="ah-bench")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tts")
    t.add_argument("--engines", default="kokoro,pocket,cosyvoice")
    t.add_argument("--persona", default="", help="persona id (default: the active one)")
    t.add_argument("--lines", default="", help="TSV file: <lang>\\t<text> per line")
    sub.add_parser("loop")
    args = p.parse_args()
    if args.cmd == "tts":
        asyncio.run(tts(args))
    elif args.cmd == "loop":
        asyncio.run(loop(args))


if __name__ == "__main__":
    main()
