"""AniList sign-in end to end, offline: the browser's redirect to the loopback (state checked), the code exchanged at
a stand-in token endpoint, the token saved to .env (stubbed) and the MCP hub reloaded."""
import asyncio
import types
from urllib.parse import parse_qs, urlparse

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ah.agent import anilist_auth
from ah.config import Config


def test_sign_in_flow(monkeypatch):
    saved, reloaded = {}, []
    secrets_ = {"ANILIST_CLIENT_SECRET": "s3cret"}
    monkeypatch.setattr(anilist_auth.config, "secret", lambda k: secrets_.get(k, ""))
    monkeypatch.setattr(anilist_auth.config, "set_secret", lambda k, v: saved.update({k: v}))

    async def token(request):
        body = await request.json()
        ok = body["code"] == "the-code" and body["client_secret"] == "s3cret" and body["redirect_uri"] == anilist_auth.REDIRECT
        return web.json_response({"access_token": "tok-123"} if ok else {"message": "bad"}, status=200 if ok else 400)

    async def go():
        app = web.Application()
        app.router.add_post("/oauth/token", token)
        async with TestServer(app) as srv:
            monkeypatch.setattr(anilist_auth, "TOKEN", str(srv.make_url("/oauth/token")))
            opened = []
            monkeypatch.setattr(anilist_auth.webbrowser, "open", opened.append)

            async def reload_mcp():
                reloaded.append(1)
            core = types.SimpleNamespace(cfg=Config(), reload_mcp=reload_mcp,
                                         events=types.SimpleNamespace(publish=lambda *a, **k: None))
            core.cfg.anilist.client_id = "4242"
            url = await anilist_auth.connect(core)
            q = parse_qs(urlparse(url).query)
            assert opened == [url] and q["client_id"] == ["4242"] and q["response_type"] == ["code"]
            async with aiohttp.ClientSession() as s:
                async with s.get(anilist_auth.REDIRECT, params={"code": "the-code", "state": "forged"}) as r:
                    assert r.status == 400  # a request without our state is refused
                async with s.get(anilist_auth.REDIRECT, params={"code": "the-code", "state": q["state"][0]}) as r:
                    assert r.status == 200
            for _ in range(50):
                if reloaded:
                    break
                await asyncio.sleep(0.05)

    asyncio.run(go())
    assert saved == {"ANILIST_TOKEN": "tok-123"} and reloaded == [1]


def test_connect_needs_client(monkeypatch):
    monkeypatch.setattr(anilist_auth.config, "secret", lambda k: "")
    core = types.SimpleNamespace(cfg=Config())
    with pytest.raises(ValueError, match="anilist.co/settings/developer"):
        asyncio.run(anilist_auth.connect(core))
    assert anilist_auth.status(core.cfg) == {"client_set": False, "connected": False, "redirect": anilist_auth.REDIRECT}
