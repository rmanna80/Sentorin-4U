"""The staffing request Detail hands to Muster, and how it is delivered.

Detail never writes into Muster's database. When a commander approves a plan,
Detail freezes a staffing request (schema below). Muster either pulls it
(GET /api/v1/muster/staffing-requests, API key) or receives it by webhook
(HMAC-signed), turns each slot into an open shift, fills it from the overtime
list, and reports counts back (PUT .../fill). No officer names travel either way.

Every slot carries a deterministic UUID, so Muster can upsert: sending the same
revision twice creates nothing new, and a later revision's missing slots are
the ones to cancel. Muster's shift_assignments use client-generated UUIDs, a
post label of at most 80 characters and a note of at most 500, and must be
24 hours or shorter; this payload respects all three.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime

import httpx

from .config import Env
from .db import Store, now_iso

SCHEMA_ID = "sentorin.detail.staffing_request/v1"
SLOT_NAMESPACE = uuid.UUID("6f0c2d4e-8a51-4b7f-9e3a-5d2c1b0a9f87")

ROLE_BY_TYPE = {
    "traffic": "traffic_control", "staging": "staging", "dispersal": "dispersal", "hotspot": "hotspot_post",
    "foot": "foot_post", "entry": "entry_control", "fixed": "fixed_post", "command_post": "command_post",
}


def request_id(plan_id: str) -> str:
    return f"sr_{plan_id}"


def slot_id(plan_id: str, position_id: str, block: int, index: int) -> str:
    return str(uuid.uuid5(SLOT_NAMESPACE, f"{plan_id}:{position_id}:{block}:{index}"))


def _blocks(start: str, end: str, shifts: int) -> list[tuple[str, str]]:
    a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
    if shifts <= 1:
        return [(a.isoformat(), b.isoformat())]
    step = (b - a) / shifts
    return [((a + step * i).isoformat(), (a + step * (i + 1)).isoformat()) for i in range(shifts)]


def build_request(plan: dict, result: dict, settings: dict, env: Env, *, status: str,
                  center: dict | None) -> dict:
    ev = (plan.get("data") or {}).get("event") or {}
    t = result["times"]
    summ = result["summary"]
    shifts = int(summ.get("shifts", 1))
    ranks = settings["rank_titles"]
    name = (ev.get("name") or plan.get("name") or "Event detail").strip()
    positions: list[dict] = []

    sectors = {sc["id"]: sc for sc in result.get("sectors") or []}
    command_radio = (result.get("radio") or {}).get("command")

    def add(position_id, role, rank_key, count, label, starts, ends, note, location=None, instructions=None,
            sector=None, radio=None, barrier=None):
        if count <= 0:
            return
        slots = []
        for b, (s0, s1) in enumerate(_blocks(starts, ends, shifts)):
            for i in range(count):
                slots.append({"slot_id": slot_id(plan["id"], position_id, b, i), "block": b,
                              "starts_at": s0, "ends_at": s1})
        where = " · ".join(x for x in (f"Sector {sector}" if sector else "", f"radio {radio}" if radio else "",
                                       "block vehicle here" if barrier == "block vehicle" else "") if x)
        positions.append({
            "position_id": position_id, "role": role, "rank_title": ranks[rank_key], "count": count,
            # the sergeant's instructions lead the shift note, so they survive Muster's 500-character limit
            "post": label[:80],
            "note": ((f"{instructions} — " if instructions else "") + (f"{where} — " if where else "")
                     + f"{name}: {note}")[:500],
            "instructions": instructions, "location": location, "sector": sector, "radio": radio,
            "report_time": starts, "release_time": ends, "slots": slots,
        })

    for p in result["posts"]:
        if p["officers"] <= 0:
            continue
        sc = sectors.get(p.get("sector"))
        add(p["id"], ROLE_BY_TYPE.get(p["type"], "fixed_post"), "officer", p["officers"], p["name"],
            p["report"], p["release"], p["reason"], {"lat": p["lat"], "lng": p["lng"]}, instructions=p.get("note"),
            sector=p.get("sector"), radio=sc["radio"] if sc else None, barrier=p.get("barrier"))
    lead_start = min((p["report"] for p in result["posts"] if p["type"] in ("foot", "hotspot")), default=t["start"])
    add("response_team", "response_team", "officer", summ["response"], f"{name} — response team",
        lead_start, t["release"], "Mobile unit for calls inside the event")
    add("crowd_reserve", "crowd_reserve", "officer", summ["reserve"], f"{name} — crowd reserve",
        lead_start, t["release"], "Held centrally for crowd reinforcement")
    add("break_relief", "break_relief", "officer", summ["relief"], f"{name} — break relief",
        t["start"], t["end"], "Relieves posted officers for breaks")
    # one supervisor per sector, posted where the sector's officers are; any extra supervisor floats
    for sc in sectors.values():
        span = sc["first"] if sc["first"] == sc["last"] else f"{sc['first']} to {sc['last']}"
        add(f"supervisor:{sc['id']}", "supervisor", "supervisor", 1, f"{name} — {sc['name']} supervisor",
            t["report"], t["release"], f"Supervises {sc['name']}: {sc['officers']} officers, {span}",
            {"lat": sc["lat"], "lng": sc["lng"]}, sector=sc["id"], radio=sc["radio"])
    add("supervisor", "supervisor", "supervisor", summ["supervisors"] - len(sectors), f"{name} — supervisor",
        t["report"], t["release"], "Supervises posted officers", radio=command_radio)
    add("event_command", "event_command", "command", summ["command"], f"{name} — event command",
        t["report"], t["release"], "Commands the detail", radio=command_radio)

    total_slots = sum(len(p["slots"]) for p in positions)
    return {
        "schema": SCHEMA_ID,
        "request_id": request_id(plan["id"]),
        "plan_id": plan["id"],
        "revision": plan.get("revision", 0),
        "status": status,
        "agency": {"code": settings.get("agency_code") or None, "name": settings.get("agency_name")},
        "event": {"name": name, "type": ev.get("event_type") or "other", "date": ev.get("date"),
                  "start": t["start"], "end": t["end"], "timezone": t["timezone"],
                  "expected_attendance": result["crowd"]["attendance"], "center": center,
                  "briefing": (ev.get("notes") or "").strip()[:2000] or None},
        "report_time": t["report"],
        "release_time": t["release"],
        "totals": {"on_duty": summ["on_duty"], "people_needed": summ["people_needed"], "shifts": shifts,
                   "slots": total_slots, "range": result.get("range"),
                   "hours": (result.get("cost") or {}).get("total_hours"),
                   "estimated_cost": (result.get("cost") or {}).get("estimate")},
        "sectors": [{"id": sc["id"], "name": sc["name"], "officers": sc["officers"], "radio": sc["radio"],
                     "location": {"lat": sc["lat"], "lng": sc["lng"]}} for sc in sectors.values()],
        "radio": result.get("radio"),
        "equipment": result.get("equipment"),
        "positions": positions,
        "muster_hints": {"create_shifts_as": "draft", "offer_overtime": True},
        "approved": {"by": plan.get("approved_by"), "at": plan.get("approved_at")},
        "links": {"plan": f"{env.public_url}/#plan-{plan['id']}" if env.public_url else None},
        "generated_at": now_iso(),
    }


# ------------------------------------------------------------------ signatures
def sign(secret: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"sha256={mac}"


def verify(secret: str, timestamp: str, body: bytes, signature: str, tolerance: int = 300) -> bool:
    """For the receiving side (Muster). Rejects old timestamps to stop replays."""
    try:
        if abs(time.time() - int(timestamp)) > tolerance:
            return False
    except ValueError:
        return False
    return hmac.compare_digest(sign(secret, timestamp, body), signature)


def deliver(env: Env, store: Store, plan_id: str, event: str, payload: dict) -> dict | None:
    """POST the request to Muster's webhook, if one is configured. Returns the delivery record."""
    if not (env.muster_webhook_url and env.muster_webhook_secret):
        return None
    body = json.dumps({"event": event, "staffing_request": payload}, separators=(",", ":")).encode()
    ts = str(int(time.time()))
    headers = {"Content-Type": "application/json", "X-Sentorin-Event": event, "X-Sentorin-Timestamp": ts,
               "X-Sentorin-Signature": sign(env.muster_webhook_secret, ts, body),
               "X-Sentorin-Delivery": uuid.uuid4().hex, "User-Agent": "SentorinDetail/0.1"}
    try:
        r = httpx.post(env.muster_webhook_url, content=body, headers=headers, timeout=10)
        ok = 200 <= r.status_code < 300
        return store.add_delivery(plan_id, event, ok, r.status_code, None if ok else r.text[:300])
    except httpx.HTTPError as exc:
        return store.add_delivery(plan_id, event, False, None, f"{exc.__class__.__name__}: {exc}"[:300])
