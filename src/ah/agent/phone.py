"""Where your phone says you are, so she reaches you the right way (6.16 notify routing).

Connectors write one shared state (data/phone.json):
- Telegram: send the bot your location, or share live location; places come from `phone.home` / `phone.work`.
- POST /phone with WEBHOOK_TOKEN: Home Assistant (companion app zones), iOS Shortcuts (arrive/leave automations),
  Tasker or MacroDroid on Android. Body: any of place, lat, lon, battery, charging, activity, wifi.

The state is untrusted input from outside: only known fields, typed and bounded, are kept, and nothing of it is
ever an instruction.
"""
from __future__ import annotations

import json
import math
import time
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from ah.agent.tools import Tool
from ah.config import DATA

FILE = DATA / "phone.json"
ACTIVITIES = {"still", "walking", "running", "cycling", "driving", "in_vehicle", "unknown"}
HEALTH = {"heart_rate", "steps", "steps_yesterday", "active_calories", "active_calories_yesterday", "workout",
          "sleeping", "slept_h", "woke", "hrv", "hrv_base", "distance", "distance_yesterday",
          "worn", "watch_battery", "motion", "deep_min", "rem_min"}  # own freshness (health_ts)
PHONE_EXTRA = {"car", "screen_time_min", "notifications"}  # MacroDroid/Tasker: shown while fresh, never refresh place


def from_apps(raw: dict, s: dict) -> dict:
    """The phone apps' own formats, as our flat fields. OwnTracks (location, battery, zones; owntracks.org JSON)
    and HC Webhook (Health Connect: Galaxy Watch via Samsung Health; heart_rate/steps/sleep arrays). Anything
    else passes through as it is."""
    if raw.get("_type") == "location":  # OwnTracks
        out = {"lat": raw.get("lat"), "lon": raw.get("lon"), "battery": raw.get("batt")}
        if raw.get("bs") in (1, 2, 3):
            out["charging"] = raw["bs"] in (2, 3)
        if isinstance(raw.get("inregions"), list) and raw["inregions"] and isinstance(raw["inregions"][0], str):
            out["place"] = raw["inregions"][0]  # a zone you named in the app wins over coordinates
        if isinstance(raw.get("SSID"), str):
            out["wifi"] = raw["SSID"]
        if isinstance(raw.get("vel"), (int, float)):  # km/h. ponytail: speed bands, not activity recognition
            out["activity"] = "driving" if raw["vel"] >= 25 else "walking" if raw["vel"] >= 3 else "still"
        return out
    if raw.get("_type") == "transition" and isinstance(raw.get("desc"), str):  # OwnTracks zone enter/leave
        return {"place": raw["desc"] if raw.get("event") == "enter" else "away"}
    if "app_version" in raw:  # HC Webhook: any batch (heart_rate, steps, sleep, exercise, calories...)
        # Its "Test" button sends sample records marked `test`: they once became a fake heart rate and sleep.
        return {} if raw.get("test") else _health_connect(raw, s)
    return raw


def _health_connect(raw: dict, s: dict) -> dict:
    from datetime import datetime

    def when(r: dict, key: str) -> datetime | None:
        try:
            return datetime.fromisoformat(str(r.get(key, "")).replace("Z", "+00:00")).astimezone()
        except ValueError:
            return None

    out: dict = {}
    hr = [r for r in raw.get("heart_rate") or [] if isinstance(r, dict) and when(r, "time")]
    if hr:
        latest = max(hr, key=lambda r: when(r, "time"))
        out["heart_rate"] = latest.get("avg", latest.get("bpm"))
    # Steps and active calories arrive in batches of new and edited buckets (resent with the same start): buckets
    # of today and yesterday are kept by start time and replaced, never added twice, and summed per day.
    today = time.strftime("%Y-%m-%d")
    yesterday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
    for key, fields, top in (("steps", ("count",), 100_000), ("active_calories", ("calories",), 10_000),
                             ("distance", ("meters", "distance_meters", "value"), 200_000)):  # metres
        buckets = {k: v for k, v in s.get(f"{key}_buckets", {}).items() if k[:10] in (today, yesterday)}
        for r in raw.get(key) or []:
            t = when(r, "start_time") if isinstance(r, dict) else None
            v = next((r[f] for f in fields if isinstance(r.get(f), (int, float))), None) if t else None
            if t and t.strftime("%Y-%m-%d") in (today, yesterday) and v is not None and 0 <= v <= top:
                buckets[t.isoformat()] = v
        if buckets:
            day = lambda d: round(sum(v for k, v in buckets.items() if k[:10] == d))
            out.update({key: day(today), f"{key}_yesterday": day(yesterday), f"{key}_buckets": buckets})
    # Heart-rate variability (RMSSD): its latest value against a slow personal baseline; well below it usually
    # means stress or strain. ponytail: an exponential average, not a proper sleep-time baseline.
    hrv = [r for r in raw.get("heart_rate_variability") or [] if isinstance(r, dict) and when(r, "time")]
    if hrv:
        v = max(hrv, key=lambda r: when(r, "time"))
        v = v.get("avg", v.get("rmssd_millis"))
        if isinstance(v, (int, float)) and 5 <= v <= 300:
            base = s.get("hrv_base") or v
            out.update(hrv=round(v), hrv_base=round(0.9 * base + 0.1 * v, 1))
    # The latest workout: "running, 45 min, 7.2 km, ended 18:05".
    ex = [r for r in raw.get("exercise") or [] if isinstance(r, dict) and when(r, "end_time")]
    if ex:
        last = max(ex, key=lambda r: when(r, "end_time"))
        if isinstance(last.get("duration_seconds"), (int, float)) and 0 < last["duration_seconds"] < 24 * 3600:
            kind = str(last.get("type", "workout")).lower().removeprefix("exercise_type_").replace("_", " ")[:30]
            km = last.get("distance_meters")
            out["workout"] = {"type": kind, "min": round(last["duration_seconds"] / 60),
                              "km": round(km / 1000, 1) if isinstance(km, (int, float)) and 0 < km < 500_000 else None,
                              "end": when(last, "end_time").strftime("%Y-%m-%d %H:%M")}
    sleep = [r for r in raw.get("sleep") or [] if isinstance(r, dict) and when(r, "session_end_time")]
    if sleep:
        last = max(sleep, key=lambda r: when(r, "session_end_time"))
        if isinstance(last.get("duration_seconds"), (int, float)) and 0 < last["duration_seconds"] < 24 * 3600:
            out.update(slept_h=round(last["duration_seconds"] / 3600, 1),
                       woke=when(last, "session_end_time").strftime("%Y-%m-%d %H:%M"))
    return out


def moving(mg: int) -> str:
    """Wrist ENMO bands (Hildebrand et al. 2014, non-dominant wrist: light 45, moderate 100, vigorous 430 mg)."""
    return "resting" if mg < 45 else "light movement" if mg < 100 else "moderate movement" if mg < 430 else "vigorous movement"


def load() -> dict:
    try:
        return json.loads(FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def coords(s: str) -> tuple[float, float] | None:
    try:
        lat, lon = (float(x) for x in s.split(","))
        return lat, lon
    except ValueError:
        return None


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    (la1, lo1), (la2, lo2) = (map(math.radians, p) for p in (a, b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12_742_000 * math.asin(math.sqrt(h))


def place_of(cfg, lat: float, lon: float, learned: bool = True) -> str:
    for name in ("home", "work"):
        c = coords(getattr(cfg.phone, name))
        if c and distance_m(c, (lat, lon)) <= cfg.phone.radius_m:
            return name
    if learned:  # spots it found itself (learn.fit_places) or the user named
        from ah.agent import learn

        near = [(distance_m((s["lat"], s["lon"]), (lat, lon)), s["name"]) for s in learn.spots()]
        if near and (best := min(near))[0] <= cfg.phone.radius_m:
            return best[1]
    return "away"


def update(cfg, raw: dict, source: str) -> dict:
    """Merges one report into the state; returns the new state. Bad fields are dropped, not errors."""
    s = load()
    raw = from_apps(raw, s)
    new: dict = {}
    try:
        if raw.get("lat") is not None and raw.get("lon") is not None:
            lat, lon = float(raw["lat"]), float(raw["lon"])
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                new.update(lat=round(lat, 5), lon=round(lon, 5), place=place_of(cfg, lat, lon))
                acc = raw.get("acc")  # OwnTracks: the fix's accuracy radius in metres
                new["acc"] = round(acc) if isinstance(acc, (int, float)) and 0 < acc < 100_000 else None
                from ah.agent import learn

                learn.log_location(lat, lon)  # for the places it learns (fit_places)
    except (TypeError, ValueError):
        pass
    if isinstance(raw.get("place"), str) and raw["place"].strip():
        new["place"] = " ".join(raw["place"].split())[:40].lower()  # a named zone wins over coordinates
    if isinstance(raw.get("battery"), (int, float)) and 0 <= raw["battery"] <= 100:
        new["battery"] = int(raw["battery"])
    if isinstance(raw.get("charging"), bool):
        new["charging"] = raw["charging"]
    if str(raw.get("activity", "")).lower() in ACTIVITIES:
        new["activity"] = str(raw["activity"]).lower()
    if isinstance(raw.get("wifi"), str):
        new["wifi"] = raw["wifi"][:64]
    # A watch, through the same connectors (Health Connect / Apple Health automations, Home Assistant):
    if isinstance(raw.get("heart_rate"), (int, float)) and 25 <= raw["heart_rate"] <= 250:
        new["heart_rate"] = int(raw["heart_rate"])
    for key in ("steps", "steps_yesterday"):  # flat: the companion app's Health Connect totals
        if isinstance(raw.get(key), (int, float)) and 0 <= raw[key] <= 200_000:
            new[key] = int(raw[key])
    if isinstance(raw.get("sleeping"), bool):
        new["sleeping"] = raw["sleeping"]
    if isinstance(raw.get("worn"), bool):  # the companion app on the watch (off-body sensor)
        new["worn"] = raw["worn"]
    if isinstance(raw.get("watch_battery"), (int, float)) and 0 <= raw["watch_battery"] <= 100:
        new["watch_battery"] = int(raw["watch_battery"])
    # Arm movement: mean ENMO in milli-g over the send interval (Hildebrand et al. 2014 wrist cut-points in moving()).
    if isinstance(raw.get("motion"), (int, float)) and 0 <= raw["motion"] <= 8000:
        new["motion"] = int(raw["motion"])
    # JSON writes 7.0 as 7: whole hours arrive as ints.
    if isinstance(raw.get("slept_h"), (int, float)) and 0 < raw["slept_h"] < 24 and isinstance(raw.get("woke"), str):
        new.update(slept_h=round(float(raw["slept_h"]), 1), woke=raw["woke"][:16])
        for key in ("deep_min", "rem_min"):  # sleep stages, when the watch recorded them
            if isinstance(raw.get(key), (int, float)) and 0 <= raw[key] <= 1440:
                new[key] = int(raw[key])
    if isinstance(raw.get("hrv"), (int, float)) and "hrv_base" not in raw and 5 <= raw["hrv"] <= 300:
        base = s.get("hrv_base") or raw["hrv"]  # flat RMSSD: the same slow baseline as _health_connect
        raw = {**raw, "hrv": round(raw["hrv"]), "hrv_base": round(0.9 * base + 0.1 * raw["hrv"], 1)}
    for key in ("steps", "active_calories", "distance"):  # Health Connect's buckets, today and yesterday (from_apps)
        if isinstance(raw.get(f"{key}_buckets"), dict):
            new.update({k: raw[k] for k in (key, f"{key}_yesterday", f"{key}_buckets")})
    if isinstance(raw.get("workout"), dict):  # built and bounded in from_apps
        new["workout"] = raw["workout"]
    if isinstance(raw.get("hrv"), int):
        new.update(hrv=raw["hrv"], hrv_base=raw["hrv_base"])
    # From Automate / Tasker / MacroDroid on the phone (flat fields): connected to the car, screen time, a
    # notification; the status fields (dnd, in_call, earbuds, screen_on, foreground_app, next_alarm) below.
    if isinstance(raw.get("car"), bool):
        new["car"] = raw["car"]
        if raw["car"]:
            new["activity"] = "driving"
    if isinstance(raw.get("screen_time_min"), (int, float)) and 0 <= raw["screen_time_min"] <= 1440:
        new["screen_time_min"] = int(raw["screen_time_min"])
    n = raw.get("notification")
    if isinstance(n, dict) and isinstance(n.get("app"), str):
        keep = [x for x in s.get("notifications", []) if time.time() - x.get("ts", 0) < 7200][-7:]
        new["notifications"] = keep + [{"app": n["app"][:30], "title": str(n.get("title", ""))[:80],
                                        "ts": time.time()}]
    status = _status(raw)
    if status:  # each with its own clock (STATUS), so one never keeps another alive
        s.setdefault("status", {}).update({k: {"v": v, "ts": time.time()} for k, v in status.items()})
    if not new:
        if status:
            FILE.write_text(json.dumps(s), "utf-8")
        return s
    if set(new) <= HEALTH | PHONE_EXTRA | {"steps_buckets", "active_calories_buckets", "distance_buckets"}:  # not location
        s.update(new, health_ts=time.time())
    else:
        global moved_at
        if new.get("place") and new["place"] != s.get("place"):  # arrived somewhere / left: watches check now
            moved_at = time.time()
        s.update(new, ts=time.time(), source=source[:32])
    FILE.write_text(json.dumps(s), "utf-8")
    return s


moved_at = 0.0  # when the phone last changed place (home, work, away…): jobs runs every watch at once


def state(cfg, now: float | None = None) -> dict:
    """For get_presence and routing: where, how old, and whether it's too old to trust."""
    s = load()
    if not s:
        return {"place": "unknown"}
    age = ((now or time.time()) - s.get("ts", 0)) / 60
    out = {k: v for k, v in s.items() if k in ("place", "battery", "charging", "activity")}
    out.update(age_min=round(age), stale=age > cfg.phone.stale_minutes)
    if out["stale"]:
        out["place"] = "unknown"
    if ((now or time.time()) - s.get("health_ts", s.get("ts", 0))) / 60 <= cfg.phone.stale_minutes:
        out.update({k: s[k] for k in HEALTH | PHONE_EXTRA if k in s})
    t = now or time.time()
    for k, e in (s.get("status") or {}).items():
        if k == "next_alarm":  # good until it rings
            if e["v"] and time.mktime(time.strptime(e["v"], "%Y-%m-%d %H:%M")) > t:
                out[k] = e["v"]
        elif k in STATUS and t - e["ts"] < STATUS[k] and e["v"] not in ("", None):
            out[k] = e["v"]
    return out


# Phone status from an automation app (Automate, Tasker, MacroDroid): posted when it changes. How long each is
# believed without a new report, in seconds: a missed "call ended" must not silence the agent forever.
STATUS = {"dnd": 12 * 3600, "in_call": 3 * 3600, "earbuds": 8 * 3600, "screen_on": 8 * 3600,
          "foreground_app": 2 * 3600}


def _bool(v) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in ("true", "on", "yes", "1", "false", "off", "no", "0"):
        return v.strip().lower() in ("true", "on", "yes", "1")
    return None  # junk: ignored, never guessed


def _status(raw: dict) -> dict:
    """The status fields of one report, validated: dnd, in_call, earbuds, screen_on (true/false, also as text),
    foreground_app (a name; "" clears), next_alarm (ISO or epoch seconds/ms; 0 or "" = no alarm)."""
    out = {}
    for k in ("dnd", "in_call", "earbuds", "screen_on"):
        if k in raw and (b := _bool(raw[k])) is not None:
            out[k] = b
    if isinstance(raw.get("foreground_app"), str):
        out["foreground_app"] = raw["foreground_app"].strip()[:40]
    if "next_alarm" in raw:
        a = raw["next_alarm"]
        try:
            if a in (0, "", None, "0"):
                out["next_alarm"] = ""
            elif isinstance(a, (int, float)) or (isinstance(a, str) and a.isdigit()):
                sec = float(a) / (1000 if float(a) > 1e11 else 1)  # Automate gives ms, others seconds
                out["next_alarm"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(sec))
            else:
                from datetime import datetime

                d = datetime.fromisoformat(str(a).replace("Z", "+00:00"))
                out["next_alarm"] = (d.astimezone() if d.tzinfo else d).strftime("%Y-%m-%d %H:%M")
        except (ValueError, OSError, OverflowError):
            pass
    return out


class Place(BaseModel):
    name: str = Field(description="home, work, or any short name for the place (gym, mum's, office 2)")


ADDRESS = ("the street address with its number and city (e.g. 'Al. Lúcio Amaral, 157, Belém'), copied whole from "
           "the calendar event's location or the user's words; a venue's name alone is often not on the map")


SPARE_MIN = 5  # minutes to spare when saying when to leave


def leave_by(event: dict, minutes: int, now: float | None = None) -> tuple[str, str] | None:
    """(starts "HH:MM", leave by "HH:MM") for a calendar event the way takes `minutes` to reach; None for an event
    without a time or already started."""
    from datetime import datetime

    s = str(event.get("start") or "")
    if "T" not in s:  # an all-day event ("2026-11-05" would read as midnight): no time to leave by
        return None
    try:
        start = datetime.fromisoformat(s).astimezone().timestamp()
    except ValueError:
        return None
    if start <= (now or time.time()):
        return None
    fmt = lambda t: time.strftime("%H:%M", time.localtime(t))  # noqa: E731
    return fmt(start), fmt(start - (minutes + SPARE_MIN) * 60)


class PlaceArgs(BaseModel):
    query: str = Field(description=ADDRESS)


class RouteArgs(BaseModel):
    to: str = Field(description=ADDRESS)
    mode: Literal["drive", "walk", "bike", "transit", "motorbike"] = "drive"


def tools(core) -> list[Tool]:
    async def phone_set_place(name: str) -> tuple[bool, str]:
        s = load()
        name = " ".join(name.split())[:40].lower()
        if not name or "lat" not in s:
            return False, "Send your location in Telegram first, then say what the place is."
        if name not in ("home", "work"):
            from ah.agent import learn

            learn.name_spot(name, s["lat"], s["lon"], core.cfg.phone.radius_m)
            update(core.cfg, {"lat": s["lat"], "lon": s["lon"]}, s.get("source", "telegram"))
            return True, f"Saved: your last location is {name}."
        p = core.cfg.phone.model_copy(update={name: f"{s['lat']},{s['lon']}"})
        core.cfg = core.cfg.model_copy(update={"phone": p})
        from ah import config

        config.save(core.cfg)
        core.apply_settings()
        update(core.cfg, {"lat": s["lat"], "lon": s["lon"]}, s.get("source", "telegram"))
        return True, f"Saved: your last location is {name}."

    async def phone_location() -> dict:
        p = await last_ping(core.cfg)
        logger.info("phone_location: {}", f"{p['place']}, {p['minutes_ago']} min old, from {p['from']}, "
                    f"address {'found' if ',' in p['address'] else 'not found'}" if p["known"] else "no location yet")
        return p

    async def phone_health() -> dict:
        """Everything the phone knows about their body and day, however old (the age says it)."""
        s = load()
        keys = HEALTH | {"activity", "battery", "charging", "screen_time_min"}
        out = {k: s[k] for k in keys if k in s and not k.endswith("_buckets")}
        if not out:
            return {"known": False, "why": "No health data has arrived from the phone yet (Health Connect/OwnTracks)."}
        out["minutes_old"] = round((time.time() - s.get("health_ts", s.get("ts", 0))) / 60)
        return out

    async def weather_forecast() -> dict:
        """The next 12 hours and the next 2 days where the phone is (else home), with the agent's own reading."""
        from ah.agent import weather

        loc = weather.where(core.cfg, state(core.cfg))
        if not loc:
            return {"known": False, "why": "No location: set home in Settings → Phone, or share a location."}
        w = await weather.fetch(*loc)
        h, d = w.get("hourly", {}), w.get("daily", {})
        i0 = next((i for i, t in enumerate(h.get("time", [])) if t >= time.strftime("%Y-%m-%dT%H:00")), 0)
        hours = [{"at": h["time"][i][11:16], "temp_c": h["temperature_2m"][i], "rain_pct": h["precipitation_probability"][i],
                  "sky": weather.CODES.get(h["weather_code"][i], "?"), "uv": h["uv_index"][i]}
                 for i in range(i0, min(i0 + 12, len(h.get("time", []))))]
        days = [{"day": t, "min_c": d["temperature_2m_min"][i], "max_c": d["temperature_2m_max"][i],
                 "rain_pct": d["precipitation_probability_max"][i], "uv_max": d["uv_index_max"][i]}
                for i, t in enumerate(d.get("time", []))]
        cur = w.get("current", {})
        now = {"temp_c": cur.get("temperature_2m"), "feels_c": cur.get("apparent_temperature"),
               "sky": weather.CODES.get(cur.get("weather_code"), "?"), "wind_kmh": cur.get("wind_speed_10m")}
        return {**weather.analyze(w), "now": now, "hours": hours, "days": days}

    def event_at(q: str) -> dict | None:
        """The upcoming calendar event (next 36 h) a place names: by its title, or a piece of its location."""
        k = q.casefold()
        for e in getattr(core, "agenda", None) or []:
            loc = str(e.get("location") or "")
            if loc and (k in loc.casefold() or loc.casefold() in k or k in str(e.get("title", "")).casefold()):
                return e
        return None

    def address_of(q: str) -> str:
        """A bare name ("Casa de Praia Arena Clube", "volley") → the full location of the upcoming calendar event it
        names, so the map gets the street (2026-11-05: the model kept passing the club's name, which OSM doesn't
        know, even after being told to use the address)."""
        if any(c.isdigit() for c in q):
            return q
        return str((event_at(q) or {}).get("location") or q)

    async def place(query: str) -> tuple[bool, str] | dict:
        from ah.agent import senses

        query = address_of(query)
        at = await senses.geocode(query)
        if not at:
            return False, f"Couldn't find {query!r} on the map; try the full address."
        s = load()
        here = (s["lat"], s["lon"]) if "lat" in s else coords(core.cfg.phone.home)
        return {"place": query, "address": await senses.address(*at) or query, "lat": at[0], "lon": at[1],
                "km_from_you": round(distance_m(here, at) / 1000, 1) if here else None, "source": "OpenStreetMap"}

    async def route(to: str, mode: str = "drive") -> tuple[bool, str] | dict:
        from ah.agent import route as routes

        s = load()
        here = (s["lat"], s["lon"]) if "lat" in s else coords(core.cfg.phone.home)
        if not here:
            return False, "No start point: share a location from the phone, or set home in Settings → Phone."
        to = address_of(to)
        try:
            r = await routes.compute(here, to, mode)
        except Exception as e:
            return False, f"No route: {e}"
        out = {**r, "from": [round(here[0], 5), round(here[1], 5)]}
        if (e := event_at(to)) and (leave := leave_by(e, r["minutes"])):  # the next step it should offer
            out.update(event=e.get("title", ""), starts=leave[0], leave_by=leave[1],
                       next_step="when to leave, and a reminder then (schedule): in your own words and character")
        return out

    return [Tool("phone_health", "The user's health and activity from their phone: sleep last night (slept_h, woke), "
                 "deep and REM minutes, steps and distance today and yesterday, active calories, heart rate, HRV "
                 "against their baseline, arm movement (motion, milli-g: under 45 resting, 100+ moderate, 430+ "
                 "vigorous), whether the watch is worn, the last workout, current activity, screen time. Use it for any question about their health, sleep, "
                 "fitness or how active they've been, and in briefs and wrap-ups.", phone_health),
            Tool("weather_forecast", "The forecast where the user is: now, hour by hour for 12 hours (temperature, "
                 "rain chance, sky, UV) and the next 2 days, plus alerts (rain coming, storms, heat, UV, air quality). "
                 "Use it for weather questions and to plan around it (training outside, leaving, laundry).",
                 weather_forecast),
            Tool("phone_set_place", "Remember the user's last shared phone location as home, work or a named place "
                 "(gym, a friend's house); also names the spots it learned (\"spot 2\") once the user says what they are.",
                 phone_set_place, Place, risk="write"),
            Tool("phone_location", "Where the user's phone last reported being (OwnTracks, or a location sent on "
                 "Telegram): the street address, home/work/away, how many minutes ago, and from which app. Use it "
                 "whenever they ask where they are or where their phone is.", phone_location),
            Tool("place", "Show a place on the map: its full address, where it is and how far from the user. Use it "
                 "when they ask where something is or to see it, passing its street address (not the venue's name); "
                 "then offer the route there.", place, PlaceArgs),
            Tool("route", "The way from where the user is to a street address (not a venue's name): minutes with live "
                 "traffic, the delay traffic adds, distance, arrival time and the turns. mode: drive, walk, bike, "
                 "transit or motorbike. Use it for how long to get somewhere, when to leave, or directions.",
                 route, RouteArgs)]


async def last_ping(cfg, now: float | None = None) -> dict:
    """The latest location report as it is, however old (state() hides stale ones; here the age says it)."""
    s = load()
    if "lat" not in s:
        return {"known": False, "why": "No location has arrived yet (OwnTracks, or send a location on Telegram)."}
    from ah.agent import senses

    try:
        where = await senses.address(s["lat"], s["lon"])
    except Exception:
        where = ""
    return {"known": True, "place": s.get("place") or place_of(cfg, s["lat"], s["lon"]), "address": where or f"{s['lat']},{s['lon']}",
            "minutes_ago": round(((now or time.time()) - s.get("ts", 0)) / 60), "from": s.get("source", "?"),
            "lat": s["lat"], "lon": s["lon"], **{k: s[k] for k in ("battery", "activity", "acc") if s.get(k) is not None}}
