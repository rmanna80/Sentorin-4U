"""When the server cannot reach OpenStreetMap: clear reasons, and the browser's data is accepted."""

import json

import httpx

from conftest import FIXTURE, JULY4, PARADE_ROUTE, fc, route
from detail import net, osm


class Refused:
    """Stands in for httpx.Client when antivirus HTTPS scanning breaks certificate checks."""

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, *a, **k):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")

    post = get


def test_reasons_are_plain():
    req = httpx.Request("GET", "https://x")
    assert net.reason(httpx.HTTPStatusError("x", request=req, response=httpx.Response(403, request=req))) \
        .startswith("HTTP 403")
    assert "certificate" in net.reason(httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]"))
    assert net.reason(httpx.ReadTimeout("slow")) == "timed out"
    assert "example.com" not in net.user_agent("admin@example.com")


def test_geocode_failure_says_why(make_client, monkeypatch):
    monkeypatch.setattr(osm.net, "client", Refused)
    r = make_client().get("/api/geocode?q=Goshen, NY 10924")
    assert r.status_code == 502
    assert "certificate check failed" in r.json()["detail"]


def test_browser_fetched_map_data_is_used(make_client, monkeypatch):
    monkeypatch.setattr(osm.net, "client", Refused)
    c = make_client(DETAIL_OSM_FIXTURE=None)
    body = {"features": fc(route(PARADE_ROUTE)), "event": JULY4}

    r = c.post("/api/places", json=body)
    assert r.status_code == 502
    d = r.json()["detail"]
    assert "certificate check failed" in d["message"]
    assert "out geom" in d["query"] and len(d["bbox"]) == 4 and d["overpass_url"].startswith("http")

    elements = json.loads(FIXTURE.read_text())["elements"]   # what the browser got from Overpass
    imp = c.post("/api/places/import", json={"bbox": d["bbox"], "elements": elements}).json()
    assert any(v["name"] == "Main Street Tavern" for v in imp["venues"])
    assert "browser" in imp["source"]

    result = c.post("/api/compute", json=body).json()
    assert result["map_data"]["available"] is True
    assert len([p for p in result["posts"] if p["type"] in ("traffic", "barricade")]) == 7


def test_import_rejects_nonsense_boxes(make_client):
    c = make_client()
    assert c.post("/api/places/import", json={"bbox": [50, 10, 40, 20], "elements": []}).status_code == 400
    assert c.post("/api/places/import", json={"bbox": [40, -75, 42, -73], "elements": []}).status_code == 400
