"""Files for other tools: KML for field apps, GeoJSON, the assignment CSV, and the public closure map;
the printed operations plan page; and the settings behind sectors, radio, barriers and cost."""

import csv
import io
import json
import xml.etree.ElementTree as ET

from conftest import JULY4, PARADE_ROUTE, fc, route

KML = "{http://www.opengis.net/kml/2.2}"


def saved_plan(c, **settings):
    if settings:
        assert c.put("/api/settings", json=settings).status_code == 200
    body = {"features": fc(route(PARADE_ROUTE, name="Parade")), "event": {**JULY4, "notes": "Radio channel 3."}}
    res = c.post("/api/compute", json=body).json()
    note = next(p for p in res["posts"] if p["officers"] > 0)
    body["post_notes"] = [{"key": "n1", "post_id": note["id"], "type": note["type"], "lat": note["lat"],
                           "lng": note["lng"], "name": note["name"], "text": "Secret: side door at 9 pm"}]
    res = c.post("/api/compute", json=body).json()
    return c.post("/api/plans", json={**body, "name": "July 4th parade", "result": res}).json()


def test_kml_for_field_apps_has_every_post_by_sector(make_client):
    c = make_client()
    p = saved_plan(c, radio_channels="Ch 1, Ch 3")
    r = c.get(f"/api/plans/{p['id']}/export", params={"format": "kml"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.google-earth.kml+xml")
    assert 'filename="July-4th-parade.kml"' in r.headers["content-disposition"]
    doc = ET.fromstring(r.content)
    folders = [f.find(f"{KML}name").text for f in doc.iter(f"{KML}Folder")]
    assert folders[0] == "Event" and folders[1].startswith("Sector A — radio Ch 3")
    marks = [m.find(f"{KML}name").text for m in doc.iter(f"{KML}Placemark")]
    assert all(post["name"] in marks for post in p["result"]["posts"])
    assert "Secret: side door at 9 pm" in r.text


def test_public_closure_map_leaves_out_posts_and_notes(make_client):
    c = make_client()
    p = saved_plan(c)
    for fmt in ("kml", "geojson"):
        r = c.get(f"/api/plans/{p['id']}/export", params={"format": fmt, "public": "true"})
        assert r.status_code == 200 and "road-closures" in r.headers["content-disposition"]
        assert "Secret" not in r.text and "Foot post" not in r.text and "officer" not in r.text.lower()
    gj = c.get(f"/api/plans/{p['id']}/export", params={"format": "geojson", "public": "true"}).json()
    kinds = {f["properties"]["kind"] for f in gj["features"]}
    assert kinds == {"route", "road_closure"}
    closures = sum(1 for post in p["result"]["posts"] if post["barrier"])
    assert sum(1 for f in gj["features"] if f["properties"]["kind"] == "road_closure") == closures
    assert c.get(f"/api/plans/{p['id']}/export", params={"format": "csv", "public": "true"}).status_code == 400


def test_assignment_csv_and_geojson(make_client):
    c = make_client()
    p = saved_plan(c)
    rows = list(csv.DictReader(io.StringIO(c.get(f"/api/plans/{p['id']}/export", params={"format": "csv"}).text)))
    assert len(rows) == len(p["result"]["posts"])
    assert any(r["instructions"] == "Secret: side door at 9 pm" for r in rows)
    assert sum(int(r["officers"]) for r in rows) == p["result"]["summary"]["posted"]
    gj = json.loads(c.get(f"/api/plans/{p['id']}/export", params={"format": "geojson"}).text)
    posts = [f for f in gj["features"] if f["properties"]["kind"] == "post"]
    assert len(posts) == len(p["result"]["posts"]) and gj["properties"]["event"] == JULY4["name"]


def test_export_needs_a_calculated_plan(make_client):
    c = make_client()
    p = c.post("/api/plans", json={"name": "Empty", "features": fc(route(PARADE_ROUTE)), "event": JULY4}).json()
    assert c.get(f"/api/plans/{p['id']}/export").status_code == 409
    assert c.get("/api/plans/nope/export").status_code == 404


def test_print_page_is_served_behind_the_password(make_client):
    c = make_client(DETAIL_UI_PASSWORD="pw")
    assert c.get("/print").status_code == 401
    r = c.get("/print", auth=("chief", "pw"))
    assert r.status_code == 200 and "Operations plan" in r.text and "/static/print.js" in r.text


def test_new_settings_are_checked(make_client):
    c = make_client()
    assert c.put("/api/settings", json={"block_vehicles_at": "everywhere"}).status_code == 400
    assert c.put("/api/settings", json={"barricades_per_closure": 50}).status_code == 400
    assert c.put("/api/settings", json={"radio_channels": "x" * 301}).status_code == 400
    ok = c.put("/api/settings", json={"block_vehicles_at": "route", "radio_channels": "Ch 1, Ch 2",
                                       "hourly_rates": {"officer": 61.5, "bogus": 3}, "minimum_billable_hours": 4})
    s = ok.json()["settings"]
    assert s["block_vehicles_at"] == "route" and s["hourly_rates"]["officer"] == 61.5 and "bogus" not in s["hourly_rates"]
    p = saved_plan(c)
    assert p["result"]["cost"]["estimate"] is not None and p["result"]["radio"]["command"] == "Ch 1"
