"""GPU TTS sidecar for Chatterbox Turbo, IndexTTS-2, Qwen3-TTS (1.7B Base) and Ming-3.0-tts (0.5B, streamed as it's
made; the others render each sentence whole). Runs in runtime\\<engine>\\.venv
(deploy\\setup-tts.ps1), never inside ah-core (TTS-01); standalone: no `ah` imports.

Same protocol as cosyvoice_server.py, stdlib HTTP on 127.0.0.1 only (SEC-01):
  GET  /health -> {"sample_rate", "languages", "model", "emotion"}
  POST /tts {"text", "lang", "emotion"?} -> chunked audio/L16 (int16 LE mono)
"emotion" (IndexTTS-2 only): {"vector": [happy, angry, sad, afraid, disgusted, melancholic, surprised, calm],
"alpha": 0..1}. The voice is cloned once at start from --prompt-wav (and --prompt-text, which Qwen3 needs).
One synthesis at a time; each request is one sentence, rendered whole.

  python tts_sidecar.py --backend indextts2 --model-dir <dir> --prompt-wav voice.wav [--prompt-text voice.txt] --port 8770
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

args = None
backend = None
lock = threading.Lock()


class Chatterbox:
    """Chatterbox Turbo: English, cloned from the clip; no emotion knob (paralinguistic tags only)."""
    languages, emotion = ["en"], False

    def __init__(self, a):
        from chatterbox.tts_turbo import ChatterboxTurboTTS

        self.m = ChatterboxTurboTTS.from_pretrained(device="cuda")
        self.sample_rate = self.m.sr
        self.m.prepare_conditionals(a.prompt_wav)  # the voice is computed once, reused by every request

    def synth(self, text, lang, emotion):
        return self.m.generate(text).squeeze(0).float().cpu().numpy()


class IndexTTS2:
    """IndexTTS-2: clone + per-sentence emotion vector (8 dims) and its strength (alpha)."""
    languages, emotion = ["en", "zh"], True

    # Speed: its defaults run 3 beams in the GPT and 25 diffusion steps per sentence (RTF 1.8-2.5 on the 4090,
    # 2026-10-22). Fewer steps trade a little clarity for latency; raise them here if it sounds grainy.
    BEAMS, DIFFUSION_STEPS = 1, 10

    def __init__(self, a):
        sys.path.insert(0, a.repo)
        from indextts.infer_v2 import IndexTTS2 as Model

        d = Path(a.model_dir)
        # use_qwen_emo=False: we pass emotion vectors, never emotion text, so its Qwen model is VRAM for nothing.
        self.m = Model(cfg_path=str(d / "config.yaml"), model_dir=str(d), use_fp16=True, use_cuda_kernel=False,
                       use_deepspeed=False, use_qwen_emo=False)
        cfm = self.m.s2mel.models["cfm"]
        full = cfm.inference  # 25 steps is hard-coded in infer_v2; set it here instead of patching the repo
        cfm.inference = lambda mu, x_lens, prompt, style, f0, _steps, *a, **k: full(
            mu, x_lens, prompt, style, f0, self.DIFFUSION_STEPS, *a, **k)
        self.prompt, self.sample_rate = a.prompt_wav, 22050

    def synth(self, text, lang, emotion):
        kw = {"num_beams": self.BEAMS}
        if emotion and any(emotion.get("vector") or []):
            kw |= {"emo_vector": [float(x) for x in emotion["vector"]], "emo_alpha": float(emotion.get("alpha", 1.0)),
                   "use_random": False}
        out = self.m.infer(spk_audio_prompt=self.prompt, text=text, output_path=None, verbose=False, **kw)
        sr, wav = out if isinstance(out, tuple) else (self.sample_rate, out)
        self.sample_rate = sr
        wav = np.asarray(wav).reshape(-1)
        return wav.astype(np.float32) / (32768.0 if wav.dtype == np.int16 else 1.0)


class Qwen3:
    """Qwen3-TTS 12Hz 1.7B Base: 3 s clone with the clip's transcript, 10 languages. The Base model takes no
    instructions (those are CustomVoice/VoiceDesign, which don't clone): tone follows the text itself."""
    languages, emotion = ["en", "pt", "zh", "ja", "ko", "de", "fr", "ru", "es", "it"], False
    NAMES = {"en": "English", "pt": "Portuguese", "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "de": "German",
             "fr": "French", "ru": "Russian", "es": "Spanish", "it": "Italian"}

    def __init__(self, a):
        import torch
        from qwen_tts import Qwen3TTSModel

        self.m = Qwen3TTSModel.from_pretrained(a.model_dir, device_map="cuda:0", dtype=torch.bfloat16,
                                               attn_implementation="sdpa")  # FlashAttention 2 doesn't build on Windows
        text = Path(a.prompt_text).read_text("utf-8").strip() if a.prompt_text else ""
        self.prompt = self.m.create_voice_clone_prompt(ref_audio=a.prompt_wav, ref_text=text,
                                                       x_vector_only_mode=not text)
        self.sample_rate = 24000

    def synth(self, text, lang, emotion):
        wavs, sr = self.m.generate_voice_clone(text=text, language=self.NAMES.get(lang[:2], "Auto"),
                                               voice_clone_prompt=self.prompt)
        self.sample_rate = sr
        return np.asarray(wavs[0], dtype=np.float32).reshape(-1)


class GraphedFlow:
    """Ming's flow-matching head (fm/CFM.py sample, temperature 0) recorded as a CUDA graph per input shape and
    replayed. At batch 1 it's hundreds of tiny kernel launches: 137 -> 11 ms per 80 ms patch on the 4090
    (2026-10-25), RTF 2.3 -> 0.7. Timesteps are computed once: upstream builds them from a Python list per call,
    a host-to-device copy a graph can't hold."""

    def __init__(self, fl, steps):
        import torch
        from fm.CFM import get_epss_timesteps

        self.torch, self.dit, self.steps, self.graphs = torch, fl.cfm.model, steps, {}
        self.z_channels = fl.z_channels
        t = get_epss_timesteps(steps, device="cuda", dtype=torch.float32)
        self.t = t - (torch.cos(torch.pi / 2 * t) - 1 + t)  # sway sampling, coefficient -1 (upstream's default)

    def _ode(self, z, hist, cfg, patch_size):
        torch, t = self.torch, self.t.to(z.dtype)
        y = torch.randn((z.shape[0], patch_size, self.z_channels), device=z.device, dtype=z.dtype)
        for i in range(self.steps):
            pred, null = torch.chunk(self.dit.forward_with_cfg(x=y, t=t[i], c=z, latent_history=hist,
                                                               patch_size=patch_size), 2, dim=0)
            y = y + (pred + (pred - null) * cfg) * (t[i + 1] - t[i])
        return y

    def __call__(self, z, hist, cfg=1.0, patch_size=1, sigma=0.25, temperature=0, steps=None):
        torch = self.torch
        key = (tuple(z.shape), tuple(hist.shape), z.dtype, cfg, patch_size)
        if key not in self.graphs:
            zin, hin = z.clone(), hist.clone()
            s = torch.cuda.Stream()
            s.wait_stream(torch.cuda.current_stream())
            with torch.cuda.stream(s):
                for _ in range(3):  # warm-up outside the graph, as capture requires
                    self._ode(zin, hin, cfg, patch_size)
            torch.cuda.current_stream().wait_stream(s)
            g = torch.cuda.CUDAGraph()
            with torch.cuda.graph(g):
                out = self._ode(zin, hin, cfg, patch_size)
            self.graphs[key] = (g, zin, hin, out)
        g, zin, hin, out = self.graphs[key]
        zin.copy_(z)
        hin.copy_(hist)
        g.replay()
        return out.clone()


class Ming:
    """Ming-3.0-tts 0.5B (inclusionAI, MIT): clones from the clip and its transcript; 7 languages, no Portuguese.
    Streams: upstream samples one latent patch (80 ms) at a time but decodes the sentence in one pass at the end.
    Here the audio VAE decodes every few patches as they come, carrying its own streaming state (decode's
    stream_state / past_key_values / last_chunk). Upstream notes chunk boundaries sound slightly different from one
    pass: if that's audible, raise CHUNK (fewer seams, later first audio)."""
    languages, emotion = ["en", "zh", "ja", "ko", "de", "fr", "es"], False
    # Patches per decode. Each decode costs ~35 ms whatever its size, so decoding often falls behind and playback
    # stalls; the first audio and the stalls trade off (4090, 2026-10-25, playback from the first audio):
    # 1/3: 143 ms first, 300 ms stall; 2/3: 264 ms, 134 ms; 3/3: 382 ms, under 15 ms; 4/4: 497 ms, none.
    FIRST, CHUNK = 3, 3
    FLOW_STEPS = 10  # upstream's; 5 sounded the same in one test and saves ~3 ms per patch
    # The model goes on emitting near-silence after the sentence (upstream trims it afterwards): once the speech is
    # followed by this much quiet, stop. Saves the wasted patches too.
    SILENCE, TAIL_S = 0.01, 0.3  # sample level counted as sound; quiet that ends the sentence

    def __init__(self, a):
        import torch

        sys.path.insert(0, a.repo)
        import tts_tasks
        from ming_tts import MingTTS

        self.torch, self.tasks = torch, tts_tasks
        self.m = MingTTS(a.model_dir, text_normalization=False)  # pynini has no Windows wheel
        self.m.model.flowloss.sample = GraphedFlow(self.m.model.flowloss, self.FLOW_STEPS)
        self.sample_rate = self.m.sample_rate
        self.prompt_wav = a.prompt_wav
        text = Path(a.prompt_text).read_text("utf-8").strip() if a.prompt_text else ""
        # The transcript runs straight into the sentence ("...cyberspaceHello."): without an ending it isn't a
        # sentence of its own, and the model babbled for 10 s or said nothing intelligible (2026-10-25).
        self.prompt_text = (text if text[-1:] in ".!?。！？" else text + ".") if text else None

    def stream(self, text, lang, emotion):
        torch, model = self.torch, self.m.model
        req = self.tasks.build_task_generation_kwargs(
            "TTS", text=text, language_id=lang[:2].lower(), prompt_wav_path=self.prompt_wav,
            prompt_text=self.prompt_text, use_spk_emb=True)
        latent, spk = self.m.prepare_prompt(req["prompt_wav_path"], req["use_spk_emb"])
        if not req["prompt_text"]:  # the acoustic prompt only works with its transcript
            latent = None
        buf, state, past, first, done = [], (None, None, None), None, True, False  # first: no audio out yet
        spoke, quiet = False, 0  # quiet: samples of near-silence since the speech
        # A take that never stops (it happens, mostly on short lines) is cut at a length the text can't exceed:
        # 1.5 s plus ~8 characters a second, in 80 ms patches.
        cap = int((1.5 + len(text) / 8) / 0.08)
        with torch.inference_mode(), torch.autocast(device_type="cuda", dtype=torch.bfloat16):
            for patch, done in model.sample(
                    max_decode_steps=cap,
                    prompt=req["prompt"], text=req["text"], spk_emb=[e.clone() for e in spk] if spk else None,
                    instruction=req["instruction"], prompt_latent=latent, prompt_text=req["prompt_text"],
                    cfg=req["cfg"], sigma=req["sigma"], temperature=0,  # the graphed flow covers temperature 0
                    use_zero_spk_emb=req["use_zero_spk_emb"]):
                buf.append(patch)
                if done or len(buf) >= (self.FIRST if first else self.CHUNK):
                    wav, state, past = model.audio.decode(torch.cat(buf, dim=1), past_key_values=past, use_cache=True,
                                                          stream_state=state, last_chunk=done)
                    audio = wav.float().cpu().numpy().reshape(-1)
                    buf, first = [], first and not audio.size  # the decoder holds back its first patch
                    loud = np.abs(audio) > self.SILENCE
                    if loud.any():
                        spoke, quiet = True, audio.size - 1 - int(np.flatnonzero(loud)[-1])
                    elif spoke:
                        quiet += audio.size
                    yield audio
                    if spoke and quiet >= self.TAIL_S * self.sample_rate:
                        return  # the sentence is over; the rest would be near-silence
            if buf:  # ponytail: ran out of decode budget mid-chunk; an empty buffer there leaves the VAE's tail unflushed
                wav, _, _ = model.audio.decode(torch.cat(buf, dim=1), past_key_values=past, use_cache=True,
                                               stream_state=state, last_chunk=True)
                yield wav.float().cpu().numpy().reshape(-1)

    def synth(self, text, lang, emotion):
        return np.concatenate(list(self.stream(text, lang, emotion)))


BACKENDS = {"chatterbox": Chatterbox, "indextts2": IndexTTS2, "qwen3": Qwen3, "ming": Ming}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        logging.debug(fmt, *a)

    def _json(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/health":
            return self._json(404, {"error": "not found"})
        self._json(200, {"sample_rate": backend.sample_rate, "languages": backend.languages,
                         "model": args.backend, "emotion": backend.emotion})

    def do_POST(self):
        if self.path != "/tts":
            return self._json(404, {"error": "not found"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            text, lang, emotion = str(req["text"]).strip(), str(req.get("lang", "en-US")), req.get("emotion")
        except (ValueError, KeyError):
            return self._json(400, {"error": "expected JSON {text, lang, emotion?}"})
        if not text:
            return self._json(400, {"error": "empty text"})
        with lock:
            if hasattr(backend, "stream"):
                return self._stream(text, lang, emotion)
            try:
                audio = backend.synth(text, lang, emotion)
            except Exception as e:  # a bad sentence must not take the sidecar down
                logging.exception("synthesis failed")
                return self._json(500, {"error": str(e)})
            pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()
            try:
                self.send_response(200)
                self.send_header("Content-Type", f"audio/L16; rate={backend.sample_rate}; channels=1")
                self.send_header("Content-Length", str(len(pcm)))
                self.end_headers()
                self.wfile.write(pcm)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

    def _stream(self, text, lang, emotion):
        """Chunked audio as it's made. A closed connection (the user cut in) stops synthesis at the next chunk."""
        self.send_response(200)
        self.send_header("Content-Type", f"audio/L16; rate={backend.sample_rate}; channels=1")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        pieces = backend.stream(text, lang, emotion)
        try:
            for audio in pieces:
                pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()
                if pcm:
                    self.wfile.write(b"%X\r\n%s\r\n" % (len(pcm), pcm))
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception:  # headers are out: all that's left is to end the response early
            logging.exception("synthesis failed mid-stream")
            self.close_connection = True
        finally:
            pieces.close()


def main() -> None:
    global args, backend
    p = argparse.ArgumentParser()
    p.add_argument("--backend", choices=list(BACKENDS), required=True)
    p.add_argument("--repo", default="")
    p.add_argument("--model-dir", default="")
    p.add_argument("--prompt-wav", required=True)
    p.add_argument("--prompt-text", default="")
    p.add_argument("--port", type=int, required=True)
    args = p.parse_args()
    logging.basicConfig(level=logging.WARNING)
    if args.repo:
        os.chdir(args.repo)  # upstream code resolves some assets relative to its repo
    backend = BACKENDS[args.backend](args)
    backend.synth("Hello.", "en-US", None)  # warm-up: the first real request doesn't pay CUDA init
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"{args.backend} ready on 127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
