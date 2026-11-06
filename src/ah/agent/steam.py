"""Steam sense (senses.steam): which friends are online or in a game, and what on your wishlist is on sale.

Setup: STEAM_API_KEY in .env (steamcommunity.com/dev/apikey) and your SteamID64 in steam.steam_id; your friends list
and wishlist need to be visible (Steam privacy settings). Prices come from the Steam Store itself in steam.country's
currency: SteamDB has no API and doesn't allow scraping.
"""
from __future__ import annotations

import re
import time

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


STATES = {0: "offline", 1: "online", 2: "busy", 3: "away", 4: "snooze", 5: "looking to trade", 6: "looking to play"}


async def friends(steam_id: str, everyone: bool = False) -> list[dict]:
    """Friends online now (or all of them): [{"id", "name", "game", "state", "last_seen"}], in a game first. game is
    "" when not playing; last_seen is when an offline friend logged off (unix time, 0 if hidden)."""
    key = config.secret("STEAM_API_KEY")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
        steam_id = await steamid64(s, steam_id)
        ids = [f["steamid"] for f in (await _get(s, f"{API}/ISteamUser/GetFriendList/v1/", key=key, steamid=steam_id,
                                                 relationship="friend")).get("friendslist", {}).get("friends", [])]
        players = []
        for i in range(0, len(ids), 100):  # 100 per call
            players += (await _get(s, f"{API}/ISteamUser/GetPlayerSummaries/v2/", key=key,
                                   steamids=",".join(ids[i:i + 100]))).get("response", {}).get("players", [])
    out = [{"id": p["steamid"], "name": p.get("personaname", "?"), "game": p.get("gameextrainfo", ""),
            "state": STATES.get(p.get("personastate", 0), "online"), "last_seen": p.get("lastlogoff", 0)}
           for p in players if everyone or p.get("personastate", 0) != 0]
    logger.debug("steam: {} friends, {} returned", len(ids), len(out))
    if not ids:
        logger.info("steam: friends list is empty or private (Steam → Privacy → Friends list: Public)")
    return sorted(out, key=lambda f: (not f["game"], f["state"] == "offline", f["name"].lower()))


# --- watches: "tell me when Kairan is online" ---------------------------------------------------------------------
# data/steam_watch.json: [{"id", "name", "game", "once"}]. A watched friend's state ("friend:<name>": the game,
# "online" or "offline") is kept only to see the change the alert is for: never learned as a habit, and wiped when
# the watch ends. "Tell me when Kairan is online" (once) was saved as every time, and his play times went into the
# owner's habits (2026-11-05): watching a friend for an alert is not monitoring them.
WATCH = config.DATA / "steam_watch.json"


def watches() -> list[dict]:
    import json
    try:
        return json.loads(WATCH.read_text("utf-8"))
    except (OSError, ValueError):
        return []


def _save(ws: list[dict], db=None) -> None:
    """Saves the watches; with `db`, a friend no longer watched leaves no trace in the activity log."""
    import json
    if db is not None:
        kept = {w["name"] for w in ws}
        for w in watches():
            if w["name"] not in kept:
                db.execute("DELETE FROM events WHERE kind=?", (f"friend:{w['name']}",))
    WATCH.write_text(json.dumps(ws, ensure_ascii=False, indent=1), "utf-8")


def status(f: dict | None) -> str:
    """A watched friend's signal value: the game, "online" or "offline"."""
    return "offline" if not f or f["state"] == "offline" else f["game"] or "online"


def matches(w: dict, value: str) -> bool:
    """A watch with no game fires when the friend comes online (in a game or not); with games, when they're in one
    of them (part of a name, any case; "Stellaris, War Thunder" is either)."""
    games = [g.strip().lower() for g in w["game"].split(",") if g.strip()]
    if not games:
        return value != "offline"
    return value not in ("online", "offline") and any(g in value.lower() for g in games)


def in_hours(w: dict, hour: int) -> bool:
    """The watch's own hours ("18-23", local), or always."""
    from ah.agent.companion import quiet
    return not w.get("hours") or quiet(w["hours"], hour)


def tools(core) -> list:
    from pydantic import BaseModel, Field

    from ah.agent.tools import Tool

    class Find(BaseModel):
        name: str = Field("", description="Part of a friend's name to look for, any case; empty lists everyone online")

    class Watch(BaseModel):
        friend: str = Field(description="The friend's Steam name (or part of it)")
        game: str = Field("", description="Only when they start this game (part of its name; several, comma-separated); "
                                          "empty: when they come online at all")
        hours: str = Field("", description="Only between these local hours, start-end like '18-23'; empty for any time")
        once: bool = Field(True, description="True (the usual): tell them the first time, then stop watching. False "
                                             "only when they ask for every time ('always', 'every time', 'whenever')")
        remove: bool = Field(False, description="True: stop watching this friend instead")

    def ready() -> str:
        if not (core.cfg.senses.steam and core.cfg.steam.steam_id and config.secret("STEAM_API_KEY")):
            return "Steam isn't set up (Settings → Senses: Steam, a SteamID and STEAM_API_KEY)."
        return ""

    async def steam_friends(name: str) -> tuple[bool, str]:
        if why := ready():
            return False, why
        fs = await friends(core.cfg.steam.steam_id, everyone=bool(name))
        if name:
            fs = [f for f in fs if name.lower() in f["name"].lower()]
            if not fs:
                return True, f"No friend on Steam matches {name!r}."
        line = lambda f: f"{f['name']}: " + (f"playing {f['game']}" if f["game"] else f["state"]) + (  # noqa: E731
            f" (last online {time.strftime('%d %b %H:%M', time.localtime(f['last_seen']))})"
            if f["state"] == "offline" and f["last_seen"] else "")
        playing = sum(1 for f in fs if f["game"])
        head = "" if name else f"{len(fs)} friends online, {playing} in a game.\n"
        return True, head + "\n".join(line(f) for f in fs)

    async def steam_watch(friend: str, game: str, once: bool, remove: bool, hours: str = "") -> tuple[bool, str]:
        if why := ready():
            return False, why
        ws = watches()
        if remove:
            kept = [w for w in ws if friend.lower() not in w["name"].lower()]
            _save(kept, getattr(getattr(core, "agent", None), "db", None))
            return True, f"Stopped watching {len(ws) - len(kept)} friend(s) matching {friend!r}."
        fs = [f for f in await friends(core.cfg.steam.steam_id, everyone=True) if friend.lower() in f["name"].lower()]
        if len(fs) != 1:
            names = ", ".join(f["name"] for f in fs[:8])
            return False, (f"No friend matches {friend!r}." if not fs else f"Several friends match {friend!r}: {names}. "
                           "Which one?")
        f = fs[0]
        hours = hours.strip()
        if hours and not re.fullmatch(r"\d{1,2}-\d{1,2}", hours):
            return False, "hours must look like 18-23 (start-end, local time)."
        ws = [w for w in ws if w["id"] != f["id"]] + [{"id": f["id"], "name": f["name"], "game": game.strip(),
                                                       "hours": hours, "once": once}]
        _save(ws)
        return True, (f"Watching {f['name']}: I'll tell you when they {f'start {game}' if game.strip() else 'come online'}"
                      f"{f' between {hours} h' if hours else ''}{', once, then stop' if once else ', every time'}. "
                      f"Right now: {status(f)}.")

    return [Tool("steam_friends", "The user's Steam friends: everyone online and what each is playing, or one friend "
                 "by name (online or not, with when they were last on). Use it for any question about Steam friends.",
                 steam_friends, Find),
            Tool("steam_watch", "Tell the user when a Steam friend comes online or starts a given game, once (the "
                 "usual) or every time; or stop watching them.",
                 steam_watch, Watch, risk="write")]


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
