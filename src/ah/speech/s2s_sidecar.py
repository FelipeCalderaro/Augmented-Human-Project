"""Speech-to-speech testbed sidecar: MiniCPM-o 4.5 (OpenBMB, Apache-2.0) half-duplex speech conversation. Runs in
runtime\\minicpmo\\.venv (deploy\\setup-s2s.ps1), never in ah-core's env.

  GET  /health -> {"model", "sample_rate"}
  POST /turn {"system", "ref_wav", "reset", "context", "audio"} -> NDJSON lines {"text", "audio"}, then {"done"}
       system: the persona's text profile, used when the conversation (re)starts; ref_wav: the clip whose voice
       it speaks in; reset: start over (new persona); context: [{"role", "text"}] said elsewhere since its last
       turn (the agent's handoff turns), fed in as text before the audio; audio: base64 int16 PCM, 16 kHz mono.
       Each line's audio is base64 int16 PCM at 24 kHz. Closing the connection stops the reply.

One conversation at a time; the model keeps it between turns (its KV cache) until a reset.
"""
from __future__ import annotations

import argparse
import base64
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

IN_RATE, OUT_RATE = 16000, 24000
SESSION = "ah"
# The LLM is the only part worth quantizing: the speech encoder, vision tower and speech decoder are small and
# lose quality in 4 bits. ponytail: names from MiniCPM-o's modeling code; check them if a release renames modules.
KEEP_FULL = ["apm", "audio_projection_layer", "tts", "vpm", "resampler", "lm_head"]


class MiniCPMo:
    def __init__(self, a):
        import torch
        from transformers import AutoModel, BitsAndBytesConfig

        kw = {}
        if a.quant == "nf4":  # ~19 GB in bf16 doesn't fit next to the LLM on a 24 GB card
            kw["quantization_config"] = BitsAndBytesConfig(
                load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16,
                llm_int8_skip_modules=KEEP_FULL)
        self.m = AutoModel.from_pretrained(a.model_dir, trust_remote_code=True, attn_implementation="sdpa",
                                           torch_dtype=torch.bfloat16, init_vision=False, init_audio=True,
                                           init_tts=True, device_map={"": 0}, **kw).eval()
        self.m.init_tts()  # enable_float16=True fails with 4-bit loading (mat1 Float, mat2 Half), tried 2026-10-24
        self.key = None  # the voice clip the conversation was started with
        self.dirty = True

    def _start(self, system: str, ref_wav: str) -> None:
        import librosa

        ref, _ = librosa.load(ref_wav, sr=IN_RATE, mono=True)
        self.m.reset_session(reset_token2wav_cache=True)
        self.m.init_token2wav_cache(prompt_speech_16k=ref)
        sys_msg = {"role": "system", "content": [
            "Clone the voice in the provided audio prompt.", ref,
            "Please chat with the user in a highly human-like and oral style. " + system]}
        self.m.streaming_prefill(session_id=SESSION, msgs=[sys_msg], omni_mode=False, is_last_chunk=True)
        self.key, self.dirty = ref_wav, False

    def turn(self, system: str, ref_wav: str, reset: bool, context: list[dict], pcm: np.ndarray):
        """(text, 24 kHz float32 audio) pieces of the reply, as the model makes them. Restarting costs ~4 s (the
        voice clip and profile are read again), so it happens only on a reset, a new clip, or a broken turn."""
        t0 = time.perf_counter()
        if reset or self.dirty or self.key != ref_wav:
            self._start(system, ref_wav)
        for c in context:
            self.m.streaming_prefill(session_id=SESSION, msgs=[{"role": c["role"], "content": [c["text"]]}],
                                     omni_mode=False, is_last_chunk=True)
        t_start = time.perf_counter()
        self.dirty = True  # until the reply finishes: an abandoned one leaves the cache mid-turn
        n = max(1, -(-len(pcm) // IN_RATE))  # 1 s pieces, as the model card's realtime example feeds them
        for i in range(n):
            chunk = pcm[i * IN_RATE:(i + 1) * IN_RATE]
            if i == n - 1 and len(chunk) < IN_RATE:
                chunk = np.concatenate([chunk, np.zeros(IN_RATE - len(chunk), np.float32)])
            self.m.streaming_prefill(session_id=SESSION, msgs=[{"role": "user", "content": [chunk]}],
                                     omni_mode=False, is_last_chunk=i == n - 1)
        t_prefill, first = time.perf_counter(), None
        # The first piece is always ~1 s of speech: its token2wav buffers FIRST_CHUNK_MS (1035) before decoding,
        # whatever audio_token_chunk_size says (tried 10, 2026-10-24).
        for wav, text in self.m.streaming_generate(session_id=SESSION, generate_audio=True, use_tts_template=True,
                                                    enable_thinking=False, do_sample=True, max_new_tokens=300,
                                                    length_penalty=1.1):
            audio = wav.reshape(-1).float().cpu().numpy() if wav is not None else np.zeros(0, np.float32)
            if first is None:
                first = time.perf_counter()
                logging.info("turn: restart %.2fs, audio in %.2fs, first piece %.2fs (%d samples, %r)",
                             t_start - t0, t_prefill - t_start, first - t_prefill, len(audio), text)
            yield text or "", audio
        logging.info("turn: done %.2fs after the first piece", time.perf_counter() - (first or t_prefill))
        self.dirty = False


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
        self._json(200, {"model": "minicpmo", "sample_rate": OUT_RATE})

    def do_POST(self):
        if self.path != "/turn":
            return self._json(404, {"error": "not found"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            pcm = np.frombuffer(base64.b64decode(req["audio"]), "<i2").astype(np.float32) / 32768.0
            system, ref_wav, reset = str(req["system"]), str(req["ref_wav"]), bool(req.get("reset"))
            context = [{"role": c["role"], "text": str(c["text"])} for c in req.get("context", [])
                       if c.get("role") in ("user", "assistant")]
        except (ValueError, KeyError, TypeError, AttributeError):
            return self._json(400, {"error": "expected JSON {system, ref_wav, reset, context, audio}"})
        with lock:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for text, audio in backend.turn(system, ref_wav, reset, context, pcm):
                    pcm16 = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
                    self._chunk({"text": text, "audio": base64.b64encode(pcm16).decode()})
                self._chunk({"done": True})
                self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True  # ah-core stopped listening: handed off or barged in
            except Exception as e:  # a bad turn must not take the sidecar down
                logging.exception("turn failed")
                backend.dirty = True
                try:
                    self._chunk({"error": str(e)})
                    self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    self.close_connection = True

    def _chunk(self, obj: dict) -> None:
        line = json.dumps(obj).encode() + b"\n"
        self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
        self.wfile.flush()


def main() -> None:
    global backend, lock
    p = argparse.ArgumentParser()
    p.add_argument("--model-dir", required=True)
    p.add_argument("--port", type=int, default=8775)
    p.add_argument("--quant", choices=["nf4", "bf16"], default="nf4")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO)  # per-turn timings (logs\s2s.log)
    for noisy in ("transformers", "urllib3", "numba", "matplotlib", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    backend, lock = MiniCPMo(a), threading.Lock()
    server = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"minicpmo ready on 127.0.0.1:{a.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
