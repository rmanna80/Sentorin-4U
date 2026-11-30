"""Routes Muster calls. Authenticated with DETAIL_MUSTER_API_KEY as a Bearer token.

    GET  /api/v1/muster/ping
    GET  /api/v1/muster/staffing-requests?updated_since=ISO-8601&include_cancelled=true
    GET  /api/v1/muster/staffing-requests/{request_id}
    PUT  /api/v1/muster/staffing-requests/{request_id}/fill
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .config import merged_settings
from .db import now_iso
from .muster import SCHEMA_ID

router = APIRouter(prefix="/api/v1/muster", tags=["Muster connection"])


def require_key(request: Request) -> None:
    key = request.app.state.env.muster_api_key
    if not key:
        raise HTTPException(503, "The Muster connection is not configured on this server (DETAIL_MUSTER_API_KEY).")
    auth = request.headers.get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not token or not hmac.compare_digest(token.encode(), key.encode()):
        raise HTTPException(401, "Missing or wrong API key", headers={"WWW-Authenticate": "Bearer"})


class PositionFill(BaseModel):
    position_id: str = Field(max_length=80)
    required: int = Field(ge=0, le=1000)
    filled: int = Field(ge=0, le=1000)


class FillIn(BaseModel):
    revision: int = Field(ge=0)
    required_total: int = Field(ge=0, le=100_000)
    filled_total: int = Field(ge=0, le=100_000)
    positions: list[PositionFill] = Field(default_factory=list, max_length=2000)
    overtime_hours: float | None = Field(default=None, ge=0)
    overtime_cost: float | None = Field(default=None, ge=0)
    note: str | None = Field(default=None, max_length=500)


def _plan_id(request_id: str) -> str:
    if not request_id.startswith("sr_") or len(request_id) > 40:
        raise HTTPException(404, "Unknown staffing request")
    return request_id[3:]


@router.get("/ping", dependencies=[Depends(require_key)])
def ping(request: Request):
    s = merged_settings(request.app.state.store.get_settings())
    return {"ok": True, "schema": SCHEMA_ID, "agency_code": s["agency_code"] or None, "server_time": now_iso()}


@router.get("/staffing-requests", dependencies=[Depends(require_key)])
def list_requests(request: Request, updated_since: str | None = None, include_cancelled: bool = True):
    statuses = ("approved", "changed", "cancelled") if include_cancelled else ("approved", "changed")
    plans = request.app.state.store.approved_plans(updated_since, statuses)
    return {"server_time": now_iso(),
            "requests": [p["approved_payload"] | {"pending_changes": p["status"] == "changed"} for p in plans]}


@router.get("/staffing-requests/{request_id}", dependencies=[Depends(require_key)])
def get_request(request: Request, request_id: str):
    p = request.app.state.store.get_plan(_plan_id(request_id))
    if not p or not p["approved_payload"]:
        raise HTTPException(404, "Unknown staffing request")
    return p["approved_payload"] | {"pending_changes": p["status"] == "changed"}


@router.put("/staffing-requests/{request_id}/fill", dependencies=[Depends(require_key)])
def report_fill(request: Request, request_id: str, body: FillIn):
    store = request.app.state.store
    pid = _plan_id(request_id)
    p = store.get_plan(pid)
    if not p or not p["approved_payload"]:
        raise HTTPException(404, "Unknown staffing request")
    current = p["approved_payload"]["revision"]
    record = {**body.model_dump(), "received_at": now_iso(), "stale": body.revision != current}
    store.update_plan(pid, muster_fill=record)
    return {"ok": True, "current_revision": current, "stale": record["stale"]}
