"""The contract, and the reference connector Muster would use, against real payloads."""

import json
import sys
from pathlib import Path

import pytest

from conftest import JULY4, PARADE_ROUTE, fc, point, route

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "integrations" / "muster"))
from detail_connector import plan_changes, shift_rows, verify_webhook  # noqa: E402

from detail import muster  # noqa: E402


def approved_request(client, attendance=3000):
    body = {"name": "Parade", "features": fc(route(PARADE_ROUTE)), "event": {**JULY4, "expected_attendance": attendance}}
    p = client.post("/api/plans", json=body).json()
    return p, client.post(f"/api/plans/{p['id']}/approve", json={"approved_by": "Lt. Example"}).json()["approved_payload"]


def test_payload_matches_the_published_schema(make_client):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "contracts" / "staffing_request.v1.schema.json").read_text())
    c = make_client()
    c.put("/api/settings", json={"agency_code": "VGPD"})
    _, req = approved_request(c)
    jsonschema.validate(req, schema)


def test_shift_rows_fit_muster_limits(make_client):
    c = make_client()
    _, req = approved_request(c)
    rows = shift_rows(req)
    assert len(rows) == req["totals"]["slots"]
    assert all(r["officer_id"] is None and r["status"] == "draft" for r in rows)
    assert all(len(r["post"]) <= 80 and len(r["note"]) <= 500 for r in rows)


def test_reapproval_changes_only_what_changed(make_client):
    c = make_client()
    p, first = approved_request(c, attendance=3000)
    reviewing_stand = point("post", 200, 20, name="Reviewing stand", post_type="fixed", officers=2)
    body = {"name": "Parade", "features": fc(route(PARADE_ROUTE), reviewing_stand),
            "event": {**JULY4, "expected_attendance": 3000}}
    c.put(f"/api/plans/{p['id']}", json=body)
    second = c.post(f"/api/plans/{p['id']}/approve", json={"approved_by": "Lt. Example"}).json()["approved_payload"]
    ch = plan_changes(first, second)
    assert ch["create"], "a new post adds slots"
    traffic_ids = {r["id"] for r in shift_rows(first) if r["position_id"].startswith("traffic")}
    assert not (traffic_ids & set(ch["cancel"])), "closures did not move, so their shifts stay"
    assert plan_changes(second, second) == {"create": [], "update": [], "cancel": []}
    cancelled = c.post(f"/api/plans/{p['id']}/cancel").json()["approved_payload"]
    assert len(plan_changes(second, cancelled)["cancel"]) == second["totals"]["slots"]


def test_connector_verifies_detail_signatures():
    import time
    body = b'{"event":"x"}'
    ts = str(int(time.time()))
    headers = {"X-Sentorin-Timestamp": ts, "X-Sentorin-Signature": muster.sign("k", ts, body)}
    assert verify_webhook("k", headers, body)
    assert not verify_webhook("k", headers, body + b" ")
    assert not verify_webhook("other", headers, body)
