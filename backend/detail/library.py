"""The department's place library, laid over OpenStreetMap.

OpenStreetMap is only as complete as its volunteers. A planner who knows a bar
that is missing, a restaurant that is really a bar at night, or a place that has
closed fixes it once here, and every plan after that sees the fix.
"""

from __future__ import annotations

from .venues import CATEGORY_LABELS

KINDS = [k for k in CATEGORY_LABELS if k != "hotspot"]      # what a department place can be
CLOSED = "closed"                                           # a correction that hides a map place
PREFIX = "dept/"


def as_venue(row: dict) -> dict:
    return {"id": PREFIX + row["id"], "name": row["name"], "category": row["category"], "lat": row["lat"],
            "lng": row["lng"], "opening_hours": "", "source": "department", "replaces": row.get("replaces"),
            "note": row.get("note") or "", "library_id": row["id"]}


def apply(venues: list[dict] | None, rows: list[dict]) -> list[dict]:
    """Map places with the department's corrections applied, plus the department's own places."""
    replaced = {r["replaces"] for r in rows if r.get("replaces")}
    out = [{**v, "source": v.get("source", "openstreetmap")} for v in (venues or []) if v["id"] not in replaced]
    out += [as_venue(r) for r in rows if r["category"] != CLOSED]
    return out


def closed(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["category"] == CLOSED]
