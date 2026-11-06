"""Desktop tools and notify routing (6.16): speak, get_presence, notify, avatar_express.

`at_pc`: the user's last voice activity or keyboard/mouse input is within `presence.away_after_s`. notify speaks
at the PC when they're there (only `high` urgency in Game profile), else sends to Telegram (a voice note for
`high`), and says where it went (NTF-03).
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from ah.agent import phone
from ah.agent.tools import OWNER_CHANNELS, Tool

EMOTIONS = Literal["neutral", "warm", "happy", "amused", "curious", "concerned", "serious", "sad"]
Urgency = Literal["low", "normal", "high"]


_input = {"at": time.monotonic(), "hooked": False, "started": False}  # the last real keyboard/mouse event


def _watch_input() -> None:
    """Low-level keyboard and mouse hooks (their own thread and message loop): only actual keys and mouse moves
    count. GetLastInputInfo also counts other devices: on this PC something (a controller driver, Parsec, Armoury
    Crate...) reset it every few milliseconds, so the user always looked active and the event log never changed."""
    import ctypes.wintypes as w

    user32 = ctypes.windll.user32
    proc_t = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, w.WPARAM, w.LPARAM)
    user32.CallNextHookEx.argtypes = [w.HHOOK, ctypes.c_int, w.WPARAM, w.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, proc_t, w.HINSTANCE, w.DWORD]
    user32.SetWindowsHookExW.restype = w.HHOOK

    @proc_t
    def seen(n, wp, lp):  # must return fast: Windows drops a hook that stalls input
        _input["at"] = time.monotonic()
        return user32.CallNextHookEx(None, n, wp, lp)

    hooks = [user32.SetWindowsHookExW(kind, seen, None, 0) for kind in (13, 14)]  # WH_KEYBOARD_LL, WH_MOUSE_LL
    _input["hooked"] = all(hooks)
    logger.info("input watch: {}", "keyboard and mouse hooks" if _input["hooked"] else "hooks refused; using "
                "GetLastInputInfo (other devices may keep the user looking active)")
    msg = w.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:  # hooks are called from this thread's loop
        user32.DispatchMessageW(ctypes.byref(msg))


def windows_idle_s() -> float:
    """Windows' own idea of idle time (GetLastInputInfo): any input device, not only keyboard and mouse."""
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000


def last_input_s() -> float:
    """Seconds since the last keyboard or mouse input (the hooks once running, Windows' count until then)."""
    if not _input["started"]:
        import threading

        _input["started"] = True
        threading.Thread(target=_watch_input, name="input-watch", daemon=True).start()
    return time.monotonic() - _input["at"] if _input["hooked"] else windows_idle_s()


def foreground_exe() -> str:
    """Full path of the foreground window's program, or ""."""
    return _exe_of(ctypes.windll.user32.GetForegroundWindow())


APPS = {"code": "VS Code", "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox", "zen": "Zen browser",
        "discord": "Discord", "spotify": "Spotify", "explorer": "File Explorer", "winword": "Word",
        "excel": "Excel", "powerpnt": "PowerPoint", "outlook": "Outlook", "olk": "Outlook", "obsidian": "Obsidian",
        "steam": "Steam", "windowsterminal": "Terminal", "claude": "Claude", "blender": "Blender",
        "photoshop": "Photoshop", "notepad": "Notepad", "vlc": "VLC", "telegram": "Telegram", "whatsapp": "WhatsApp"}


def app_name(exe: str) -> str:
    """The program by its name, never its window title (that can be a document or a message): "VS Code"."""
    stem = Path(exe).stem.lower() if exe else ""
    return APPS.get(stem, stem.replace("_", " ").title()) if stem else ""


def now_playing() -> str:
    """What Spotify plays ("Artist - Song"), from its window title; "" when paused or not running.
    ponytail: Spotify only; Windows' media session API (other players) needs the winrt package."""
    u = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(hwnd, _):
        if u.IsWindowVisible(hwnd) and _exe_of(hwnd).lower().endswith("\\spotify.exe"):
            buf = ctypes.create_unicode_buffer(256)
            u.GetWindowTextW(hwnd, buf, 256)
            if " - " in buf.value:  # "Spotify Premium" etc. while paused
                found.append(buf.value)
        return True

    u.EnumWindows(each, 0)
    return found[0][:120] if found else ""


def _exe_of(hwnd) -> str:
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    pid = ctypes.c_ulong()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
        return buf.value if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
    finally:
        k.CloseHandle(h)


def is_game(exe: str, games, state: int) -> bool:
    """SUP-05 / ALV-07. state: SHQueryUserNotificationState (3 = full-screen Direct3D app)."""
    e = exe.lower()
    if e.rsplit("\\", 1)[-1] in NOT_GAMES:  # the console full-screen is full-screen Direct3D too: it unloaded itself
        return False
    return (state == 3 or (bool(e) and (e.rsplit("\\", 1)[-1] in {x.lower() for x in games.exe_allowlist}
                                        or any(m in e for m in LIBRARIES)
                                        or any(e.startswith(p.lower().rstrip("\\") + "\\") for p in games.library_paths))))


NOT_GAMES = {"ah-ui.exe"}  # its own windows (console, avatar, settings) are never a game
LIBRARIES = ("\\steamapps\\common\\", "\\epic games\\", "\\xboxgames\\")  # any drive's game library
ACF = re.compile(r'"(name|installdir)"\s+"([^"]*)"')
EPIC = Path(os.environ.get("PROGRAMDATA", "C:\\ProgramData")) / "Epic/EpicGamesLauncher/Data/Manifests"


@lru_cache(maxsize=64)
def game_name(exe: str, manifests: Path = EPIC) -> str:
    """The game's store name, offline: Steam's appmanifest_*.acf next to the steamapps\\common folder the exe
    lives in, or Epic's launcher manifests. "" when it's neither (the caller falls back to the window title)."""
    i = exe.lower().find("\\steamapps\\common\\")
    if i >= 0:
        folder = exe[i + len("\\steamapps\\common\\"):].split("\\")[0].lower()
        for acf in Path(exe[:i], "steamapps").glob("appmanifest_*.acf"):
            d = dict(ACF.findall(acf.read_text("utf-8", "replace")))
            if d.get("installdir", "").lower() == folder:
                return d.get("name", "")
    for item in manifests.glob("*.item") if manifests.is_dir() else ():
        try:
            m = json.loads(item.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        loc = str(m.get("InstallLocation", "")).rstrip("\\/").lower().replace("/", "\\")
        if loc and exe.lower().startswith(loc + "\\"):
            return m.get("DisplayName", "")
    return ""


def window_title() -> str:
    u = ctypes.windll.user32
    buf = ctypes.create_unicode_buffer(256)
    u.GetWindowTextW(u.GetForegroundWindow(), buf, 256)
    return buf.value


async def watch_games(core) -> None:
    """Desk ↔ Game profile, and which game (core.game). ponytail: no NVML VRAM trigger yet; add it when a game
    slips past both checks."""
    import asyncio

    from loguru import logger

    last_seen = 0.0
    while True:
        await asyncio.sleep(10)
        try:
            state = ctypes.c_int(0)
            ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
            now, exe = time.monotonic(), foreground_exe()
            if is_game(exe, core.cfg.games, state.value):
                last_seen = now
                core.game = game_name(exe) or window_title() or Path(exe).stem
            if core.voice:
                core.voice.refresh_state()  # the orb's resting look: gaming / quiet / away / idle
            profile = "game" if now - last_seen < core.cfg.games.hysteresis_s and last_seen else "desk"
            if profile != core.profile:
                core.profile = profile
                if core.voice:
                    core.voice.profile = profile
                if profile == "desk":
                    core.game = ""
                logger.info("profile: {}{}", profile, f" ({core.game})" if core.game else "")
                if hasattr(core, "follow_profile"):  # unload for a heavy game, or the game model; back after
                    asyncio.create_task(core.follow_profile(), name="model")
        except Exception as e:
            logger.debug("game detection: {}", e)


def presence(core) -> dict:
    voice = core.voice
    last_voice = time.monotonic() - voice.last_owner_voice if voice and voice.last_owner_voice else 1e9
    idle = last_input_s()
    return {"at_pc": min(last_voice, idle) < core.cfg.presence.away_after_s,
            "last_voice_s": round(min(last_voice, 1e6)), "last_input_s": round(idle),
            "profile": core.profile, "game": getattr(core, "game", ""), "muted": bool(voice and voice.muted),
            "in_conversation": bool(voice and voice.window_open()), "phone": phone.state(core.cfg)}


async def message_owner(core, text: str, voice: bool = False, silent: bool = False) -> str:
    """A message to the user's phone, the first way that works: the agent's own Telegram account (the main
    channel), the Telegram bot, a Discord DM. Returns which, or "" when none could."""
    if (ub := getattr(core, "userbot", None)) and await ub.send_owner(text, voice=voice, silent=silent):
        how = "Telegram, from the agent's own account"
    elif core.telegram and core.telegram.ready():
        await core.telegram.send_owner(text, voice=voice, silent=silent)
        how = "Telegram (the bot)"
    elif core.discord and await core.discord.dm_owner(text):
        how = "a Discord DM"
    else:
        logger.warning("message to the owner not delivered: no Telegram bot, Telegram account or Discord")
        return ""
    logger.info("message to the owner via {} ({} chars{})", how, len(text), ", voice note" if voice else "")
    told_on_telegram(core, text, how)
    return how


def told_on_telegram(core, text: str, how: str) -> None:
    """What reached their Telegram goes into the Telegram conversation: they reply to it there ("what about the STF
    extension?" got "I don't see any STF extension": the job's message wasn't in the chat it saw)."""
    if how.startswith("Telegram") and (agent := getattr(core, "agent", None)):
        from ah.agent.core import day_key
        agent.note(day_key("telegram"), "assistant", text, "telegram")


async def call_owner(core, reason: str, via: str = "telegram") -> tuple[bool, str]:
    """A voice call to the user: a real Telegram call to their phone; Discord (a voice channel and a link) only
    when they asked for Discord. No silent fallback: a failed Telegram call is reported, so it can be fixed."""
    if via == "discord":
        if not core.discord:
            return False, "Discord isn't connected."
        out = await core.discord.call_owner(reason)
        logger.info("call_user via Discord: {}", out)
        return not out.startswith(("Discord isn't", "No voice")), out
    from ah import flow

    flow.emit("tools", "call", f"calling via {via}")
    cfg = getattr(core, "cfg", None)
    if cfg and phone.state(cfg).get("in_call"):  # ringing them mid-call would interrupt someone else
        logger.info("call_user: they're on another call; not calling")
        return False, "They're on another phone call right now; send a message instead, or try again later."
    ub = getattr(core, "userbot", None)
    if not (ub and ub.ready()):
        logger.warning("call_user: the agent's Telegram account isn't logged in")
        return False, "The agent's Telegram account isn't logged in (Settings → Integrations → Telegram account)."
    out = await ub.call_owner(reason)
    logger.info("call_user via Telegram: {}", out)
    return out.startswith("Calling"), out


async def notify(core, text: str, urgency: str = "normal") -> str:
    """Spoken where the user is listening (the Discord call they're in with her, else the desk), written where
    they'll read it when away (Telegram, else a Discord DM). The phone's state shapes the phone message: a voice
    note while driving, silent when it's low urgency, and urgent news at home is also said out loud at the desk.
    Says where it went (NTF-03)."""
    from ah import flow

    where = await _notify(core, text, urgency)
    logger.info("notify ({}): {}", urgency, where)
    out = ("out:call" if "Telegram call" in where else "out:discord" if "Discord" in where else
           "out:userbot" if "own account" in where else "out:telegram" if "Telegram" in where else "out:voice")
    flow.emit("notify", out, f"{urgency}: {where}", ok=not where.startswith("not delivered"))
    return where


async def _notify(core, text: str, urgency: str) -> str:
    p = presence(core)
    voice, discord, ub = core.voice, core.discord, getattr(core, "userbot", None)
    if discord and discord.in_call():  # the desk mic is off; they hear her in the call
        await discord.say_in_call(text)
        return "said in the Discord call"
    if ub and ub.in_call:
        await ub.say(text)
        return "said in the Telegram call"
    desk_ok = bool(voice and voice.session and not p["muted"])
    # Low urgency (a module down, a heads-up that can wait) is a note to read later, never said out loud over what
    # they're doing: the doctor's "browseros-neo is down" kept interrupting at the desk.
    if p["at_pc"] and desk_ok and urgency != "low" and (core.profile != "game" or urgency == "high"):
        voice.say_proactive(text)
        return "spoken at the PC"
    ph = p["phone"]
    driving = ph.get("activity") in ("driving", "in_vehicle") or bool(ph.get("car"))
    driving = driving or bool(ph.get("earbuds"))  # earbuds in: a voice note they can just listen to
    if sent := await message_owner(core, text, voice=urgency == "high" or driving, silent=urgency == "low"):
        why = "earbuds in" if ph.get("earbuds") else "they're driving"
        where = f"sent to the user's phone ({sent}" + (f", as a voice note: {why}"
                                                      if driving and sent.startswith("Telegram") else "") + ")"
        if urgency == "high" and ph.get("place") == "home" and desk_ok:
            voice.say_proactive(text)  # home but away from the PC: they may hear it from the next room
            where += " and said out loud at the PC"
        return where
    if voice and voice.session:  # nowhere better: queue it for when they're back
        voice.say_proactive(text)
        return "queued to be spoken at the PC (no Telegram or Discord to send it to)"
    return "not delivered: no voice session, Telegram or Discord"


class Speak(BaseModel):
    text: str
    urgency: Urgency = "normal"


class Notify(BaseModel):
    text: str = Field(description="The message, complete on its own")
    urgency: Urgency = "normal"


class Express(BaseModel):
    emotion: EMOTIONS
    seconds: float = 3


class CallUser(BaseModel):
    reason: str = Field(description="What you're calling about, said as soon as they pick up")
    via: Literal["telegram", "discord"] = Field("telegram", description="telegram, always, unless they explicitly "
                                                "asked for a Discord call")


class SendToMe(BaseModel):
    text: str = Field(description="What to send, complete on its own (the thing they asked for, not a reference to it)")
    to: Literal["telegram", "discord"] = Field(description="telegram: their phone; discord: a direct message")
    voice_note: bool = Field(False, description="Also as a voice note in your voice (Telegram only)")


class Media(BaseModel):
    action: Literal["play_pause", "next", "previous", "stop", "volume_up", "volume_down", "mute", "search", "open"] = Field(
        description="play_pause toggles; next/previous skip tracks; volume_up/down change the system volume; search "
                    "opens Spotify's search for `query` (it can't press play on a result); open starts Spotify")
    query: str = Field("", description="for search: what to look up (an artist, album, song or playlist)")
    steps: int = Field(1, ge=1, le=25, description="for volume_up/down: how many steps, each about 2%")


MEDIA_KEYS = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2, "mute": 0xAD, "volume_down": 0xAE,
              "volume_up": 0xAF}


async def media_control(action: str, query: str = "", steps: int = 1) -> tuple[bool, str]:
    """Spotify (and any player listening to the media keys), through the keyboard's media keys: no account, no API key.
    ponytail: keys can't pick a track; playing a given song needs the Spotify Web API (an OAuth app) if that's wanted."""
    import asyncio
    import urllib.parse

    if action in ("search", "open"):
        if action == "search" and not query.strip():
            return False, "search needs a query."
        try:
            os.startfile("spotify:search:" + urllib.parse.quote(query.strip()) if action == "search" else "spotify:")  # noqa: S606
        except OSError:
            return False, "Spotify isn't installed (its spotify: links don't open)."
        return True, (f"Opened Spotify's search for {query!r}; pick a result there to play it." if action == "search"
                      else "Opened Spotify.")
    key = MEDIA_KEYS[action]
    for _ in range(steps if action.startswith("volume") else 1):
        ctypes.windll.user32.keybd_event(key, 0, 0, 0)
        ctypes.windll.user32.keybd_event(key, 0, 2, 0)  # KEYEVENTF_KEYUP
    await asyncio.sleep(0.8)  # the window title catches up with the new track
    now = now_playing()
    return True, f"Done ({action.replace('_', ' ')}). " + (f"Now playing: {now}." if now else "Nothing is playing now (paused or stopped).")


class ImageSearch(BaseModel):
    query: str = Field(description="what the picture should show, e.g. 'Lucy Cyberpunk Edgerunners'")


CHARACTERS = ("query($s:String){Page(perPage:6){characters(search:$s){name{full} image{large} siteUrl "
              "media(perPage:1){nodes{title{romaji english}}}}}}")


async def image_search(query: str) -> tuple[bool, str] | dict:
    """Pictures from two official, keyless APIs: AniList's character art (anime, manga and game characters) and
    Wikimedia Commons (photos of anything). Links the console shows and Telegram previews."""
    import aiohttp

    words = query.split()
    imgs: list[dict] = []
    async with aiohttp.ClientSession(headers={"User-Agent": "AugmentedHuman/0.1 (personal assistant)"},
                                     timeout=aiohttp.ClientTimeout(total=15)) as s:
        # "Lucy Cyberpunk Edgerunners": AniList finds no character by the whole phrase, so the name alone, kept only
        # where the show matches the rest of the words
        for q, rest in ((query, set()), (words[0], {w.lower() for w in words[1:]})) if len(words) > 1 else ((query, set()),):
            try:
                async with s.post("https://graphql.anilist.co", json={"query": CHARACTERS, "variables": {"s": q}}) as r:
                    chars = ((await r.json(content_type=None)).get("data") or {}).get("Page", {}).get("characters", [])
            except Exception as e:
                logger.warning("image_search: AniList: {}", e)
                chars = []
            for c in chars:
                show = " / ".join(dict.fromkeys(filter(None, ((c.get("media") or {}).get("nodes") or [{}])[0].get("title", {}).values())))
                if c.get("image", {}).get("large") and (not rest or rest & set(re.findall(r"\w+", show.lower()))):
                    imgs.append({"title": f"{c['name']['full']} · {show}"[:80], "image": c["image"]["large"], "page": c["siteUrl"]})
            if imgs:
                break
        try:
            async with s.get("https://commons.wikimedia.org/w/api.php", params={
                    "action": "query", "format": "json", "generator": "search", "gsrsearch": query, "gsrnamespace": 6,
                    "gsrlimit": 6, "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 640}) as r:
                pages = ((await r.json(content_type=None)).get("query") or {}).get("pages", {}).values()
            imgs += [{"title": p["title"].removeprefix("File:").rsplit(".", 1)[0][:80], "image": p["imageinfo"][0]["thumburl"].split("?")[0],
                      "page": p["imageinfo"][0]["descriptionurl"]} for p in pages if p.get("imageinfo")]
        except Exception as e:
            logger.warning("image_search: Commons: {}", e)
    imgs = imgs[:6]
    if not imgs:
        return False, f"No pictures found for {query!r}."
    return {"query": query, "images": imgs, "source": "AniList · Wikimedia Commons",
            "note": "Shown on the console. To send one, put its image link in send_to_me: Telegram shows the picture."}


def tools(core) -> list[Tool]:
    async def speak(text: str, urgency: str) -> tuple[bool, str]:
        if not (core.voice and core.voice.session):
            return False, "No voice session at the PC."
        core.voice.say_proactive(text)
        return True, "Queued; spoken when nobody is talking."

    async def get_presence() -> dict:
        return presence(core)

    async def notify_tool(text: str, urgency: str) -> str:
        return "Delivered: " + await notify(core, text, urgency)

    async def express(emotion: str, seconds: float) -> tuple[bool, str]:
        if not core.voice:
            return False, "No avatar."
        core.voice.event("emotion", name=emotion, intensity=1.0, seconds=seconds)
        return True, "Shown."

    async def send_to_me(text: str, to: str, voice_note: bool) -> tuple[bool, str]:
        """"Send it to my Telegram / my Discord": always to the user themselves, never anyone else."""
        if to == "telegram":
            if (ub := getattr(core, "userbot", None)) and await ub.send_owner(text, voice=voice_note):
                told_on_telegram(core, text, "Telegram")
                return True, "Sent to the user's Telegram, from the agent's own account."
            if core.telegram and core.telegram.ready():
                await core.telegram.send_owner(text, voice=voice_note)
                told_on_telegram(core, text, "Telegram")
                return True, "Sent to the user's Telegram (the bot)."
            return False, "Telegram isn't connected (no bot or account, or no owner id set)."
        if not (core.discord and await core.discord.dm_owner(text)):
            return False, "Discord can't DM the user (no bot, or no owner id set)."
        return True, "Sent to the user as a Discord direct message."

    async def call_user(reason: str, via: str) -> tuple[bool, str]:
        return await call_owner(core, reason, via)

    async def end_call() -> tuple[bool, str]:
        """Hangs up the call it's in: Telegram after the goodbye in this reply, Discord right away."""
        if (ub := getattr(core, "userbot", None)) and ub.in_call:
            return True, ub.end_call()
        if core.discord and core.discord.in_call():
            await core.discord.leave()
            logger.info("end_call: left the Discord call")
            return True, "Left the Discord call."
        return False, "Not in a call."

    return [
        Tool("call_user", "Call the user by voice to talk now: a real Telegram call to their phone. Discord only "
             "when they explicitly ask for a Discord call. Says the reason when they pick up and stays on for a "
             "conversation. If it fails, tell them the reason it gives, word for word: don't guess another.",
             call_user, CallUser),
        Tool("end_call", "Hang up the voice call you're in (Telegram or Discord). When they said goodbye, say a short "
             "goodbye in the same reply and the call ends after it. Otherwise it doesn't hang up yet: ask whether "
             "they still need you, and their yes ends it. Use it once the call's purpose looks done.",
             end_call, channels=OWNER_CHANNELS | {"discord_voice"}),
        Tool("speak", "Say something out loud at the PC later, when nobody is talking (not for replying now).",
             speak, Speak),
        Tool("get_presence", "Is the user at the PC? Last voice and input, profile, game, mute, and where their "
             "phone says they are (place, activity, battery).", get_presence),
        Tool("notify", "Tell the user something wherever they are: spoken at the PC, else their phone. "
             "Says where it went.", notify_tool, Notify),
        Tool("avatar_express", "Show an emotion on the avatar for a few seconds.", express, Express),
        Tool("media_control", "Control music on this PC (Spotify): play or pause, next or previous track, stop, "
             "system volume up/down or mute, open Spotify, or open its search for an artist/song. Use it when they ask "
             "to play, pause, skip, or change the volume; it says what's playing after.", media_control, Media, risk="write",
             summary=lambda a: f"music: {a.get('action', '').replace('_', ' ')}{' ' + a['query'] if a.get('query') else ''}"),
        Tool("image_search", "Find pictures on the web (a character, a place, a product): they appear on the console "
             "screen, and their links can go to the user's Telegram with send_to_me. Use it whenever they ask for an "
             "image or picture of something.", image_search, ImageSearch),
        # Also from a Discord call ("send it to my Telegram"): it only ever reaches the owner, so a guest can't
        # use it to message anyone, and a Discord run has no private memory to leak.
        Tool("send_to_me", "Send something to the user's own Telegram or Discord DMs when they ask (\"send it to "
             "my Telegram\", \"DM me that\"): a summary, a link, a list, what you just said.", send_to_me, SendToMe,
             risk="write", channels=OWNER_CHANNELS | {"discord", "discord_voice"}),
    ]
