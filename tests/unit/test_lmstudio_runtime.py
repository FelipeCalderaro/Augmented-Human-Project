import asyncio

import pytest
from aiohttp import web

from ah import config
from ah.models_manager.runtime import LMStudioRuntime

MODELS = {"models": [
    {"type": "llm", "key": "google/gemma-4-12b", "display_name": "Gemma 4 12B", "architecture": "gemma4",
     "quantization": {"name": "Q4_0"}, "size_bytes": 7_560_000_000, "max_context_length": 262144, "loaded_instances": []},
    {"type": "llm", "key": "qwen3.5-9b", "architecture": "qwen35", "quantization": {"name": "Q4_K_M"},
     "size_bytes": 6_550_000_000, "loaded_instances": [{"id": "qwen3.5-9b", "config": {}}]},
    {"type": "embedding", "key": "nomic-embed", "size_bytes": 84_000_000, "loaded_instances": []},
]}


async def fake_lmstudio(token: str | None):
    loads = []

    async def guard(request, handler):
        if token and request.headers.get("Authorization") != f"Bearer {token}":
            return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(request)

    async def list_models(request):
        return web.json_response(MODELS)

    async def load(request):
        body = await request.json()
        loads.append(body)
        return web.json_response({"type": "llm", "instance_id": body["model"], "status": "loaded"})

    app = web.Application(middlewares=[web.middleware(guard)])
    app.add_routes([web.get("/api/v1/models", list_models), web.post("/api/v1/models/load", load)])
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}", loads


def _cfg(url):
    cfg = config.Config()
    cfg.llm.backend, cfg.llm.lmstudio_url = "lmstudio", url
    return cfg


def test_lists_and_loads(monkeypatch):
    monkeypatch.setenv("LMSTUDIO_API_KEY", "tok")

    async def main():
        runner, url, loads = await fake_lmstudio("tok")
        rt = LMStudioRuntime(_cfg(url))
        try:
            await rt.start()
            assert await rt.status() == {"google/gemma-4-12b": "unloaded", "qwen3.5-9b": "loaded"}  # no embeddings
            models = {m["id"]: m for m in await rt.models()}
            assert models["google/gemma-4-12b"]["fit"] == "Fits Game" and models["qwen3.5-9b"]["resident"]
            await rt.ensure_loaded("google/gemma-4-12b")
            await rt.ensure_loaded("qwen3.5-9b")  # already loaded: no second load request
            assert [l["model"] for l in loads] == ["google/gemma-4-12b"]
            with pytest.raises(RuntimeError, match="no model"):
                await rt.ensure_loaded("missing/model")
        finally:
            await rt.client.close()
            await runner.cleanup()

    asyncio.run(main())


def test_missing_token_is_explained(monkeypatch):
    monkeypatch.setenv("LMSTUDIO_API_KEY", "")
    monkeypatch.setattr("ah.models_manager.runtime.env_file", lambda: {})

    async def main():
        runner, url, _ = await fake_lmstudio("tok")
        rt = LMStudioRuntime(_cfg(url))
        try:
            with pytest.raises(RuntimeError, match="LMSTUDIO_API_KEY"):
                await rt.start()
        finally:
            await rt.client.close()
            await runner.cleanup()

    asyncio.run(main())
