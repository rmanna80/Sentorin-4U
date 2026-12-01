"""The department's place library: places OpenStreetMap is missing, and fixes to ones it has."""

from conftest import JULY4, PARADE_ROUTE, fc, ll, point, route

NIGHT = JULY4                                   # 6-9:30 pm: bars count fully
BODY = {"features": fc(route(PARADE_ROUTE)), "event": NIGHT}


def add(c, name, category, x, y, **extra):
    lng, lat = ll(x, y)
    r = c.post("/api/library/places", json={"name": name, "category": category, "lat": lat, "lng": lng, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def hotspots(result):
    return [p for p in result["posts"] if p["type"] == "hotspot"]


def test_a_missing_bar_counts_in_every_plan(make_client):
    c = make_client()
    before = c.post("/api/compute", json=BODY).json()
    add(c, "Murphy's Pub", "bar", -150, 25)                     # next to the Corner Diner, west end
    add(c, "The Corner Taproom", "bar", -170, -20)
    places = c.post("/api/places", json=BODY).json()["venues"]
    pub = next(v for v in places if v["name"] == "Murphy's Pub")
    assert pub["source"] == "department" and pub["category"] == "bar"
    after = c.post("/api/compute", json=BODY).json()
    assert len(hotspots(after)) == len(hotspots(before)) + 1
    assert any("Murphy's Pub" in p["reason"] for p in hotspots(after))


def test_correct_and_close_map_places(make_client):
    c = make_client()
    venues = c.post("/api/places", json=BODY).json()["venues"]
    by_name = {v["name"]: v for v in venues}
    assert len(hotspots(c.post("/api/compute", json=BODY).json())) == 1      # three bars together

    owl, nail = by_name["Night Owl"], by_name["The Rusty Nail"]
    add(c, "Night Owl", "closed", 0, 0, replaces=owl["id"])
    closed = add(c, "The Rusty Nail", "closed", 0, 0, replaces=nail["id"])
    out = c.post("/api/places", json=BODY).json()
    names = {v["name"] for v in out["venues"]}
    assert "Night Owl" not in names and "The Rusty Nail" not in names
    assert {x["name"] for x in out["closed"]} == {"Night Owl", "The Rusty Nail"}
    assert hotspots(c.post("/api/compute", json=BODY).json()) == []          # one bar left: no post

    # reopen one; rename the diner, which is really a bar at night
    assert c.delete(f"/api/library/places/{closed['id']}").status_code == 200
    diner = by_name["Corner Diner"]
    fix = add(c, "Corner Diner & Bar", "bar", 0, 0, replaces=diner["id"])
    again = add(c, "Corner Diner and Bar", "bar", 0, 0, replaces=diner["id"])
    assert again["id"] == fix["id"]                                          # one correction per map place
    names = {v["name"] for v in c.post("/api/places", json=BODY).json()["venues"]}
    assert "Corner Diner and Bar" in names and "Corner Diner" not in names and "The Rusty Nail" in names


def test_library_rules(make_client):
    c = make_client()
    lng, lat = ll(0, 0)
    bad = {"name": "x", "lat": lat, "lng": lng}
    assert c.post("/api/library/places", json={**bad, "category": "spaceport"}).status_code == 400
    assert c.post("/api/library/places", json={**bad, "category": "closed"}).status_code == 400
    assert c.post("/api/library/places", json={**bad, "category": "bar", "replaces": "drop table"}).status_code == 422
    own = add(c, "Pop-up beer garden", "bar", 10, 10)
    moved = c.put(f"/api/library/places/{own['id']}", json={**bad, "name": "Beer garden", "category": "bar"}).json()
    assert moved["name"] == "Beer garden"
    assert c.put(f"/api/library/places/{own['id']}", json={**bad, "category": "bar", "replaces": "node/1"}).status_code == 400
    kinds = c.get("/api/library/places").json()["kinds"]
    assert {"value": "bar", "label": "Bar / pub / nightclub"} in kinds


def test_library_places_count_without_map_data(make_client, monkeypatch):
    from test_network import Refused
    from detail import osm
    monkeypatch.setattr(osm.net, "client", Refused)
    c = make_client(DETAIL_OSM_FIXTURE=None)
    add(c, "Murphy's Pub", "bar", -150, 25)
    add(c, "The Corner Taproom", "bar", -170, -20)
    r = c.post("/api/compute", json=BODY).json()
    assert any(p["name"] == "Murphy's Pub" for p in r["places"])
    assert len(hotspots(r)) == 1


def test_copy_a_plan(make_client):
    c = make_client()
    p = c.post("/api/plans", json={"name": "July 4th parade 2027", **BODY}).json()
    c.post(f"/api/plans/{p['id']}/approve", json={"approved_by": "Chief Example"})
    copy = c.post(f"/api/plans/{p['id']}/copy").json()
    assert copy["id"] != p["id"] and copy["name"] == "July 4th parade 2027 (copy)"
    assert copy["status"] == "draft" and copy["revision"] == 0 and copy["approved_payload"] is None
    assert copy["data"] == c.get(f"/api/plans/{p['id']}").json()["data"]


def test_a_kept_post_replaces_the_calculated_one(make_client):
    c = make_client()
    first = c.post("/api/compute", json=BODY).json()
    staging = next(p for p in first["posts"] if p["type"] == "staging")
    lng, lat = staging["lng"], staging["lat"]
    kept = {"type": "Feature", "properties": {"kind": "post", "name": "Staging, Erie lot", "post_type": "fixed",
                                              "officers": 3}, "geometry": {"type": "Point", "coordinates": [lng, lat]}}
    second = c.post("/api/compute", json={**BODY, "features": fc(route(PARADE_ROUTE), kept)}).json()
    assert not [p for p in second["posts"] if p["type"] == "staging"]
    assert any(p["name"] == "Staging, Erie lot" and p["officers"] == 3 for p in second["posts"])
