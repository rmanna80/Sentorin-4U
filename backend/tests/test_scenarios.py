"""Many kinds of events on the bigger synthetic village: every plan must add up and hold together.

Each scenario is checked for the same things a commander would check on paper: the lines add
up to the total, no two posts stand on top of each other, every post has its own name, every
barricade is within reach of an officer, sectors hold every staffed post, and what Muster
receives matches the plan.
"""

import copy
import json
import math
from pathlib import Path

import pytest

from detail import engine
from detail.config import merged_settings
from detail.osm import parse

FIX = Path(__file__).parent / "fixtures"
LAT0, LNG0 = 41.4020, -74.3240
KY = 110_574.0
KX = 111_320.0 * math.cos(math.radians(LAT0))


def ll(x, y):
    return [LNG0 + x / KX, LAT0 + y / KY]


def route(pts, **p):
    return {"type": "Feature", "properties": {"kind": "route", **p},
            "geometry": {"type": "LineString", "coordinates": [ll(*q) for q in pts]}}


def rect(x0, y0, x1, y1, **p):
    ring = [ll(x0, y0), ll(x1, y0), ll(x1, y1), ll(x0, y1), ll(x0, y0)]
    return {"type": "Feature", "properties": {"kind": "area", **p}, "geometry": {"type": "Polygon", "coordinates": [ring]}}


def point(kind, x, y, **p):
    return {"type": "Feature", "properties": {"kind": kind, **p}, "geometry": {"type": "Point", "coordinates": ll(x, y)}}


def fc(*f):
    return {"type": "FeatureCollection", "features": list(f)}


MAIN = [(-660, 0), (-330, 0), (0, 0), (330, 0), (550, 0)]
GREEN = dict(x0=100, y0=-10, x1=240, y1=130)
EV = dict(name="Test", event_type="parade", date="2027-07-04", start_time="18:00", end_time="21:30",
          expected_attendance=5000, alcohol=False)
STATION = {"station_lat": LAT0 - 260 / KY, "station_lng": LNG0, "station_name": "Village PD"}

SCENARIOS = {
    "parade": (fc(route(MAIN, name="Main St parade")), EV, {}),
    "parade_estimated_crowd": (fc(route(MAIN)), dict(EV, date="2027-05-15", start_time="11:00", end_time="14:00",
                                                     expected_attendance=None), {}),
    "festival_closed_area": (fc(rect(**GREEN, name="Village Green", close_roads=True)),
                             dict(EV, event_type="festival", expected_attendance=4000, alcohol=True), {}),
    "three_areas": (fc(rect(**GREEN, name="Green", close_roads=True, crowd=2500),
                       rect(-560, -130, -320, 10, name="Street fair", crowd=1500),
                       rect(380, -260, 520, -130, name="Fireworks field", crowd=4000)),
                    dict(EV, event_type="festival", expected_attendance=None), {}),
    "parade_into_festival": (fc(route(MAIN[:3] + [(110, 0)]), rect(**GREEN, name="Green", close_roads=True)), EV, {}),
    "whole_village": (fc(rect(-780, -600, 780, 600, name="Village")), dict(EV, expected_attendance=10000), {}),
    "loop_route": (fc(route([(-330, 0), (330, 0), (330, 240), (-330, 240), (-330, 0)])), EV, {}),
    "out_and_back": (fc(route([(-330, 0), (330, 0), (-300, 2)])), EV, {}),
    "new_years_eve": (fc(rect(-200, -60, 350, 60, name="Downtown", close_roads=True)),
                      dict(EV, event_type="festival", date="2027-12-31", start_time="22:00", end_time="01:00",
                           expected_attendance=3000, alcohol=True), {}),
    "far_station": (fc(route(MAIN)), EV, {"station_lat": LAT0 + 0.06}),
    "high_threat": (fc(route(MAIN)), dict(EV, threat_level="high", vip=True, alcohol=True), {}),
    "planner_posts": (fc(route(MAIN), point("post", 0, 0, post_type="traffic", officers=3),
                         point("post", 165, 60, post_type="command_post", officers=1),
                         point("hotspot", -300, 30, name="Block party", weight=5)), EV, {}),
    "long_day_two_shifts": (fc(route(MAIN)), dict(EV, start_time="08:00", end_time="20:00"), {}),
    "huge_crowd": (fc(route(MAIN)), dict(EV, expected_attendance=60000), {}),
    "pairs_and_ratio_floor": (fc(route(MAIN)), EV, {"officers_per_foot_post": 2, "crowd_ratio_floor": True}),
}


@pytest.fixture(scope="module")
def village():
    data = parse(json.loads((FIX / "village.json").read_text())["elements"])
    data["source"] = "fixture"
    return data


def run(name, village, **extra):
    f, ev, st = SCENARIOS[name]
    s = merged_settings({**STATION, "radio_channels": "Ch 1, Ch 3, Ch 4", **st, **extra})
    return engine.compute(copy.deepcopy(f), ev, s, village, solver_seconds=3), s


def dist(a, b):
    return math.hypot((a["lng"] - b["lng"]) * KX, (a["lat"] - b["lat"]) * KY)


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_plan_holds_together(name, village):
    r, s = run(name, village)
    summ = r["summary"]
    assert sum(b["count"] for b in r["breakdown"]) == summ["on_duty"], "the lines add up to the total"
    staffed = [p for p in r["posts"] if p["officers"] > 0]
    for i, a in enumerate(staffed):
        for b in staffed[i + 1:]:
            assert dist(a, b) >= 12, f"{a['name']} and {b['name']} stand on top of each other"
    names = [p["name"] for p in r["posts"]]
    assert len(set(names)) == len(names), "every post has its own name"
    if s["barricades_must_be_watched"]:
        for b in (p for p in r["posts"] if p["type"] == "barricade"):
            assert any(dist(b, p) <= p["radius_m"] + 1 for p in staffed), f"{b['name']} is watched"
    if r["range"]:
        assert r["range"]["low"] <= summ["on_duty"] <= r["range"]["high"]
    assert all(ph["with_supervision"] <= summ["on_duty"] for ph in r["phases"])
    # sectors: one per supervisor at most, holding every staffed post exactly once
    sectors = r["sectors"]
    assert 1 <= len(sectors) <= summ["supervisors"]
    held = [pid for sc in sectors for pid in sc["posts"]]
    assert sorted(held) == sorted(p["id"] for p in staffed)
    assert all(p["sector"] in {sc["id"] for sc in sectors} for p in r["posts"])
    assert sum(sc["officers"] for sc in sectors) == sum(p["officers"] for p in staffed)
    # hours cover everyone on duty for at least part of the event
    assert r["cost"]["total_hours"] >= summ["on_duty"] * 0.5


@pytest.mark.parametrize("name", ["parade", "three_areas", "long_day_two_shifts", "planner_posts"])
def test_what_muster_gets_matches_the_plan(name, village):
    import jsonschema

    from detail.config import Env
    from detail.muster import build_request
    r, s = run(name, village)
    env = Env(db_path=Path("x"), frontend_dir=Path("x"), ui_password=None, muster_api_key=None,
              muster_webhook_url=None, muster_webhook_secret=None, public_url=None, overpass_url="",
              nominatim_url="", contact_email=None, osm_fixture=None, solver_seconds=1)
    plan = {"id": "abc123", "revision": 1, "name": "Test", "data": {"event": SCENARIOS[name][1]}}
    req = build_request(plan, r, s, env, status="approved", center=None)
    schema = json.loads((Path(__file__).parents[2] / "contracts" / "staffing_request.v1.schema.json").read_text())
    jsonschema.validate(req, schema)
    shifts = r["summary"]["shifts"]
    assert req["totals"]["slots"] == r["summary"]["on_duty"] * shifts
    assert sum(len(p["slots"]) for p in req["positions"]) == req["totals"]["slots"]
    sup = [p for p in req["positions"] if p["role"] == "supervisor"]
    assert sum(p["count"] for p in sup) == r["summary"]["supervisors"]
    assert {p["sector"] for p in sup if p["sector"]} == {sc["id"] for sc in r["sectors"]}
    ids = [s["slot_id"] for p in req["positions"] for s in p["slots"]]
    assert len(set(ids)) == len(ids)
    for p in req["positions"]:
        assert len(p["post"]) <= 80 and len(p["note"]) <= 500
        if p["role"] not in ("supervisor", "event_command", "break_relief", "response_team", "crowd_reserve"):
            assert p["sector"] and p["note"].startswith(f"Sector {p['sector']}")


def test_a_loop_forms_up_and_breaks_up_in_one_place(village):
    r, _ = run("loop_route", village)
    ends = [p for p in r["posts"] if p["type"] in ("staging", "dispersal")]
    assert len(ends) == 1 and ends[0]["name"].startswith("Staging and dispersal")
    assert ends[0]["report"] == r["times"]["report"] and ends[0]["release"] == r["times"]["release"]


def test_a_route_end_on_a_closed_crossing_is_one_post(village):
    r, s = run("parade_into_festival", village)
    disp = next(p for p in r["posts"] if p["type"] == "dispersal")
    assert "also holds the closure" in disp["reason"]
    assert disp["officers"] == s["route_end_posts"] + s["major_crossing_officers"]
    assert disp["barrier"] == "block vehicle"         # Main Street is a major road
    ends_line = next(b for b in r["breakdown"] if b["key"] == "ends")
    assert "also holds the closure" in ends_line["detail"]


def test_closed_area_without_a_route_shows_its_barricade_watchers(village):
    r, _ = run("festival_closed_area", village)
    watchers = [p for p in r["posts"] if p["zone"] == "barricades"]
    line = next(b for b in r["breakdown"] if b["key"] == "foot_barricade")
    assert watchers and line["count"] == sum(p["officers"] for p in watchers)
    assert all("barricaded streets" in p["reason"] for p in watchers)


def test_closure_labels_name_the_side_of_a_wide_area(village):
    r, _ = run("new_years_eve", village)
    court = sorted(p["name"] for p in r["posts"] if p["name"].startswith("Court Street"))
    assert court == ["Court Street — north edge of Downtown", "Court Street — south edge of Downtown"]


def test_zero_expected_is_a_figure_not_a_blank(village):
    f, ev, _ = SCENARIOS["parade"]
    s = merged_settings(STATION)
    r = engine.compute(copy.deepcopy(f), dict(ev, expected_attendance=0), s, village, solver_seconds=3)
    assert r["crowd"]["attendance"] == 0 and r["crowd"]["source"] == "entered"


def test_block_vehicles_follow_the_setting_and_the_threat(village):
    counts = {}
    for level in ("none", "major", "route", "all"):
        r, _ = run("parade", village, block_vehicles_at=level)
        counts[level] = r["equipment"]["block_vehicles"]
        assert r["equipment"]["closures"] == sum(1 for p in r["posts"] if p["barrier"])
    assert counts["none"] == 0 < counts["major"] < counts["route"] <= counts["all"]
    r, _ = run("parade", village)
    assert any("barricades only" in w for w in r["warnings"]), "soft closures on a crowded route are flagged"
    r, _ = run("high_threat", village)
    assert r["equipment"]["level"] == "route" and r["equipment"]["raised_for_threat"]
    assert not any("barricades only" in w for w in r["warnings"])


def test_cost_estimate_uses_rates_and_minimum_hours(village):
    r, _ = run("parade", village)
    assert r["cost"]["estimate"] is None                     # no rates entered yet
    r1, _ = run("parade", village, hourly_rates={"officer": 50, "supervisor": 60, "command": 70})
    h = r1["cost"]["hours"]
    assert r1["cost"]["estimate"] == pytest.approx(h["officer"] * 50 + h["supervisor"] * 60 + h["command"] * 70)
    r2, _ = run("parade", village, hourly_rates={"officer": 50, "supervisor": 60, "command": 70},
                minimum_billable_hours=12)
    assert r2["cost"]["total_hours"] == pytest.approx(12 * r2["summary"]["on_duty"])


def test_radio_plan_gives_command_the_first_channel(village):
    r, _ = run("three_areas", village)
    assert r["radio"]["command"] == "Ch 1"
    assert [x["channel"] for x in r["radio"]["rows"][1:]] == [sc["radio"] for sc in r["sectors"]]
    assert all(sc["radio"] in ("Ch 3", "Ch 4") for sc in r["sectors"])
    r, _ = run("three_areas", village, radio_channels="")
    assert r["radio"] is None and all(sc["radio"] is None for sc in r["sectors"])


def test_sectors_follow_the_route(village):
    r, _ = run("long_day_two_shifts", village)
    route_posts = [p for p in r["posts"] if p["officers"] > 0 and p["sector"]]
    letters = [p["sector"] for p in route_posts]
    assert letters == sorted(letters), "posts are listed sector by sector"
    west = [p["lng"] for p in route_posts if p["sector"] == "A"]
    east = [p["lng"] for p in route_posts if p["sector"] == r["sectors"][-1]["id"]]
    assert max(west) <= min(east) + 1e-9, "each sector is its own stretch of the route"
