"""Reference connector for Muster's side of the Sentorin Detail connection.

Detail does not write into Muster. This file is what Muster would use to read
approved staffing requests and turn them into open shifts. It has no Muster
imports on purpose: copy it into Muster (e.g. backend/app/modules/detail/)
and wire the three hand-off points marked "MUSTER:" to Muster's own services
(scheduling.shifts.internal_create / cancel, overtime offers).

Mapping (Muster's shift_assignments table):

    slot.slot_id      -> shift_assignments.id          (client-generated UUID: re-sends never duplicate)
    slot.starts_at    -> starts_at
    slot.ends_at      -> ends_at                       (always <= 24 h)
    position.post     -> post                          (<= 80 chars)
    position.note     -> note                          (<= 500 chars; starts with the sergeant's instructions)
    officer_id        -> NULL                          (open shift until filled)
    status            -> 'draft'                       (scheduler reviews, then publishes)
    position.rank_title -> overtime_offers.rank_title  (who may be offered the shift)
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass

import httpx

SCHEMA_ID = "sentorin.detail.staffing_request/v1"


# ------------------------------------------------------------------ talking to Detail
@dataclass
class DetailClient:
    base_url: str          # e.g. https://detail.example.org
    api_key: str           # the same value as DETAIL_MUSTER_API_KEY on the Detail server
    timeout: float = 15.0

    def _h(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}", "User-Agent": "Muster-DetailConnector/1"}

    def ping(self) -> dict:
        r = httpx.get(f"{self.base_url}/api/v1/muster/ping", headers=self._h(), timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def list_requests(self, updated_since: str | None = None) -> dict:
        params = {"updated_since": updated_since} if updated_since else {}
        r = httpx.get(f"{self.base_url}/api/v1/muster/staffing-requests", params=params, headers=self._h(),
                      timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def report_fill(self, request: dict, filled_by_position: dict[str, int], *, overtime_hours: float | None = None,
                    overtime_cost: float | None = None, note: str | None = None) -> dict:
        positions = [{"position_id": p["position_id"], "required": len(p["slots"]),
                      "filled": int(filled_by_position.get(p["position_id"], 0))} for p in request["positions"]]
        body = {"revision": request["revision"], "positions": positions,
                "required_total": sum(p["required"] for p in positions),
                "filled_total": sum(p["filled"] for p in positions),
                "overtime_hours": overtime_hours, "overtime_cost": overtime_cost, "note": note}
        r = httpx.put(f"{self.base_url}/api/v1/muster/staffing-requests/{request['request_id']}/fill",
                      json=body, headers=self._h(), timeout=self.timeout)
        r.raise_for_status()
        return r.json()


def verify_webhook(secret: str, headers: dict, body: bytes, tolerance: int = 300) -> bool:
    """Check X-Sentorin-Signature = sha256=HMAC(secret, timestamp + "." + body) and that the timestamp is fresh."""
    h = {k.lower(): v for k, v in headers.items()}
    ts, sig = h.get("x-sentorin-timestamp", ""), h.get("x-sentorin-signature", "")
    try:
        if abs(time.time() - int(ts)) > tolerance:
            return False
    except ValueError:
        return False
    mac = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={mac}", sig)


# ------------------------------------------------------------------ turning a request into shifts
def shift_rows(request: dict, *, agency_code: str | None = None) -> list[dict]:
    """One open shift per slot, in the shape of Muster's shift_assignments (minus agency/user columns)."""
    if request.get("schema") != SCHEMA_ID:
        raise ValueError(f"Unsupported staffing request schema: {request.get('schema')}")
    if agency_code and request["agency"]["code"] and request["agency"]["code"].lower() != agency_code.lower():
        raise ValueError("Staffing request is for a different agency")
    rows = []
    for pos in request["positions"]:
        for slot in pos["slots"]:
            rows.append({"id": slot["slot_id"], "officer_id": None, "starts_at": slot["starts_at"],
                         "ends_at": slot["ends_at"], "post": pos["post"][:80], "note": pos["note"][:500],
                         "status": "draft", "rank_title": pos["rank_title"], "position_id": pos["position_id"],
                         "instructions": pos.get("instructions"),
                         "request_id": request["request_id"], "revision": request["revision"]})
    return rows


def plan_changes(previous: dict | None, current: dict) -> dict:
    """What to do in Muster when a request arrives: create new slots, update moved ones, cancel dropped ones.

    A cancelled request cancels every slot. Filled shifts that would be cancelled should be flagged to the
    scheduler rather than silently dropped (MUSTER: notify the people assigned).
    """
    new = {r["id"]: r for r in shift_rows(current)} if current["status"] != "cancelled" else {}
    old = {r["id"]: r for r in shift_rows(previous)} if previous else {}
    keys = ("starts_at", "ends_at", "post", "note", "instructions")
    return {
        "create": [r for k, r in new.items() if k not in old],
        "update": [r for k, r in new.items() if k in old and any(r[x] != old[k][x] for x in keys)],
        "cancel": [k for k in old if k not in new],
    }


def sync_once(client: DetailClient, cursor: str | None, load_previous, apply_changes) -> str:
    """Pull everything changed since `cursor`, apply it, and return the new cursor.

    load_previous(request_id) -> the last request Muster applied (or None)
    apply_changes(request, changes) -> MUSTER: create/update/cancel shifts and start overtime offers
    """
    page = client.list_requests(cursor)
    for req in page["requests"]:
        prev = load_previous(req["request_id"])
        if prev and prev["revision"] == req["revision"] and prev["status"] == req["status"]:
            continue
        apply_changes(req, plan_changes(prev, req))
    return page["server_time"]
