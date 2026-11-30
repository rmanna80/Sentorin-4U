"""Planner API and the Muster connection, end to end."""

import json
import uuid

from conftest import JULY4, PARADE_ROUTE, fc, route
from detail import muster


def plan_body(name="July 4th parade"):
    return {"name": name, "features": fc(route(PARADE_ROUTE, name="Parade")), "event": JULY4,
            "excluded_venues": []}


def make_approved(client):
    p = client.post("/api/plans", json=plan_body()).json()
    r = client.post(f"/api/plans/{p['id']}/approve", json={"approved_by": "Chief Example"})
    assert r.status_code == 200, r.text
    return r.json()


def test_compute_and_places(make_client):
    c = make_client()
    r = c.post("/api/compute", json={"features": fc(route(PARADE_ROUTE)), "event": JULY4})
    assert r.status_code == 200, r.text
    assert r.json()["summary"]["on_duty"] > 0
    places = c.post("/api/places", json={"features": fc(route(PARADE_ROUTE)), "event": {}}).json()
    assert any(v["name"] == "Main Street Tavern" for v in places["venues"])


def test_compute_explains_bad_input(make_client):
    c = make_client()
    r = c.post("/api/compute", json={"features": fc(), "event": JULY4})
    assert r.status_code == 400 and "Draw" in r.json()["detail"]


def test_plan_lifecycle_and_muster_pull(make_client):
    c = make_client()
    p = make_approved(c)
    assert p["status"] == "approved" and p["revision"] == 1
    req = p["approved_payload"]
    assert req["schema"] == muster.SCHEMA_ID and req["request_id"] == f"sr_{p['id']}"

    # Muster without a key is refused; with it, sees the approved request
    assert c.get("/api/v1/muster/staffing-requests").status_code == 401
    h = {"Authorization": "Bearer test-key"}
    assert c.get("/api/v1/muster/staffing-requests", headers={"Authorization": "Bearer nope"}).status_code == 401
    got = c.get("/api/v1/muster/staffing-requests", headers=h).json()["requests"]
    assert [x["request_id"] for x in got] == [req["request_id"]]
    one = c.get(f"/api/v1/muster/staffing-requests/{req['request_id']}", headers=h).json()
    assert one["pending_changes"] is False

    # slots: one per officer, deterministic ids, Muster's field limits respected
    slots = [s for pos in one["positions"] for s in pos["slots"]]
    assert len(slots) == one["totals"]["slots"] == one["totals"]["on_duty"]
    assert len({s["slot_id"] for s in slots}) == len(slots)
    assert all(uuid.UUID(s["slot_id"]) for s in slots)
    assert all(len(pos["post"]) <= 80 and len(pos["note"]) <= 500 for pos in one["positions"])
    ranks = {pos["rank_title"] for pos in one["positions"]}
    assert {"Officer", "Sergeant"} <= ranks

    # editing after approval: Muster still sees the approved version, flagged
    body = plan_body()
    body["event"] = {**JULY4, "expected_attendance": 9000}
    upd = c.put(f"/api/plans/{p['id']}", json=body).json()
    assert upd["status"] == "changed"
    again = c.get(f"/api/v1/muster/staffing-requests/{req['request_id']}", headers=h).json()
    assert again["pending_changes"] is True and again["revision"] == 1

    # re-approval: same request id, next revision, stable slot ids where positions are unchanged
    p2 = c.post(f"/api/plans/{p['id']}/approve", json={"approved_by": "Chief Example"}).json()
    assert p2["revision"] == 2 and p2["approved_payload"]["request_id"] == req["request_id"]
    old = {s["slot_id"] for pos in req["positions"] if pos["position_id"].startswith("traffic") for s in pos["slots"]}
    new = {s["slot_id"] for pos in p2["approved_payload"]["positions"]
           if pos["position_id"].startswith("traffic") for s in pos["slots"]}
    assert old == new

    # Muster reports how many it filled
    fill = {"revision": 2, "required_total": 20, "filled_total": 17, "positions": [], "overtime_hours": 85.5}
    r = c.put(f"/api/v1/muster/staffing-requests/{req['request_id']}/fill", headers=h, json=fill)
    assert r.status_code == 200 and r.json()["stale"] is False
    assert c.get(f"/api/plans/{p['id']}").json()["muster_fill"]["filled_total"] == 17

    # cannot delete while Muster holds it; cancel first
    assert c.delete(f"/api/plans/{p['id']}").status_code == 409
    cancelled = c.post(f"/api/plans/{p['id']}/cancel").json()
    assert cancelled["approved_payload"]["status"] == "cancelled"
    assert c.get("/api/v1/muster/staffing-requests?include_cancelled=false", headers=h).json()["requests"] == []


def test_muster_connection_off_without_key(make_client):
    c = make_client(DETAIL_MUSTER_API_KEY=None)
    assert c.get("/api/v1/muster/ping", headers={"Authorization": "Bearer x"}).status_code == 503


def test_webhook_is_signed(make_client, monkeypatch):
    sent = {}

    class Resp:
        status_code = 202
        text = ""

    def fake_post(url, content, headers, timeout):
        sent.update(url=url, body=content, headers=headers)
        return Resp()

    monkeypatch.setattr(muster.httpx, "post", fake_post)
    c = make_client(DETAIL_MUSTER_WEBHOOK_URL="https://muster.example/api/integrations/detail",
                    DETAIL_MUSTER_WEBHOOK_SECRET="s3cret")
    p = make_approved(c)
    assert p["delivery"]["ok"] == 1
    h = sent["headers"]
    assert h["X-Sentorin-Event"] == "staffing_request.approved"
    assert muster.verify("s3cret", h["X-Sentorin-Timestamp"], sent["body"], h["X-Sentorin-Signature"])
    assert not muster.verify("wrong", h["X-Sentorin-Timestamp"], sent["body"], h["X-Sentorin-Signature"])
    assert not muster.verify("s3cret", "1000", sent["body"], h["X-Sentorin-Signature"])  # replayed
    assert json.loads(sent["body"])["staffing_request"]["plan_id"] == p["id"]


def test_password_protects_planner_but_not_muster_routes(make_client):
    c = make_client(DETAIL_UI_PASSWORD="letmein")
    assert c.get("/api/plans").status_code == 401
    assert c.get("/api/plans", auth=("anyone", "letmein")).status_code == 200
    assert c.get("/api/v1/muster/ping", headers={"Authorization": "Bearer test-key"}).status_code == 200


def test_settings_validation(make_client):
    c = make_client()
    assert c.put("/api/settings", json={"attendees_per_officer": 5}).status_code == 400
    assert c.put("/api/settings", json={"agency_code": "bad code!"}).status_code == 400
    r = c.put("/api/settings", json={"attendees_per_officer": 350, "agency_code": "VGPD",
                                     "rank_titles": {"supervisor": "Sgt."}, "unknown": 1})
    s = r.json()["settings"]
    assert s["attendees_per_officer"] == 350 and s["rank_titles"]["supervisor"] == "Sgt."
    assert s["rank_titles"]["officer"] == "Officer"


def test_after_action_feeds_calibration(make_client):
    c = make_client()
    for i, (att, used) in enumerate([(3000, 10), (4000, 12), (2000, 8)]):
        p = c.post("/api/plans", json=plan_body(f"Event {i}")).json()
        c.post(f"/api/plans/{p['id']}/after-action",
               json={"actual_attendance": att, "officers_used": used, "staffing": "about_right"})
    cal = c.get("/api/calibration").json()
    assert cal["about_right"] == 3 and cal["observed_attendees_per_officer"] == 300


def test_leftover_service_worker_is_retired(make_client):
    # Muster's dev server uses the same port; its cached app must not hide Detail
    c = make_client(DETAIL_UI_PASSWORD="letmein")
    r = c.get("/sw.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/javascript")
    assert "unregister()" in r.text and r.headers["cache-control"] == "no-store"


def test_pages_send_a_referer_to_map_tile_servers(make_client):
    # OpenStreetMap answers 403 "Access blocked" to tile requests without a Referer
    r = make_client().get("/api/health")
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_restore_default_numbers_keeps_agency_and_station(make_client):
    c = make_client()
    c.put("/api/settings", json={"agency_name": "Village of Goshen Police Department", "agency_code": "VGPD",
                                 "station_lat": 41.4, "station_lng": -74.32, "minor_crossing_officers": 1,
                                 "traffic_post_coverage_share": 0.5})
    s = c.delete("/api/settings").json()["settings"]
    assert s["agency_code"] == "VGPD" and s["station_lat"] == 41.4
    assert s["minor_crossing_officers"] == 0 and s["traffic_post_coverage_share"] == 1.0
