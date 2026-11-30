"""Forecast for the event window from the National Weather Service (US only, about 7 days ahead)."""

from __future__ import annotations

from datetime import datetime

import httpx

from . import net
from .config import Env


class WeatherError(RuntimeError):
    pass


def forecast(env: Env, lat: float, lng: float, start: datetime, end: datetime) -> dict:
    headers = {"User-Agent": net.user_agent(env.contact_email), "Accept": "application/geo+json"}
    try:
        with net.client(timeout=20, headers=headers) as c:
            pts = c.get(f"https://api.weather.gov/points/{lat:.4f},{lng:.4f}")
            pts.raise_for_status()
            hourly_url = pts.json()["properties"]["forecastHourly"]
            periods = c.get(hourly_url).json()["properties"]["periods"]
            alerts = c.get("https://api.weather.gov/alerts/active", params={"point": f"{lat:.4f},{lng:.4f}"})
            alert_features = alerts.json().get("features", []) if alerts.status_code == 200 else []
    except httpx.HTTPError as exc:
        why = net.reason(exc)
        net.log.warning("Weather request failed: %s", why)
        raise WeatherError(f"The weather service could not be reached from the server: {why}. "
                           "Set the weather by hand.") from exc
    except (KeyError, ValueError) as exc:
        raise WeatherError("Forecast not available for this place (the National Weather Service covers the US).") from exc

    hits = []
    for p in periods:
        ps, pe = datetime.fromisoformat(p["startTime"]), datetime.fromisoformat(p["endTime"])
        if pe > start and ps < end:
            hits.append(p)
    if not hits:
        raise WeatherError("The event is past the forecast range (about 7 days). Set the weather by hand.")

    def temp_f(p):
        t = p.get("temperature")
        return t * 9 / 5 + 32 if p.get("temperatureUnit") == "C" else t

    max_t = max(temp_f(p) for p in hits)
    min_t = min(temp_f(p) for p in hits)
    rain = max(((p.get("probabilityOfPrecipitation") or {}).get("value") or 0) for p in hits)
    text = "; ".join(dict.fromkeys(p.get("shortForecast", "") for p in hits))
    severe_alerts = [a["properties"].get("event", "") for a in alert_features
                     if a.get("properties", {}).get("severity") in ("Severe", "Extreme")]
    if severe_alerts or ("thunderstorm" in text.lower() and rain >= 50):
        category = "severe"
    elif max_t >= 90:
        category = "hot"
    elif rain >= 60:
        category = "rain"
    elif max_t <= 32:
        category = "cold"
    else:
        category = "normal"
    return {"category": category, "max_temp_f": round(max_t), "min_temp_f": round(min_t),
            "precip_chance": rain, "summary": text, "alerts": severe_alerts}
