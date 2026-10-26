"""Weather sense (senses.weather): the forecast where the phone is, from Open-Meteo (free, no key), read every 30
min by the context watcher. analyze() turns it into a one-line summary for the Now block and alerts for the
initiative loop: rain starting soon, storms, high UV, extreme heat or cold, a much colder tomorrow.

Privacy: only the location rounded to 2 decimals (~1 km) leaves the PC, to api.open-meteo.com.
"""
from __future__ import annotations

import time

URL = "https://api.open-meteo.com/v1/forecast"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
CODES = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog", 51: "light drizzle",
         53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain",
         63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow",
         75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers", 82: "violent showers",
         85: "snow showers", 86: "snow showers", 95: "thunderstorm", 96: "thunderstorm with hail",
         99: "thunderstorm with hail"}
WET = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
RAIN_PROB = 60  # an hour this likely to rain counts as rain


def where(cfg, ph: dict) -> tuple[float, float] | None:
    """The phone's last coordinates, else home: rounded to ~1 km before they leave the PC."""
    from ah.agent import phone

    if isinstance(ph.get("lat"), (int, float)) and isinstance(ph.get("lon"), (int, float)):
        return round(ph["lat"], 2), round(ph["lon"], 2)
    c = phone.coords(cfg.phone.home)
    return (round(c[0], 2), round(c[1], 2)) if c else None


async def fetch(lat: float, lon: float) -> dict:
    import aiohttp

    params = {"latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 2,
              "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,precipitation",
              "hourly": "precipitation_probability,weather_code,temperature_2m,uv_index",
              "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,uv_index_max"}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        async with s.get(URL, params=params) as r:
            r.raise_for_status()
            out = await r.json()
        async with s.get(AIR_URL, params={"latitude": lat, "longitude": lon, "current": "us_aqi,pm2_5"}) as r:
            out["air"] = await r.json() if r.status == 200 else {}  # air quality is a bonus, not a failure
    return out


def analyze(w: dict, now: float | None = None) -> dict:
    """{"summary": "20°C (feels 21), light showers, wind 22 km/h; today 16-23°C", "alerts": [...]} from
    Open-Meteo's answer (times are the location's local time)."""
    now = now or time.time()
    cur, hourly, daily = w.get("current", {}), w.get("hourly", {}), w.get("daily", {})
    stamp = time.strftime("%Y-%m-%dT%H:00", time.localtime(now))
    hours = hourly.get("time", [])
    i0 = hours.index(stamp) if stamp in hours else 0
    nxt = [(hours[i][11:16], (hourly.get("precipitation_probability") or [0] * len(hours))[i] or 0,
            (hourly.get("weather_code") or [0] * len(hours))[i], (hourly.get("uv_index") or [0] * len(hours))[i] or 0)
           for i in range(i0, min(i0 + 12, len(hours)))]
    code = cur.get("weather_code", 0)
    summary = (f"{round(cur.get('temperature_2m', 0))}°C (feels {round(cur.get('apparent_temperature', 0))}), "
               f"{CODES.get(code, 'unknown')}, wind {round(cur.get('wind_speed_10m', 0))} km/h")
    alerts = []
    if (hi := daily.get("temperature_2m_max")) and (lo := daily.get("temperature_2m_min")):
        summary += f"; today {round(lo[0])}-{round(hi[0])}°C"
        if len(hi) > 1 and hi[1] - hi[0] <= -6:
            alerts.append(f"much colder tomorrow (high {round(hi[1])}°C, today {round(hi[0])}°C)")
        if hi[0] >= 35:
            alerts.append(f"very hot today, up to {round(hi[0])}°C")
        if lo[0] <= 3:
            alerts.append(f"near freezing tonight, down to {round(lo[0])}°C")
    wet_now = code in WET or (cur.get("precipitation") or 0) > 0
    rain_at = next((t for t, p, c, _ in nxt[1:7] if p >= RAIN_PROB and c in WET), None)
    dry_at = next((t for t, p, c, _ in nxt[1:7] if p < 30 and c not in WET), None)
    if not wet_now and rain_at:
        pct = next(p for t, p, *_ in nxt if t == rain_at)
        alerts.append(f"rain likely from {rain_at} ({pct}%)")
    elif wet_now:
        summary += f"; dry from about {dry_at}" if dry_at else "; raining for the next hours"
    if storm := next((t for t, _, c, _ in nxt[:6] if c >= 95), None):
        alerts.append(f"thunderstorm expected around {storm}")
    uv = max((u for *_, u in nxt[:8]), default=0)
    if uv >= 8:
        alerts.append(f"very high UV ({round(uv)}) in the next hours")
    aqi = (w.get("air") or {}).get("current", {}).get("us_aqi")
    if isinstance(aqi, (int, float)):
        summary += f"; air quality {round(aqi)} (US AQI)"
        if aqi > 100:  # unhealthy for sensitive groups and worse
            alerts.append(f"poor air quality (AQI {round(aqi)}): not a day for a run outside")
    return {"summary": summary, "alerts": alerts, "ts": now}
