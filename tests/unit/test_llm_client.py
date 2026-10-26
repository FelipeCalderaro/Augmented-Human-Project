"""SSE parsing of streamed completions (STR-06): events split across TCP chunks, [DONE], errors."""
import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ah.agent.llm_client import LlamaClient


def serve(handler):
    async def go(test):
        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        async with TestServer(app) as s:
            client = LlamaClient(str(s.make_url("/")), api_key="k")
            try:
                return await test(client)
            finally:
                await client.close()
    return go


def test_events_split_across_chunks_and_done():
    seen = {}

    async def handler(request):
        seen["body"], seen["auth"] = await request.json(), request.headers.get("Authorization")
        resp = web.StreamResponse()
        await resp.prepare(request)
        raw = "".join(f"data: {json.dumps({'choices': [{'delta': {'content': w}}]})}\n\n" for w in ("Hel", "lo"))
        raw += ": keepalive\n\ndata: [DONE]\n\ndata: {\"never\": 1}\n\n"
        for i in range(0, len(raw), 7):  # cut mid-event, mid-JSON
            await resp.write(raw[i:i + 7].encode())
        return resp

    async def test(client):
        return [ev async for ev in client.stream_chat({"model": "m"})]

    events = asyncio.run(serve(handler)(test))
    assert "".join(e["choices"][0]["delta"]["content"] for e in events) == "Hello"
    assert seen["body"]["stream"] is True and seen["auth"] == "Bearer k"


def test_server_error_raises_with_the_message():
    async def handler(request):
        return web.Response(status=503, text="model loading")

    async def test(client):
        return [ev async for ev in client.stream_chat({"model": "m"})]

    with pytest.raises(RuntimeError, match="503: model loading"):
        asyncio.run(serve(handler)(test))


def test_prefill_asks_for_no_tokens():
    seen = {}

    async def handler(request):
        seen.update(await request.json())
        return web.json_response({})

    asyncio.run(serve(handler)(lambda c: c.prefill({"model": "m", "messages": []})))
    assert seen["stream"] is False and seen["max_tokens"] == 0 and seen["n_predict"] == 0
