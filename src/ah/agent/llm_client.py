"""Streaming client for llama-server's OpenAI-compatible API (LLM-01), router mode (6.14).

STR-06: raw chunks parsed per SSE event, no compression, Nagle off. Cancelling the consumer closes
the HTTP stream, which stops generation server-side (AG-03).
"""
from __future__ import annotations

import json
import socket
from collections.abc import AsyncIterator

import aiohttp


class LlamaClient:
    def __init__(self, url: str, api_key: str = ""):
        self.url = url.rstrip("/")
        self.headers = {"Accept-Encoding": "identity"}
        if api_key:
            self.headers["Authorization"] = f"Bearer {api_key}"
        self._session: aiohttp.ClientSession | None = None

    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            conn = aiohttp.TCPConnector(limit=8, socket_factory=_nodelay_socket)
            self._session = aiohttp.ClientSession(connector=conn, headers=self.headers,
                                                  auto_decompress=False, trust_env=False)
        return self._session

    async def stream_chat(self, body: dict, read_timeout: float = 30) -> AsyncIterator[dict]:
        """Yields each SSE `data:` JSON object of a streaming chat completion. A server that sends nothing for
        `read_timeout` seconds (a stalled or overloaded LM Studio) raises instead of holding the caller (a voice
        reply LiveKit can't interrupt) for aiohttp's 5-minute default."""
        body = {**body, "stream": True}
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=read_timeout)
        async with self.session().post(self.url + "/v1/chat/completions", json=body, timeout=timeout) as resp:
            if resp.status != 200:
                raise RuntimeError(f"llama-server {resp.status}: {(await resp.text())[:300]}")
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
                        yield json.loads(payload)

    async def prefill(self, body: dict, max_tokens: int = 0) -> None:
        """Prompt-only request (SPEC-01): warms the KV cache, generates nothing (or one discarded token)."""
        body = {**body, "stream": False, "max_tokens": max_tokens}
        if max_tokens == 0:
            body["n_predict"] = 0
        async with self.session().post(self.url + "/v1/chat/completions", json=body) as resp:
            await resp.read()

    async def get(self, path: str) -> dict:
        async with self.session().get(self.url + path) as resp:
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
