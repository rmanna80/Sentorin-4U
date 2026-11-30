"""OpenStreetMap: places and roads around the event (Overpass) and address search (Nominatim).

Results are cached in the database so a plan reopened tomorrow does not ask
the public servers again, and so the planner keeps working if they are slow.
Production use should point DETAIL_OVERPASS_URL / DETAIL_NOMINATIM_URL at a
paid or self-hosted instance (the public ones have fair-use limits).
"""

from __future__ import annotations

import json
import threading
import time

import httpx

from . import net
from .config import Env
from .db import Store
from .venues import categorize

CACHE_SECONDS = 3 * 24 * 3600

QUERY = """[out:json][timeout:40];
(
  nwr["amenity"~"^(bar|pub|nightclub|biergarten|restaurant|fast_food|cafe|food_court|theatre|cinema|events_venue|arts_centre|bus_station|school|college|university|place_of_worship|marketplace|hospital|police|fire_station)$"]({b});
  nwr["shop"="alcohol"]({b});
  nwr["tourism"~"^(attraction|museum|viewpoint|theme_park|zoo|gallery|hotel|motel)$"]({b});
  nwr["leisure"~"^(stadium|park|sports_centre)$"]({b});
  nwr["railway"="station"]({b});
  nwr["public_transport"="station"]({b});
  nwr["historic"~"^(monument|memorial|castle|landmark|building)$"]({b});
);
out center tags;
way["highway"~"^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street|motorway_link|trunk_link|primary_link|secondary_link|tertiary_link)$"]({b});
out geom tags;
"""

MAJOR = {"motorway", "trunk", "primary", "secondary", "motorway_link", "trunk_link", "primary_link",
         "secondary_link"}

_nominatim_lock = threading.Lock()
_nominatim_last = 0.0


class MapDataError(RuntimeError):
    """A map-data request failed. `query` and `bbox` let the browser fetch the same data itself."""

    def __init__(self, message: str, query: str | None = None, bbox: tuple | None = None):
        super().__init__(message)
        self.query, self.bbox = query, bbox


def _headers(env: Env) -> dict:
    return {"User-Agent": net.user_agent(env.contact_email)}


def overpass_query(b: tuple[float, float, float, float]) -> str:
    return QUERY.replace("{b}", f"{b[0]:.5f},{b[1]:.5f},{b[2]:.5f},{b[3]:.5f}")


MAX_IMPORT_ELEMENTS = 60_000


def import_elements(store: Store, b: tuple[float, float, float, float], elements: list) -> dict:
    """Cache map data the browser fetched from Overpass, under the same key the server would use."""
    if not isinstance(elements, list) or len(elements) > MAX_IMPORT_ELEMENTS:
        raise MapDataError("Map data from the browser was not usable.")
    data = parse([e for e in elements if isinstance(e, dict) and "id" in e and "type" in e])
    store.cache_put(bbox_key(b), data)
    data["source"] = "openstreetmap (via browser)"
    return data


def bbox_key(b: tuple[float, float, float, float]) -> str:
    s, w, n, e = b
    return f"osm:{s:.3f},{w:.3f},{n:.3f},{e:.3f}"


def parse(elements: list[dict]) -> dict:
    venues, roads, seen = [], [], set()
    for el in elements:
        tags = el.get("tags") or {}
        if el.get("type") == "way" and "geometry" in el and "highway" in tags:
            coords = [(p["lon"], p["lat"]) for p in el["geometry"] if p]
            if len(coords) >= 2:
                roads.append({"id": f"way/{el['id']}", "name": tags.get("name") or tags.get("ref") or "",
                              "highway": tags["highway"], "major": tags["highway"] in MAJOR, "coords": coords})
            continue
        cat = categorize(tags)
        if not cat:
            continue
        lat = el.get("lat", (el.get("center") or {}).get("lat"))
        lon = el.get("lon", (el.get("center") or {}).get("lon"))
        if lat is None or lon is None:
            continue
        vid = f"{el['type']}/{el['id']}"
        if vid in seen:
            continue
        seen.add(vid)
        venues.append({"id": vid, "name": tags.get("name") or "", "category": cat, "lat": lat, "lng": lon,
                       "opening_hours": tags.get("opening_hours") or ""})
    return {"venues": venues, "roads": roads}


def _in_bbox(lat, lng, b) -> bool:
    s, w, n, e = b
    return s <= lat <= n and w <= lng <= e


def fetch_context(env: Env, store: Store, b: tuple[float, float, float, float]) -> dict:
    """Places and roads inside bbox (south, west, north, east)."""
    if env.osm_fixture:
        data = parse(json.loads(env.osm_fixture.read_text())["elements"])
        data["venues"] = [v for v in data["venues"] if _in_bbox(v["lat"], v["lng"], b)]
        data["roads"] = [r for r in data["roads"] if any(_in_bbox(la, lo, b) for lo, la in r["coords"])]
        data["source"] = "fixture"
        return data
    key = bbox_key(b)
    cached = store.cache_get(key, CACHE_SECONDS)
    if cached is not None:
        cached["source"] = "cache"
        return cached
    q = overpass_query(b)
    try:
        with net.client(timeout=60) as c:
            r = c.post(env.overpass_url, data={"data": q}, headers=_headers(env))
            r.raise_for_status()
            data = parse(r.json().get("elements", []))
    except (httpx.HTTPError, ValueError) as exc:
        why = net.reason(exc)
        net.log.warning("Overpass request failed: %s", why)
        raise MapDataError(f"The map data service could not be reached from the server: {why}.",
                           query=q, bbox=b) from exc
    store.cache_put(key, data)
    data["source"] = "openstreetmap"
    return data


def geocode(env: Env, store: Store, q: str) -> list[dict]:
    global _nominatim_last
    q = q.strip()[:200]
    if not q:
        return []
    key = f"geo:{q.lower()}"
    cached = store.cache_get(key, 30 * 24 * 3600)
    if cached is not None:
        return cached["results"]
    with _nominatim_lock:  # public Nominatim allows one request per second
        wait = 1.05 - (time.monotonic() - _nominatim_last)
        if wait > 0:
            time.sleep(wait)
        try:
            with net.client(timeout=20) as c:
                r = c.get(f"{env.nominatim_url}/search", params={"q": q, "format": "jsonv2", "limit": 5},
                          headers=_headers(env))
                r.raise_for_status()
                rows = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            why = net.reason(exc)
            net.log.warning("Nominatim request failed: %s", why)
            raise MapDataError(f"Address search could not be reached from the server: {why}.") from exc
        finally:
            _nominatim_last = time.monotonic()
    results = [{"label": row.get("display_name", ""), "lat": float(row["lat"]), "lng": float(row["lon"]),
                "bbox": [float(x) for x in row.get("boundingbox", [])]} for row in rows if "lat" in row]
    store.cache_put(key, {"results": results})
    return results
