"""Streaming client for llama-server's OpenAI-compatible API (LLM-01), router mode (6.14).

STR-06: raw chunks parsed per SSE event, no compression, Nagle off. Cancelling the consumer closes
the HTTP stream, which stops generation server-side (AG-03).
"""
from __future__ import annotations

import asyncio
import json
import socket
import time
from collections.abc import AsyncIterator

import aiohttp

speaking = 0  # spoken turns in progress, counted by the Agent: background requests wait for them
FALLBACK_STATUS = {401, 402, 403, 429, 500, 502, 503, 504}  # a hosted API that can't answer now: the local default


class LlamaClient:
    name = "llama-server"
    on_fail = None  # (why) -> None: a hosted API that failed (OpenRouterRuntime: the core falls back to local)

    def __init__(self, url: str, api_key: str = "", name: str = "", headers: dict | None = None):
        self.url = url.rstrip("/")
        self.headers = {"Accept-Encoding": "identity", **(headers or {})}
        if api_key:
            self.headers["Authorization"] = f"Bearer {api_key}"
        if name:
            self.name = name
        self._session: aiohttp.ClientSession | None = None

    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            conn = aiohttp.TCPConnector(limit=8, socket_factory=_nodelay_socket)
            self._session = aiohttp.ClientSession(connector=conn, headers=self.headers,
                                                  auto_decompress=False, trust_env=False)
        return self._session

    meter = None  # (record) -> None: every request's tokens, for the budget (set by the Agent)

    async def _yield_to_voice(self, source: str) -> None:
        """Background work waits while someone is being answered out loud: the server batches every slot together,
        and a 3k-token background prompt alongside a voice reply pushed its first word from 0.2 s to 6 s.
        ponytail: polls, and gives up after 20 s so a stuck voice turn never starves the rest."""
        if source in ("voice", "discord_voice", "prefill"):
            return
        for _ in range(200):
            if not speaking:
                return
            await asyncio.sleep(0.1)

    def _meter(self, source: str, model: str, u: dict, pieces: int, t0: float) -> None:
        """One record per request, whoever made it: chat runs, one-line calls, summaries, tuning, prefill."""
        if not self.meter:
            return
        rec = {"kind": "call", "source": source, "model": model, "ms": round((time.perf_counter() - t0) * 1000)}
        rec.update({k: v for k, v in u.items() if isinstance(v, (int, float)) and not isinstance(v, bool)})
        if "output_tokens" not in rec:  # the server didn't count: about a token per streamed piece
            rec.update(output_tokens=pieces, estimated=True)
        self.meter(rec)

    @staticmethod
    def _usage(ev: dict) -> dict:
        """llama-server's timings (with its KV-cache hits) or OpenAI-style usage (LM Studio, hosted APIs)."""
        if t := ev.get("timings"):
            return {"prompt_tokens": t.get("prompt_n"), "cached_tokens": t.get("cache_n"), "output_tokens": t.get("predicted_n")}
        if u := ev.get("usage"):
            return {"prompt_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens"),
                    "cached_tokens": (u.get("prompt_tokens_details") or {}).get("cached_tokens"),
                    "cost_usd": u.get("cost")}  # OpenRouter (usage.include): what the request cost, in dollars
        return {}

    async def stream_chat(self, body: dict, read_timeout: float = 30, source: str = "other") -> AsyncIterator[dict]:
        """Yields each SSE `data:` JSON object of a streaming chat completion. A server that sends nothing for
        `read_timeout` seconds (a stalled or overloaded LM Studio) raises instead of holding the caller (a voice
        reply LiveKit can't interrupt) for aiohttp's 5-minute default."""
        await self._yield_to_voice(source)
        body = {"stream_options": {"include_usage": True}, **body, "stream": True}
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=read_timeout)
        u, pieces, t0 = {}, 0, time.perf_counter()
        try:
            async with self.session().post(self.url + "/v1/chat/completions", json=body, timeout=timeout) as resp:
                if resp.status != 200:
                    text = (await resp.text())[:300]
                    if self.on_fail and resp.status in FALLBACK_STATUS:  # out of credit, rate limited, provider down
                        self.on_fail(f"{resp.status}: {text[:160]}")
                    raise RuntimeError(f"{self.name} {resp.status}: {text}")
                buf = b""
                async for data in resp.content.iter_any():
                    buf += data
                    while b"\n\n" in buf:
                        event, buf = buf.split(b"\n\n", 1)
                        for line in event.split(b"\n"):
                            if not line.startswith(b"data:"):
                                continue
                            payload = line[5:].strip()
                            if payload == b"[DONE]":
                                return
                            ev = json.loads(payload)
                            u = self._usage(ev) or u
                            pieces += sum(1 for c in ev.get("choices", []) if (c.get("delta") or {}).get("content"))
                            yield ev
        except (aiohttp.ClientConnectionError, TimeoutError) as e:
            if self.on_fail:
                self.on_fail(f"unreachable ({type(e).__name__})")
            raise
        finally:  # cancelled mid-reply (barge-in) still used the prompt
            self._meter(source, body.get("model", ""), u, pieces, t0)

    async def prefill(self, body: dict, max_tokens: int = 0) -> None:
        """Prompt-only request (SPEC-01): warms the KV cache, generates nothing (or one discarded token)."""
        body = {**body, "stream": False, "max_tokens": max_tokens}
        if max_tokens == 0:
            body["n_predict"] = 0
        t0 = time.perf_counter()
        async with self.session().post(self.url + "/v1/chat/completions", json=body) as resp:
            raw = await resp.read()
        try:
            u = self._usage(json.loads(raw))
        except ValueError:
            u = {}
        self._meter("prefill", body.get("model", ""), {"output_tokens": 0, **u}, 0, t0)

    async def get(self, path: str, timeout: float = 10) -> dict:
        # A router stuck loading a model (its file deleted mid-load) left the Models tab waiting forever.
        async with self.session().get(self.url + path, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            resp.raise_for_status()
            return await resp.json(content_type=None)

    async def post(self, path: str, body: dict) -> dict:
        async with self.session().post(self.url + path, json=body) as resp:
            text = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"llama-server {path} {resp.status}: {text[:300]}")
            return json.loads(text) if text else {}

    async def close(self) -> None:
        if self._session:
            await self._session.close()


def _nodelay_socket(addr_info) -> socket.socket:
    family, type_, proto, _, _ = addr_info
    s = socket.socket(family=family, type=type_, proto=proto)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return s
