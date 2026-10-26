"""Weather sense: Open-Meteo's answer → a summary and the alerts worth bringing up; the location sent is rounded."""
import time

from ah.agent import weather
from ah.config import Config


def forecast(codes, probs, hi=(23, 16), lo=(16, 12), uv=None, cur_code=2):
    day = time.strftime("%Y-%m-%d")
    hours = [f"{day}T{h:02d}:00" for h in range(24)]
    return {"current": {"temperature_2m": 20.4, "apparent_temperature": 21.0, "weather_code": cur_code,
                        "wind_speed_10m": 12, "precipitation": 0},
            "hourly": {"time": hours, "precipitation_probability": probs, "weather_code": codes,
                       "uv_index": uv or [0] * 24},
            "daily": {"temperature_2m_max": list(hi), "temperature_2m_min": list(lo)}}


def at(hour):
    return time.mktime(time.localtime()[:3] + (hour, 10, 0, 0, 0, -1))


def test_rain_coming_and_colder_tomorrow():
    codes, probs = [2] * 24, [10] * 24
    codes[16], probs[16] = 63, 80  # rain at 16:00
    out = weather.analyze(forecast(codes, probs), at(14))
    assert out["summary"] == "20°C (feels 21), partly cloudy, wind 12 km/h; today 16-23°C"
    assert out["alerts"] == ["much colder tomorrow (high 16°C, today 23°C)", "rain likely from 16:00 (80%)"]


def test_raining_now_says_when_it_stops_and_storm_uv_alerts():
    codes, probs, uv = [61] * 24, [90] * 24, [0] * 24
    codes[17], probs[17] = 3, 10  # dry from 17:00
    codes[15] = 95  # a storm at 15:00
    uv[13] = 9
    out = weather.analyze(forecast(codes, probs, hi=(25, 24), uv=uv, cur_code=61), at(12))
    assert "dry from about 17:00" in out["summary"]
    assert out["alerts"] == ["thunderstorm expected around 15:00", "very high UV (9) in the next hours"]


def test_location_is_rounded_before_it_leaves():
    cfg = Config()
    assert weather.where(cfg, {"lat": -23.556789, "lon": -46.639876}) == (-23.56, -46.64)
    cfg.phone.home = "-22.90612,-43.17286"
    assert weather.where(cfg, {}) == (-22.91, -43.17)
    assert weather.where(Config(), {}) is None
