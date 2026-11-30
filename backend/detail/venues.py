"""Places around the event (from OpenStreetMap or marked by the planner) and how much they matter.

A place's weight depends on what it is and on the hours of the event: a row of
bars matters most in the evening, a school only on a weekday during the day.
"""

from __future__ import annotations

from datetime import datetime, timedelta

CATEGORY_LABELS = {
    "bar": "Bar / pub / nightclub",
    "alcohol_shop": "Liquor store",
    "venue": "Stadium / theatre / venue",
    "attraction": "Tourist attraction / landmark",
    "transit": "Train or bus station",
    "park": "Park",
    "school": "School / college",
    "market": "Market",
    "worship": "Place of worship",
    "food": "Restaurant / café",
    "hotel": "Hotel",
    "hospital": "Hospital (keep access clear)",
    "emergency": "Police / fire station",
    "hotspot": "Marked by planner",
}

# When each kind of place draws people: (hour, weekday) -> share of full weight.
PROFILES = {
    "bar": "night", "alcohol_shop": "retail", "venue": "evening", "attraction": "day", "transit": "always",
    "park": "day", "school": "school", "market": "day", "worship": "worship", "food": "always",
    "hotel": "always", "hospital": "always", "emergency": "always", "hotspot": "always",
}


def _profile_share(profile: str, hour: int, weekday: int) -> float:
    if profile == "night":
        return 1.0 if hour >= 17 or hour < 3 else 0.4
    if profile == "day":
        return 1.0 if 9 <= hour < 19 else 0.4
    if profile == "evening":
        return 1.0 if hour >= 16 else 0.5
    if profile == "retail":
        return 1.0 if 9 <= hour < 22 else 0.3
    if profile == "school":
        return 1.0 if weekday < 5 and 7 <= hour < 17 else 0.1
    if profile == "worship":
        return 1.0 if weekday >= 5 and 7 <= hour < 14 else 0.3
    return 1.0


def time_share(category: str, start: datetime, end: datetime) -> float:
    """Highest share over the event's hours (planning for the busiest hour)."""
    profile = PROFILES.get(category, "always")
    best, t = 0.0, start.replace(minute=0, second=0, microsecond=0)
    while t < end:
        best = max(best, _profile_share(profile, t.hour, t.weekday()))
        if best >= 1.0:
            break
        t += timedelta(hours=1)
    return best


def categorize(tags: dict) -> str | None:
    a, shop, tourism = tags.get("amenity"), tags.get("shop"), tags.get("tourism")
    leisure, historic = tags.get("leisure"), tags.get("historic")
    if a in ("bar", "pub", "nightclub", "biergarten"):
        return "bar"
    if shop == "alcohol":
        return "alcohol_shop"
    if a in ("theatre", "cinema", "events_venue", "arts_centre") or leisure in ("stadium", "sports_centre"):
        return "venue"
    if tourism in ("attraction", "museum", "viewpoint", "theme_park", "zoo", "gallery") or historic:
        return "attraction"
    if tags.get("railway") == "station" or tags.get("public_transport") == "station" or a == "bus_station":
        return "transit"
    if leisure == "park":
        return "park"
    if a in ("school", "college", "university"):
        return "school"
    if a == "marketplace":
        return "market"
    if a == "place_of_worship":
        return "worship"
    if a in ("restaurant", "fast_food", "cafe", "food_court"):
        return "food"
    if tourism in ("hotel", "motel"):
        return "hotel"
    if a == "hospital":
        return "hospital"
    if a in ("police", "fire_station"):
        return "emergency"
    return None


def base_weight(category: str, settings: dict, hotspot_weight: float | None = None) -> float:
    if category == "hotspot":
        return float(hotspot_weight or 0)
    return float(settings["venue_weights"].get(category, 0.0))


def falloff(d):
    """Influence of a place on nearby ground: full within 40 m, none past 120 m."""
    import numpy as np
    return np.clip((120.0 - d) / 80.0, 0.0, 1.0)
