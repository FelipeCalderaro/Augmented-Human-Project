"""Steam sense (senses.steam): which friends are online or in a game, and what on your wishlist is on sale.

Setup: STEAM_API_KEY in .env (steamcommunity.com/dev/apikey) and your SteamID64 in steam.steam_id; your friends list
and wishlist need to be visible (Steam privacy settings). Prices come from the Steam Store itself in steam.country's
currency: SteamDB has no API and doesn't allow scraping.
"""
from __future__ import annotations

import re

import aiohttp
from loguru import logger

from ah import config

API = "https://api.steampowered.com"
STORE = "https://store.steampowered.com/api/appdetails"
_names: dict[int, str] = {}  # appid → name, they don't change


async def _get(s: aiohttp.ClientSession, url: str, **params) -> dict:
    async with s.get(url, params=params) as r:
        r.raise_for_status()
        return await r.json()


_ids: dict[str, str] = {}  # profile name → SteamID64


async def steamid64(s: aiohttp.ClientSession, who: str) -> str:
    """The 17-digit SteamID64 from what the user typed: the number itself, a profile URL, or the custom name
    (steamcommunity.com/id/<name>), resolved once with the Web API key."""
    who = who.strip().rstrip("/").rsplit("/", 1)[-1]
    if re.fullmatch(r"\d{17}", who):
        return who
    if who not in _ids:
        got = (await _get(s, f"{API}/ISteamUser/ResolveVanityURL/v1/", key=config.secret("STEAM_API_KEY"),
                          vanityurl=who)).get("response", {})
        if got.get("success") != 1:
            raise ValueError(f"no Steam profile named {who!r}: use the SteamID64 (17 digits) or your profile URL")
        _ids[who] = got["steamid"]
        logger.info("steam: profile {} is SteamID64 {}", who, _ids[who])
    return _ids[who]


async def friends(steam_id: str) -> list[dict]:
    """Friends online now: [{"name", "game"}] (game "" when just online)."""
    key = config.secret("STEAM_API_KEY")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
        steam_id = await steamid64(s, steam_id)
        ids = [f["steamid"] for f in (await _get(s, f"{API}/ISteamUser/GetFriendList/v1/", key=key, steamid=steam_id,
                                                 relationship="friend")).get("friendslist", {}).get("friends", [])]
        players = []
        for i in range(0, len(ids), 100):  # 100 per call
            players += (await _get(s, f"{API}/ISteamUser/GetPlayerSummaries/v2/", key=key,
                                   steamids=",".join(ids[i:i + 100]))).get("response", {}).get("players", [])
    online = [{"name": p.get("personaname", "?"), "game": p.get("gameextrainfo", "")}
              for p in players if p.get("personastate", 0) != 0]
    logger.debug("steam: {} friends, {} online", len(ids), len(online))
    if not ids:
        logger.info("steam: friends list is empty or private (Steam → Privacy → Friends list: Public)")
    return online


async def wishlist_sales(steam_id: str, country: str) -> list[dict]:
    """Wishlisted games on sale: [{"appid", "name", "discount", "price"}], biggest discount first."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s:
        steam_id = await steamid64(s, steam_id)
        items =(await _get(s, f"{API}/IWishlistService/GetWishlist/v1/", steamid=steam_id)).get("response", {})
        apps = [i["appid"] for i in items.get("items", [])]
        sales = []
        for i in range(0, len(apps), 50):  # several appids at once only work with filters=price_overview
            got = await _get(s, STORE, appids=",".join(map(str, apps[i:i + 50])), filters="price_overview", cc=country)
            for appid, v in got.items():
                p = (v.get("data") or {}) if isinstance(v, dict) and v.get("success") else {}
                if (p := p.get("price_overview") if isinstance(p, dict) else None) and p.get("discount_percent", 0) > 0:
                    sales.append({"appid": int(appid), "discount": p["discount_percent"],
                                  "price": p.get("final_formatted", "")})
        for x in sales:  # names one by one, only for what's on sale
            if x["appid"] not in _names:
                d = (await _get(s, STORE, appids=x["appid"], filters="basic")).get(str(x["appid"]), {})
                _names[x["appid"]] = (d.get("data") or {}).get("name", f"app {x['appid']}")
            x["name"] = _names[x["appid"]]
    logger.info("steam: {} wishlist games, {} on sale", len(apps), len(sales))
    if not apps:
        logger.info("steam: wishlist is empty or private (Steam → Privacy → Game details: Public)")
    return sorted(sales, key=lambda x: -x["discount"])
