"""The Muster bridge against a stand-in for Muster's API (the same calls, kept in memory).

tools/real_muster_check.py runs the same story against a real Muster with its database.
"""

import json
import sys
from pathlib import Path

import httpx
import pytest

from conftest import JULY4, PARADE_ROUTE, fc, route

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integrations" / "muster"))
from detail_connector import DetailClient, shift_rows  # noqa: E402
from muster_bridge import Bridge, MusterClient  # noqa: E402


class FakeMuster:
    """Muster's sign-in, sync push (shift create/update/cancel, overtime offers) and shift read."""

    def __init__(self):
        self.shifts, self.offers, self.sessions, self.expire_next = {}, {}, set(), False
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        path = request.url.path
        if path == "/api/auth/login":
            body = json.loads(request.content)
            if body["password"] != "pw" or body["agency_code"] != "DEMO":
                return httpx.Response(401, json={"detail": "bad"})
            token = f"s{len(self.sessions)}"
            self.sessions.add(token)
            return httpx.Response(200, json={"user": {}}, headers={"set-cookie": f"muster_session={token}; Path=/"})
        token = request.headers.get("cookie", "").partition("muster_session=")[2].split(";")[0]
        if self.expire_next:
            self.expire_next = False
            self.sessions.discard(token)
        if token not in self.sessions:
            return httpx.Response(401, json={"detail": "session ended"})
        if path == "/api/sync/push":
            return httpx.Response(200, json={"results": [self.apply(op) for op in json.loads(request.content)["ops"]]})
        if path.startswith("/api/shifts/"):
            s = self.shifts.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=s) if s else httpx.Response(404, json={"detail": "Shift not found."})
        return httpx.Response(404)

    def apply(self, op):
        sid, c = op["entity_id"], op["changes"]
        if op["entity_type"] == "shift":
            s = self.shifts.get(sid)
            if op["kind"] == "create":
                if s:
                    return {"outcome": "rejected", "code": "already_exists", "message": "exists"}
                assert len(c["post"]) <= 80 and len(c.get("note") or "") <= 500
                self.shifts[sid] = {"id": sid, "officer_id": None, "version": 1, **c}
                return {"outcome": "applied", "version": 1}
            if s is None:
                return {"outcome": "rejected", "code": "not_found", "message": "gone"}
            if op.get("base_version") != s["version"]:
                return {"outcome": "conflict", "code": "version", "message": "changed meanwhile"}
            assert op["reason"], "Muster asks for a reason on published shifts"
            if op["kind"] == "cancel":
                s["status"] = "cancelled"
            else:
                s.update(c)
            s["version"] += 1
            return {"outcome": "applied", "version": s["version"]}
        if op["entity_type"] == "overtime_offer":
            if sid in self.offers:
                return {"outcome": "rejected", "code": "already_exists", "message": "sent"}
            s = self.shifts[c["shift_id"]]
            if s["status"] != "published" or s["officer_id"]:
                return {"outcome": "rejected", "code": "invalid_state", "message": "not open"}
            self.offers[sid] = {"shift_id": c["shift_id"], "rank_title": c["rank_title"]}
            return {"outcome": "applied"}
        return {"outcome": "rejected", "code": "unknown"}


class LocalDetail(DetailClient):
    """The connector's Detail client, routed through the test app instead of the network."""

    def __init__(self, client):
        super().__init__("http://detail", "test-key")
        self.c = client

    def list_requests(self, updated_since=None):
        params = {"updated_since": updated_since} if updated_since else {}
        r = self.c.get("/api/v1/muster/staffing-requests", params=params, headers=self._h())
        r.raise_for_status()
        return r.json()

    def report_fill(self, request, filled_by_position, *, overtime_hours=None, overtime_cost=None, note=None):
        positions = [{"position_id": p["position_id"], "required": len(p["slots"]),
                      "filled": int(filled_by_position.get(p["position_id"], 0))} for p in request["positions"]]
        r = self.c.put(f"/api/v1/muster/staffing-requests/{request['request_id']}/fill", headers=self._h(), json={
            "revision": request["revision"], "positions": positions,
            "required_total": sum(p["required"] for p in positions),
            "filled_total": sum(p["filled"] for p in positions), "overtime_hours": overtime_hours, "note": note})
        r.raise_for_status()
        return r.json()


@pytest.fixture
def setup(make_client, tmp_path):
    c = make_client()
    c.put("/api/settings", json={"agency_code": "DEMO"})
    fake = FakeMuster()
    muster = MusterClient("http://muster", "DEMO", "detail.bridge", "pw", transport=httpx.MockTransport(fake.handler))

    def bridge(**kw):
        return Bridge(LocalDetail(c), muster, tmp_path / "state.json", agency_code="DEMO", **kw)
    return c, fake, bridge


def approve(c, notes=None, plan_id=None):
    body = {"name": "July 4th parade", "features": fc(route(PARADE_ROUTE, name="Parade")), "event": JULY4,
            "post_notes": notes or []}
    p = (c.put(f"/api/plans/{plan_id}", json=body) if plan_id else c.post("/api/plans", json=body)).json()
    p = c.post(f"/api/plans/{p['id']}/approve", json={"approved_by": "Chief Example"}).json()
    return p, p["approved_payload"]


def test_bridge_creates_updates_fills_and_cancels(setup):
    c, fake, bridge = setup
    p, req = approve(c)
    slots = req["totals"]["slots"]

    b = bridge(publish=True, offer_overtime=True)
    rep = b.sync()
    assert rep["created"] == slots and rep["offers"] == slots and not rep["problems"]
    rows = {r["id"]: r for r in shift_rows(req)}
    assert set(fake.shifts) == set(rows)
    assert all(s["status"] == "published" and s["post"] == rows[i]["post"] for i, s in fake.shifts.items())
    assert {o["rank_title"] for o in fake.offers.values()} >= {"Officer", "Sergeant"}

    # running again, or after a restart (state kept on disk), changes nothing
    assert bridge(publish=True).sync()["created"] == 0
    rep = b.sync()
    assert rep["created"] == rep["updated"] == rep["cancelled"] == 0

    # two officers take shifts in Muster: Detail hears about it
    taken = list(fake.shifts)[:2]
    for sid in taken:
        fake.shifts[sid]["officer_id"] = "officer-uuid"
    rep = b.sync()
    assert rep["fills"][req["request_id"]]["filled"] == 2
    fill = c.get(f"/api/plans/{p['id']}").json()["muster_fill"]
    assert fill["filled_total"] == 2 and fill["required_total"] == slots and not fill["stale"]

    # the sergeant adds a note and re-approves: only that post's shifts change
    post = next(x for x in p["result"]["posts"] if x["type"] == "foot")
    note = {"key": "n1", "post_id": post["id"], "type": post["type"], "lat": post["lat"], "lng": post["lng"],
            "name": post["name"], "text": "Watch the side door at 9 pm"}
    p2, req2 = approve(c, [note], p["id"])
    rep = b.sync()
    noted = next(x for x in req2["positions"] if x["instructions"])
    assert rep["updated"] == len(noted["slots"]) and rep["created"] == rep["cancelled"] == 0
    assert fake.shifts[noted["slots"][0]["slot_id"]]["note"].startswith("Watch the side door at 9 pm")

    # cancelled plan: every shift cancelled, and the filled ones are counted for the scheduler
    c.post(f"/api/plans/{p['id']}/cancel")
    rep = b.sync()
    assert rep["cancelled"] == slots and rep["filled_cancelled"] == 2
    assert all(s["status"] == "cancelled" for s in fake.shifts.values())


def test_drafts_by_default_and_no_offers_without_publishing(setup):
    c, fake, bridge = setup
    approve(c)
    rep = bridge(offer_overtime=True).sync()
    assert rep["offers"] == 0 and all(s["status"] == "draft" for s in fake.shifts.values())


def test_bridge_signs_in_again_when_the_session_ends(setup):
    c, fake, bridge = setup
    approve(c)
    b = bridge(publish=True)
    b.sync()
    fake.expire_next = True
    rep = b.sync()
    assert not rep["problems"] and rep["fills"]


def test_bridge_skips_another_agencys_requests(setup, tmp_path):
    c, fake, _ = setup
    approve(c)
    muster = MusterClient("http://muster", "DEMO", "detail.bridge", "pw", transport=httpx.MockTransport(fake.handler))
    other = Bridge(LocalDetail(c), muster, tmp_path / "other.json", agency_code="OTHER", publish=True)
    rep = other.sync()
    assert rep["created"] == 0 and "skipped" in rep["problems"][0] and not fake.shifts


def test_shift_already_in_muster_is_brought_in_line(setup):
    c, fake, bridge = setup
    _, req = approve(c)
    first = req["positions"][0]["slots"][0]["slot_id"]
    fake.shifts[first] = {"id": first, "officer_id": None, "version": 4, "status": "published", "post": "old",
                          "note": "old", "starts_at": "2027-07-04T10:00:00-04:00", "ends_at": "2027-07-04T11:00:00-04:00"}
    rep = bridge(publish=True).sync()
    assert rep["updated"] == 1 and fake.shifts[first]["post"] == req["positions"][0]["post"]
    assert fake.shifts[first]["version"] == 5
