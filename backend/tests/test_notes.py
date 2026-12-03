"""Notes the sergeant leaves for the officers at a post."""

import copy
import sys
from pathlib import Path

from conftest import JULY4, PARADE_ROUTE, fc, ll, point, route

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integrations" / "muster"))
from detail_connector import plan_changes  # noqa: E402

BASE = {"features": fc(route(PARADE_ROUTE, name="Parade")), "event": {**JULY4, "notes": "Radio channel 3. Park behind Village Hall."}}


def note_on(post, text, key="n1"):
    return {"key": key, "post_id": post["id"], "type": post["type"], "lat": post["lat"], "lng": post["lng"],
            "name": post["name"], "text": text}


def compute(c, notes, **over):
    body = {**copy.deepcopy(BASE), **over, "post_notes": notes}
    r = c.post("/api/compute", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_note_stays_with_its_post_after_recalculating(make_client):
    c = make_client()
    first = compute(c, [])
    foot = next(p for p in first["posts"] if p["type"] == "foot")
    again = compute(c, [note_on(foot, "Watch the alley behind the Tavern")])
    noted = [p for p in again["posts"] if p["note"]]
    assert len(noted) == 1 and noted[0]["id"] == foot["id"] and noted[0]["note"] == "Watch the alley behind the Tavern"
    assert again["unmatched_notes"] == []


def test_a_note_follows_a_planner_post_when_it_moves(make_client):
    c = make_client()
    lng, lat = ll(200, 30)
    stand = point("post", 200, 30, id="stand", name="Reviewing stand", post_type="fixed", officers=2)
    first = compute(c, [], features=fc(route(PARADE_ROUTE), stand))
    post = next(p for p in first["posts"] if p["id"] == "planner:stand")
    moved = point("post", 420, 60, id="stand", name="Reviewing stand", post_type="fixed", officers=2)
    r = compute(c, [note_on(post, "Mayor arrives 6:15")], features=fc(route(PARADE_ROUTE), moved))
    assert next(p for p in r["posts"] if p["id"] == "planner:stand")["note"] == "Mayor arrives 6:15"


def test_a_note_whose_post_is_gone_is_kept_aside(make_client):
    c = make_client()
    first = compute(c, [])
    busy = next(p for p in first["posts"] if p["type"] == "hotspot")
    bars = [v["id"] for v in first["places"] if v["category"] == "bar"]
    r = compute(c, [note_on(busy, "Two officers at closing time")], excluded_venues=bars)
    assert not any(p["type"] == "hotspot" for p in r["posts"])
    assert [n["text"] for n in r["unmatched_notes"]] == ["Two officers at closing time"]


def test_a_note_stays_when_its_post_is_kept_as_the_planners_own(make_client):
    c = make_client()
    first = compute(c, [])
    staging = next(p for p in first["posts"] if p["type"] == "staging")
    kept = {"type": "Feature", "properties": {"kind": "post", "id": "kept1", "name": "Staging", "post_type": "fixed",
                                              "officers": 2}, "geometry": {"type": "Point",
                                                                           "coordinates": [staging["lng"], staging["lat"]]}}
    r = compute(c, [note_on(staging, "Floats line up on Murray Ave")], features=fc(route(PARADE_ROUTE), kept))
    assert next(p for p in r["posts"] if p["id"] == "planner:kept1")["note"] == "Floats line up on Murray Ave"


def test_barricades_take_no_notes(make_client):
    c = make_client()
    first = compute(c, [])
    barricade = next(p for p in first["posts"] if p["type"] == "barricade")
    far = {**note_on(barricade, "Nobody stands here"), "lat": barricade["lat"] + 0.01}
    r = compute(c, [far])
    assert r["unmatched_notes"] and not any(p["note"] for p in r["posts"])


def test_notes_reach_muster_and_changes_update_the_shifts(make_client):
    c = make_client()
    first = compute(c, [])
    foot = next(p for p in first["posts"] if p["type"] == "foot")
    plan = c.post("/api/plans", json={"name": "Parade", **BASE, "post_notes": [note_on(foot, "Keep the fire lane open")]}).json()
    req = c.post(f"/api/plans/{plan['id']}/approve", json={"approved_by": "Sgt. Example"}).json()["approved_payload"]
    pos = next(p for p in req["positions"] if p["position_id"] == foot["id"])
    assert pos["instructions"] == "Keep the fire lane open" and pos["note"].startswith("Keep the fire lane open — ")
    assert req["event"]["briefing"] == "Radio channel 3. Park behind Village Hall."

    edited = {"name": "Parade", **BASE, "post_notes": [note_on(foot, "Keep the fire lane open; ambulance staged at 7")]}
    assert c.put(f"/api/plans/{plan['id']}", json=edited).json()["status"] == "changed"
    req2 = c.post(f"/api/plans/{plan['id']}/approve", json={"approved_by": "Sgt. Example"}).json()["approved_payload"]
    ch = plan_changes(req, req2)
    assert ch["create"] == [] and ch["cancel"] == []
    assert {r["position_id"] for r in ch["update"]} == {foot["id"]}
    assert all(r["instructions"].endswith("ambulance staged at 7") for r in ch["update"])


def test_note_limits(make_client):
    c = make_client()
    first = compute(c, [])
    foot = next(p for p in first["posts"] if p["type"] == "foot")
    r = c.post("/api/compute", json={**BASE, "post_notes": [note_on(foot, "x" * 501)]})
    assert r.status_code == 422
    r = c.post("/api/compute", json={**BASE, "post_notes": [{**note_on(foot, "ok"), "key": "<script>"}]})
    assert r.status_code == 422
