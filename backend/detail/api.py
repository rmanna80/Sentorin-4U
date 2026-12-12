"""Routes used by the planner screens."""

from __future__ import annotations

import math
import statistics
from datetime import date
from typing import Literal

import re

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from shapely.geometry import shape
from shapely.ops import unary_union

from . import calendar_factors, exports, library, muster, notes, osm, weather
from .config import DEFAULT_SETTINGS, merged_settings
from .db import now_iso
from .engine import PlanError, compute, event_times

router = APIRouter(prefix="/api")

EVENT_TYPES = list(DEFAULT_SETTINGS["event_type_factors"])
MAX_SPAN_M = 10_000


class PostNote(BaseModel):
    """Instructions for the officers at one post; see notes.py for how it finds its post."""
    key: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    post_id: str = Field(min_length=1, max_length=80)
    type: str = Field(max_length=20)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    name: str = Field(default="", max_length=80)
    text: str = Field(min_length=1, max_length=500)


class ComputeIn(BaseModel):
    features: dict
    event: dict
    excluded_venues: list[str] = Field(default_factory=list, max_length=2000)
    post_notes: list[PostNote] = Field(default_factory=list, max_length=500)


class PlanIn(ComputeIn):
    name: str = Field(min_length=1, max_length=120)
    result: dict | None = None


class ApproveIn(BaseModel):
    approved_by: str = Field(min_length=2, max_length=80)


class AfterActionIn(BaseModel):
    actual_attendance: int | None = Field(default=None, ge=0, le=5_000_000)
    officers_used: int | None = Field(default=None, ge=0, le=5000)
    incidents: int | None = Field(default=None, ge=0, le=100_000)
    staffing: Literal["too_few", "about_right", "too_many"]
    notes: str = Field(default="", max_length=2000)


def _state(request: Request):
    return request.app.state.env, request.app.state.store


def _settings(request: Request) -> dict:
    return merged_settings(request.app.state.store.get_settings())


def _geoms(features: dict) -> list:
    out = []
    for f in (features or {}).get("features") or []:
        if f.get("geometry") and (f.get("properties") or {}).get("kind") in ("area", "route", "post", "hotspot"):
            try:
                out.append(shape(f["geometry"]))
            except (ValueError, TypeError, KeyError):
                raise HTTPException(400, "A drawn shape could not be read. Remove it and draw it again.")
    return out


def _bbox(features: dict, buffer_m: float) -> tuple[float, float, float, float]:
    geoms = _geoms(features)
    if not geoms:
        raise HTTPException(400, "Draw an event area or a parade route first.")
    w, s, e, n = unary_union(geoms).bounds
    lat = (s + n) / 2
    dlat = buffer_m / 110_574.0
    dlng = buffer_m / (111_320.0 * max(0.2, math.cos(math.radians(lat))))
    span_ns = (n - s) * 110_574.0
    span_ew = (e - w) * 111_320.0 * math.cos(math.radians(lat))
    if max(span_ns, span_ew) > MAX_SPAN_M:
        raise HTTPException(400, "The drawing spans more than 10 km. Plan large events as several plans.")
    return (s - dlat, w - dlng, n + dlat, e + dlng)


def _center(features: dict) -> dict | None:
    geoms = _geoms(features)
    if not geoms:
        return None
    c = unary_union(geoms).centroid
    return {"lat": round(c.y, 6), "lng": round(c.x, 6)}


def _context(request: Request, features: dict, settings: dict) -> tuple[dict | None, str | None]:
    """Map data for the drawing, with the department's own places and corrections laid over it."""
    env, store = _state(request)
    b = _bbox(features, settings["venue_buffer_m"] + 150)
    rows = store.list_places(b)
    try:
        ctx = osm.fetch_context(env, store, b)
        ctx["available"] = True
        ctx["venues"] = library.apply(ctx["venues"], rows)
        return ctx, None
    except osm.MapDataError as exc:
        if rows:   # no roads, but the department's places still count
            return {"venues": library.apply([], rows), "roads": [], "available": False,
                    "source": "department places only"}, str(exc)
        return None, str(exc)


def run_compute(request: Request, body: ComputeIn, *, solver: bool = True) -> dict:
    env, _ = _state(request)
    settings = _settings(request)
    ctx, map_error = _context(request, body.features, settings)
    try:
        result = compute(body.features, body.event, settings, ctx, excluded_venues=body.excluded_venues,
                         use_solver=solver, solver_seconds=env.solver_seconds)
    except PlanError as exc:
        raise HTTPException(400, str(exc))
    if map_error:
        result["warnings"].insert(0, map_error)
    notes.attach(result, [n.model_dump() for n in body.post_notes])
    result["computed_at"] = now_iso()
    return result


# ------------------------------------------------------------------ lookups
@router.get("/health")
def health():
    return {"ok": True}


@router.get("/meta")
def meta(request: Request):
    from .venues import CATEGORY_LABELS
    env, _ = _state(request)
    s = _settings(request)
    return {"product": "Sentorin Detail", "version": request.app.version, "agency_name": s["agency_name"],
            "agency_code": s["agency_code"], "timezone": s["timezone"], "event_types": EVENT_TYPES,
            "muster": {"pull_enabled": bool(env.muster_api_key),
                       "webhook_enabled": bool(env.muster_webhook_url and env.muster_webhook_secret)},
            "map_data": "fixture" if env.osm_fixture else "openstreetmap", "nominatim_url": env.nominatim_url,
            "place_kinds": [{"value": k, "label": CATEGORY_LABELS[k]} for k in library.KINDS]}


@router.get("/geocode")
def geocode(request: Request, q: str = Query(min_length=2, max_length=200)):
    env, store = _state(request)
    try:
        return {"results": osm.geocode(env, store, q)}
    except osm.MapDataError as exc:
        raise HTTPException(502, str(exc))


def _places_out(ctx: dict, rows: list[dict]) -> dict:
    from .venues import CATEGORY_LABELS
    venues = library.apply(ctx["venues"], rows)
    return {"source": ctx.get("source"), "roads": len(ctx["roads"]),
            "venues": [{**{k: v[k] for k in ("id", "name", "category", "lat", "lng", "source")},
                        "label": CATEGORY_LABELS[v["category"]], "note": v.get("note", ""),
                        "library_id": v.get("library_id"), "replaces": v.get("replaces")} for v in venues],
            "closed": [{"library_id": r["id"], "name": r["name"], "replaces": r["replaces"]}
                       for r in library.closed(rows)]}


@router.post("/places")
def places(request: Request, body: ComputeIn):
    """Places near the drawing, before calculating, so the planner can switch any off.

    If the server cannot reach the map data service, the answer (502) carries the query and
    box so the browser can fetch the data itself and hand it back to /api/places/import.
    """
    env, store = _state(request)
    b = _bbox(body.features, _settings(request)["venue_buffer_m"] + 150)
    try:
        return _places_out(osm.fetch_context(env, store, b), store.list_places(b))
    except osm.MapDataError as exc:
        raise HTTPException(502, {"message": str(exc), "query": exc.query, "bbox": list(exc.bbox or b),
                                  "overpass_url": env.overpass_url})


class ImportIn(BaseModel):
    bbox: list[float] = Field(min_length=4, max_length=4)
    elements: list = Field(max_length=osm.MAX_IMPORT_ELEMENTS)


@router.post("/places/import")
def import_places(request: Request, body: ImportIn):
    """Map data the browser fetched from Overpass, cached so calculations use it."""
    _, store = _state(request)
    s, w, n, e = body.bbox
    if not (-90 <= s < n <= 90 and -180 <= w < e <= 180) or (n - s) > 0.2 or (e - w) > 0.3:
        raise HTTPException(400, "Map box is not usable.")
    try:
        return _places_out(osm.import_elements(store, (s, w, n, e), body.elements), store.list_places((s, w, n, e)))
    except osm.MapDataError as exc:
        raise HTTPException(400, str(exc))


# ------------------------------------------------------------------ the department's places
class PlaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    category: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    note: str = Field(default="", max_length=300)
    replaces: str | None = Field(default=None, max_length=60, pattern=r"^(node|way|relation)/\d+$")


def _check_place(body: PlaceIn) -> dict:
    if body.category not in library.KINDS + [library.CLOSED]:
        raise HTTPException(400, f"Kind must be one of: {', '.join(library.KINDS)} or closed.")
    if body.category == library.CLOSED and not body.replaces:
        raise HTTPException(400, "Only a place from the map can be marked closed; delete your own place instead.")
    return {**body.model_dump(), "name": body.name.strip(), "note": body.note.strip()}


@router.get("/library/places")
def list_library(request: Request):
    from .venues import CATEGORY_LABELS
    rows = request.app.state.store.list_places()
    return {"places": [{**r, "label": CATEGORY_LABELS.get(r["category"], "Closed")} for r in rows],
            "kinds": [{"value": k, "label": CATEGORY_LABELS[k]} for k in library.KINDS]}


@router.post("/library/places")
def add_place(request: Request, body: PlaceIn):
    return request.app.state.store.save_place(_check_place(body))


@router.put("/library/places/{place_id}")
def update_place(request: Request, place_id: str, body: PlaceIn):
    store = request.app.state.store
    current = store.get_place(place_id)
    if not current:
        raise HTTPException(404, "Place not found")
    fields = _check_place(body)
    if fields.get("replaces") != current.get("replaces"):
        raise HTTPException(400, "A correction stays tied to the map place it corrects.")
    return store.save_place(fields, place_id)


@router.delete("/library/places/{place_id}")
def delete_place(request: Request, place_id: str):
    store = request.app.state.store
    if not store.get_place(place_id):
        raise HTTPException(404, "Place not found")
    store.delete_place(place_id)
    return {"deleted": place_id}


@router.get("/weather")
def get_weather(request: Request, lat: float, lng: float, date_: str = Query(alias="date"),
                start_time: str = "12:00", end_time: str = "18:00"):
    env, _ = _state(request)
    settings = _settings(request)
    try:
        t = event_times({"date": date_, "start_time": start_time, "end_time": end_time}, settings)
        return weather.forecast(env, lat, lng, t["start"], t["end"])
    except PlanError as exc:
        raise HTTPException(400, str(exc))
    except weather.WeatherError as exc:
        raise HTTPException(502, str(exc))


@router.get("/day")
def day(request: Request, date_: str = Query(alias="date")):
    try:
        d = date.fromisoformat(date_)
    except ValueError:
        raise HTTPException(400, "Use a date like 2027-07-04.")
    return {**calendar_factors.describe(d), "factors": calendar_factors.day_factor(d, _settings(request))}


@router.post("/compute")
def compute_route(request: Request, body: ComputeIn):
    return run_compute(request, body)


# ------------------------------------------------------------------ settings
NUMERIC_LIMITS = {"attendees_per_officer": (10, 100_000), "foot_post_radius_m": (10, 1000),
                  "coverage_target": (0.5, 1.0), "supervisor_span": (1, 50), "multiplier_cap": (1, 10),
                  "barricades_per_closure": (0, 20), "minimum_billable_hours": (0, 12)}
CHOICES = {"block_vehicles_at": ("none", "major", "route", "all")}
LONG_TEXT = {"radio_channels": 300}


@router.get("/settings")
def get_settings(request: Request):
    return {"settings": _settings(request), "defaults": DEFAULT_SETTINGS}


@router.put("/settings")
def put_settings(request: Request, body: dict):
    _, store = _state(request)
    clean = {}
    for k, v in body.items():
        if k not in DEFAULT_SETTINGS:
            continue
        d = DEFAULT_SETTINGS[k]
        if isinstance(d, bool) or isinstance(d, str):
            if not isinstance(v, type(d)):
                raise HTTPException(400, f"{k}: wrong type")
            if isinstance(v, str) and len(v) > LONG_TEXT.get(k, 120):
                raise HTTPException(400, f"{k}: too long")
            if k in CHOICES and v not in CHOICES[k]:
                raise HTTPException(400, f"{k}: one of {', '.join(CHOICES[k])}")
        elif isinstance(d, (int, float)):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise HTTPException(400, f"{k}: must be a number of 0 or more")
            lo, hi = NUMERIC_LIMITS.get(k, (0, 1_000_000))
            if not lo <= v <= hi:
                raise HTTPException(400, f"{k}: must be between {lo} and {hi}")
        elif isinstance(d, dict):
            if not isinstance(v, dict):
                raise HTTPException(400, f"{k}: wrong type")
            v = {kk: vv for kk, vv in v.items() if kk in d and type(vv) in (int, float, str)
                 and (not isinstance(vv, str) or len(vv) <= 80)}
        elif isinstance(d, list):
            if not isinstance(v, list) or len(v) > 200:
                raise HTTPException(400, f"{k}: wrong type")
            v = [{"date": str(x.get("date", ""))[:10], "name": str(x.get("name", ""))[:80],
                  "factor": float(x.get("factor", 1))} for x in v if isinstance(x, dict) and x.get("date")]
        clean[k] = v
    for k, lo, hi in (("station_lat", -90, 90), ("station_lng", -180, 180)):
        if k in body:
            v = body[k]
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi):
                raise HTTPException(400, f"{k}: must be empty or between {lo} and {hi}")
            clean[k] = v
    if "agency_code" in clean and clean["agency_code"] and not all(c.isalnum() or c == "-" for c in clean["agency_code"]):
        raise HTTPException(400, "agency_code: letters, digits and hyphens only (as in Muster)")
    if "timezone" in clean:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(clean["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(400, "timezone: use a name like America/New_York")
    store.put_settings({**store.get_settings(), **clean})
    return {"settings": _settings(request)}


KEEP_ON_RESET = ("agency_name", "agency_code", "timezone", "station_name", "station_lat", "station_lng",
                 "rank_titles", "custom_dates")


@router.delete("/settings")
def reset_settings(request: Request):
    """Back to the default numbers; the agency, station, rank titles and department dates stay."""
    _, store = _state(request)
    store.put_settings({k: v for k, v in store.get_settings().items() if k in KEEP_ON_RESET})
    return {"settings": _settings(request)}


@router.get("/calibration")
def calibration(request: Request):
    """What past events say about the defaults. Suggestions only; nothing changes by itself."""
    _, store = _state(request)
    rows = store.after_actions()
    right = [r for r in rows if r.get("staffing") == "about_right" and r.get("actual_attendance")
             and r.get("officers_used")]
    out = {"events": len(rows), "about_right": len(right),
           "too_few": sum(1 for r in rows if r.get("staffing") == "too_few"),
           "too_many": sum(1 for r in rows if r.get("staffing") == "too_many"), "suggestions": []}
    if len(right) >= 3:
        ratio = statistics.median(r["actual_attendance"] / r["officers_used"] for r in right)
        out["observed_attendees_per_officer"] = round(ratio)
        out["suggestions"].append(
            f"Events rated 'about right' ran at a median of 1 officer per {ratio:,.0f} attendees "
            f"(current setting: 1 per {_settings(request)['attendees_per_officer']}).")
        gaps = [r["officers_used"] - r["planned"] for r in right if r.get("planned")]
        if gaps:
            g = statistics.median(gaps)
            if abs(g) >= 1:
                out["suggestions"].append(
                    f"Those events used a median of {abs(g):.0f} {'more' if g > 0 else 'fewer'} people than planned.")
    elif rows:
        out["suggestions"].append("Record at least 3 events rated 'about right' (with attendance and officers "
                                  "used) to get suggestions.")
    if out["too_few"] > out["too_many"] and out["too_few"] >= 2:
        out["suggestions"].append(f"{out['too_few']} events were rated short-staffed: consider lowering "
                                  "attendees per officer or the foot-post reach.")
    return out


# ------------------------------------------------------------------ plans
def _plan_or_404(store, plan_id: str) -> dict:
    p = store.get_plan(plan_id)
    if not p:
        raise HTTPException(404, "Plan not found")
    return p


def _data(body: ComputeIn) -> dict:
    return {"features": body.features, "event": body.event, "excluded_venues": body.excluded_venues,
            "post_notes": [n.model_dump() for n in body.post_notes]}


@router.get("/plans")
def list_plans(request: Request):
    return {"plans": request.app.state.store.list_plans()}


@router.post("/plans")
def create_plan(request: Request, body: PlanIn):
    _, store = _state(request)
    return store.create_plan(body.name.strip(), _data(body), body.result)


@router.get("/plans/{plan_id}")
def get_plan(request: Request, plan_id: str):
    _, store = _state(request)
    p = _plan_or_404(store, plan_id)
    p["deliveries"] = store.deliveries(plan_id, 5)
    return p


@router.put("/plans/{plan_id}")
def update_plan(request: Request, plan_id: str, body: PlanIn):
    _, store = _state(request)
    p = _plan_or_404(store, plan_id)
    status = p["status"]
    changed = _data(body) != p["data"]
    if status == "approved" and changed:
        status = "changed"   # Muster keeps seeing the approved version until it is approved again
    return store.update_plan(plan_id, name=body.name.strip(), data=_data(body), result=body.result, status=status)


@router.delete("/plans/{plan_id}")
def delete_plan(request: Request, plan_id: str):
    _, store = _state(request)
    p = _plan_or_404(store, plan_id)
    if p["approved_payload"] and p["status"] in ("approved", "changed"):
        raise HTTPException(409, "This plan was sent to Muster. Cancel it first, so Muster releases the shifts.")
    store.delete_plan(plan_id)
    return {"deleted": plan_id}


@router.post("/plans/{plan_id}/copy")
def copy_plan(request: Request, plan_id: str):
    """A new draft from an earlier plan: same drawing, places and settings, ready for a new date."""
    _, store = _state(request)
    p = _plan_or_404(store, plan_id)
    return store.create_plan(f"{p['name']} (copy)"[:120], p["data"], None)


@router.post("/plans/{plan_id}/approve")
def approve(request: Request, plan_id: str, body: ApproveIn):
    env, store = _state(request)
    p = _plan_or_404(store, plan_id)
    if p["status"] == "cancelled":
        raise HTTPException(409, "A cancelled plan cannot be approved. Copy it into a new plan.")
    data = p["data"]
    result = run_compute(request, ComputeIn(**data))
    settings = _settings(request)
    p = store.update_plan(plan_id, result=result, status="approved", revision=p["revision"] + 1,
                          approved_by=body.approved_by.strip(), approved_at=now_iso())
    payload = muster.build_request(p, result, settings, env, status="approved", center=_center(data["features"]))
    p = store.update_plan(plan_id, approved_payload=payload)
    delivery = muster.deliver(env, store, plan_id, "staffing_request.approved", payload)
    return {**p, "delivery": delivery}


@router.post("/plans/{plan_id}/cancel")
def cancel(request: Request, plan_id: str):
    env, store = _state(request)
    p = _plan_or_404(store, plan_id)
    payload = p["approved_payload"]
    if payload:
        payload = {**payload, "status": "cancelled", "generated_at": now_iso()}
    p = store.update_plan(plan_id, status="cancelled", approved_payload=payload)
    delivery = muster.deliver(env, store, plan_id, "staffing_request.cancelled", payload) if payload else None
    return {**p, "delivery": delivery}


@router.post("/plans/{plan_id}/resend")
def resend(request: Request, plan_id: str):
    env, store = _state(request)
    p = _plan_or_404(store, plan_id)
    if not p["approved_payload"]:
        raise HTTPException(409, "Approve the plan first.")
    if not (env.muster_webhook_url and env.muster_webhook_secret):
        raise HTTPException(409, "No Muster webhook is configured; Muster pulls approved plans instead.")
    event = "staffing_request.cancelled" if p["status"] == "cancelled" else "staffing_request.approved"
    return {"delivery": muster.deliver(env, store, plan_id, event, p["approved_payload"])}


@router.get("/plans/{plan_id}/staffing-request")
def preview_request(request: Request, plan_id: str):
    """What Muster receives: the approved version, or a preview of the current draft."""
    env, store = _state(request)
    p = _plan_or_404(store, plan_id)
    if p["approved_payload"] and p["status"] in ("approved", "cancelled"):
        return p["approved_payload"]
    if not p["result"]:
        raise HTTPException(409, "Calculate the plan first.")
    return muster.build_request(p, p["result"], _settings(request), env, status="draft_preview",
                                center=_center(p["data"]["features"]))


EXPORTS = {"kml": ("application/vnd.google-earth.kml+xml", "kml"), "geojson": ("application/geo+json", "geojson"),
           "csv": ("text/csv; charset=utf-8", "csv")}


@router.get("/plans/{plan_id}/export")
def export_plan(request: Request, plan_id: str, format: Literal["kml", "geojson", "csv"] = "kml",
                public: bool = False):
    """The plan for other tools: KML for Google Earth, ArcGIS Field Maps or TAK; GeoJSON; assignments
    as CSV. public=true leaves out officer posts and notes (route, areas and road closures only)."""
    _, store = _state(request)
    p = _plan_or_404(store, plan_id)
    if not p["result"]:
        raise HTTPException(409, "Calculate and save the plan first.")
    if format == "kml":
        body = exports.to_kml(p, public)
    elif format == "geojson":
        import json
        body = json.dumps(exports.to_geojson(p, public), indent=1)
    else:
        if public:
            raise HTTPException(400, "The assignment list is not public; use KML or GeoJSON for a closure map.")
        body = exports.to_csv(p)
    media, ext = EXPORTS[format]
    slug = re.sub(r"[^A-Za-z0-9]+", "-", p["name"]).strip("-")[:60] or "plan"
    name = f"{slug}{'-road-closures' if public else ''}.{ext}"
    return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/plans/{plan_id}/after-action")
def after_action(request: Request, plan_id: str, body: AfterActionIn):
    _, store = _state(request)
    p = _plan_or_404(store, plan_id)
    planned = ((p["result"] or {}).get("summary") or {}).get("on_duty")
    record = {**body.model_dump(), "planned": planned, "recorded_at": now_iso()}
    return store.update_plan(plan_id, after_action=record)


@router.get("/integration/status")
def integration_status(request: Request):
    env, store = _state(request)
    return {"pull_enabled": bool(env.muster_api_key),
            "webhook_enabled": bool(env.muster_webhook_url and env.muster_webhook_secret),
            "webhook_url": env.muster_webhook_url, "recent_deliveries": store.deliveries(limit=10)}
