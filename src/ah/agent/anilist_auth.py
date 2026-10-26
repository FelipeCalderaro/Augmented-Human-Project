"""AniList sign-in (Settings → Integrations → Connect AniList): OAuth code grant through the browser.

The user creates an API client once on anilist.co/settings/developer with the redirect URL below, puts its id in
Settings (anilist.client_id) and its secret in the secret field (.env ANILIST_CLIENT_SECRET). Connect opens AniList's
consent page; a one-shot loopback server on REDIRECT's port receives the code, which is exchanged for the access
token (a year), saved as ANILIST_TOKEN in .env. The AniList MCP server is then restarted so its account tools work.
"""
from __future__ import annotations

import asyncio
import secrets
import webbrowser
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
from loguru import logger

from ah import config

PORT = 8774
REDIRECT = f"http://127.0.0.1:{PORT}/anilist/callback"  # must match the client's redirect URL exactly
AUTHORIZE, TOKEN = "https://anilist.co/api/v2/oauth/authorize", "https://anilist.co/api/v2/oauth/token"


def status(cfg) -> dict:
    return {"client_set": bool(cfg.anilist.client_id and config.secret("ANILIST_CLIENT_SECRET")),
            "connected": bool(config.secret("ANILIST_TOKEN")), "redirect": REDIRECT}


async def connect(core) -> str:
    """Opens AniList's consent page; returns its URL. The token arrives on the loopback within 5 minutes."""
    cid, secret = core.cfg.anilist.client_id, config.secret("ANILIST_CLIENT_SECRET")
    if not (cid and secret):
        raise ValueError(f"Create a client on anilist.co/settings/developer (redirect URL {REDIRECT}), then set "
                         "its ID and secret in Settings → Integrations → AniList.")
    state = secrets.token_urlsafe(16)
    got: asyncio.Future = asyncio.get_running_loop().create_future()

    async def callback(request: web.Request):
        if request.query.get("state") != state or not request.query.get("code"):
            return web.Response(text="This sign-in link is stale or was refused; start again from Settings.", status=400)
        if not got.done():
            got.set_result(request.query["code"])
        return web.Response(text="AniList connected. You can close this tab.")

    app = web.Application()
    app.router.add_get("/anilist/callback", callback)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", PORT).start()
    except OSError:
        await runner.cleanup()
        raise ValueError(f"Port {PORT} is busy; a sign-in may already be waiting in your browser.")

    async def finish():
        try:
            code = await asyncio.wait_for(got, 300)
            async with aiohttp.ClientSession() as s, s.post(TOKEN, json={
                    "grant_type": "authorization_code", "client_id": cid, "client_secret": secret,
                    "redirect_uri": REDIRECT, "code": code}, headers={"Accept": "application/json"}) as r:
                body = await r.json(content_type=None)
            if not body.get("access_token"):
                raise RuntimeError(body.get("message") or body.get("error") or f"HTTP {r.status}")
            config.set_secret("ANILIST_TOKEN", body["access_token"])
            await core.reload_mcp()  # the AniList server reads the token from its environment at start
            core.events.publish("anilist", connected=True)
            logger.info("AniList connected")
        except Exception as e:
            logger.error("AniList sign-in failed: {}", e)
            core.events.publish("anilist", connected=False, error=str(e))
        finally:
            await runner.cleanup()

    asyncio.create_task(finish())
    url = AUTHORIZE + "?" + urlencode({"client_id": cid, "redirect_uri": REDIRECT, "response_type": "code",
                                       "state": state})
    webbrowser.open(url)
    return url
