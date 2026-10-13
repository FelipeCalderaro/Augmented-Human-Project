"""CosyVoice TTS sidecar. Runs in runtime\\cosyvoice\\.venv (CUDA torch), never inside ah-core (TTS-01).

Stdlib HTTP on 127.0.0.1 only (SEC-01):
  GET  /health -> {"sample_rate", "languages", "model"}
  POST /tts {"text", "lang"} -> chunked audio/L16 (int16 LE mono), one HTTP chunk per generated audio chunk.
Closing the connection cancels synthesis (STR-04). One synthesis at a time: the GPU is the bottleneck anyway.

  python cosyvoice_server.py --model-dir <dir> --prompt-wav voice.wav [--prompt-text voice.txt] [--prompt-lang en-US]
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

SYSTEM = "You are a helpful assistant.<|endofprompt|>"
SPK_ID = "voice"
# Fun-CosyVoice3 languages. Portuguese is not among them: ah-core falls back to another engine for pt-BR.
LANGUAGES = ["en", "zh", "ja", "ko", "de", "es", "fr", "it", "ru"]

args = None
model = None
lock = threading.Lock()


def load(a) -> None:
    global model
    repo = Path(a.repo)
    sys.path[:0] = [str(repo), str(repo / "third_party" / "Matcha-TTS")]
    import torch
    from cosyvoice.cli.cosyvoice import AutoModel

    torch.set_num_threads(a.threads)
    model = AutoModel(model_dir=a.model_dir, fp16=a.fp16)
    prompt_text = Path(a.prompt_text).read_text("utf-8").strip() if a.prompt_text else ""
    # Prompt features are computed once and reused by every request (TTS-02: runtime fully offline).
    model.add_zero_shot_spk(SYSTEM + prompt_text, a.prompt_wav, SPK_ID)
    a.has_transcript = bool(prompt_text)
    # Warm-up so the first real request doesn't pay CUDA init and kernel selection.
    for _ in synth("Hello.", a.prompt_lang):
        pass


def synth(text: str, lang: str):
    """Yields float32 numpy chunks. Same-language with a transcript: zero-shot (best likeness);
    otherwise cross-lingual, which clones timbre without carrying the prompt's language over."""
    m = model.model
    if hasattr(m, "token_hop_len"):
        m.token_hop_len = 25  # upstream grows this on the instance and never resets it, slowing later first chunks
    if args.has_transcript and lang.split("-")[0] == args.prompt_lang.split("-")[0]:
        gen = model.inference_zero_shot(text, "", "", zero_shot_spk_id=SPK_ID, stream=True)
    else:
        gen = model.inference_cross_lingual(SYSTEM + text, "", zero_shot_spk_id=SPK_ID, stream=True)
    for out in gen:
        yield out["tts_speech"].squeeze(0).float().cpu().numpy()


def abandon_running_jobs() -> None:
    # ponytail: upstream has no cancel; dropping the token list makes the orphaned LLM thread die on its
    # next token (KeyError). Replace if upstream adds a stop flag.
    m = model.model
    for uid in list(m.llm_end_dict):
        for d in ("tts_speech_token_dict", "llm_end_dict", "hift_cache_dict", "mel_overlap_dict", "flow_cache_dict"):
            getattr(m, d, {}).pop(uid, None)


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
        self._json(200, {"sample_rate": model.sample_rate, "languages": LANGUAGES, "model": args.model_dir})

    def do_POST(self):
        if self.path != "/tts":
            return self._json(404, {"error": "not found"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            text, lang = str(req["text"]).strip(), str(req.get("lang", "en-US"))
        except (ValueError, KeyError):
            return self._json(400, {"error": "expected JSON {text, lang}"})
        if not text:
            return self._json(400, {"error": "empty text"})
        import numpy as np

        with lock:
            self.send_response(200)
            self.send_header("Content-Type", f"audio/L16; rate={model.sample_rate}; channels=1")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            gen = synth(text, lang)
            try:
                for chunk in gen:
                    pcm = (np.clip(chunk, -1.0, 1.0) * 32767).astype("<i2").tobytes()
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(pcm), pcm))
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                gen.close()
                abandon_running_jobs()
                self.close_connection = True


def main() -> None:
    global args
    p = argparse.ArgumentParser()
    p.add_argument("--repo", default=str(Path(__file__).resolve().parents[3] / "runtime" / "cosyvoice"))
    p.add_argument("--model-dir", required=True)
    p.add_argument("--prompt-wav", required=True)
    p.add_argument("--prompt-text", default="")
    p.add_argument("--prompt-lang", default="en-US")
    p.add_argument("--port", type=int, default=8767)
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--fp16", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.WARNING)
    os.chdir(args.repo)  # upstream resolves some assets relative to the repo
    load(args)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"cosyvoice ready on 127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
