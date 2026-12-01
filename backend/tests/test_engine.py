"""The staffing calculation on a synthetic village (tests/fixtures/make_town.py)."""

import copy

import pytest

from conftest import JULY4, PARADE_ROUTE, area, fc, point, route
from detail.calendar_factors import day_factor, federal_holidays, high_activity_days
from detail.engine import PlanError, compute


def run(features, event, settings, ctx, **kw):
    return compute(copy.deepcopy(features), dict(event), settings, ctx, **kw)


def by_type(result, t):
    return [p for p in result["posts"] if p["type"] == t]


def test_parade_finds_every_crossing_and_marks_the_major_road(settings, ctx):
    r = run(fc(route(PARADE_ROUTE, name="Parade")), JULY4, settings, ctx)
    closures = by_type(r, "traffic") + by_type(r, "barricade")
    assert len(closures) == 7
    names = {p["name"] for p in closures}
    assert "Main Street at Greenwich Avenue" in names
    greenwich = next(p for p in closures if "Greenwich" in p["name"])
    assert greenwich["type"] == "traffic" and greenwich["officers"] == settings["major_crossing_officers"]
    assert len(by_type(r, "barricade")) == 6            # side streets: barricade, watched from nearby
    assert len(by_type(r, "staging")) == 1 and len(by_type(r, "dispersal")) == 1


def test_every_barricade_is_watched_by_an_officer(settings, ctx):
    import math
    r = run(fc(route(PARADE_ROUTE)), JULY4, settings, ctx)
    officers = [p for p in r["posts"] if p["officers"] > 0 and p["radius_m"] > 0]
    for b in by_type(r, "barricade"):
        near = min(math.dist((b["lat"] * 110574, b["lng"] * 83500), (o["lat"] * 110574, o["lng"] * 83500)) - o["radius_m"]
                   for o in officers)
        assert near <= 1.5, f"{b['name']} is not watched"


def test_placement_not_a_flat_ratio_decides(settings, ctx):
    r = run(fc(route(PARADE_ROUTE)), {**JULY4, "expected_attendance": 30000}, settings, ctx)
    assert r["summary"]["driver"] == "placement"
    assert r["summary"]["reinforcement"] == 0 and r["summary"]["reserve"] == 0
    assert r["summary"]["on_duty"] < r["crowd"]["ratio_reference"]
    assert "For comparison" in r["explanation"][0]


def test_a_huge_area_is_capped_by_the_crowd(settings, ctx):
    # the whole village drawn as the event area, 1,000 people: not hundreds of foot posts
    village = area([(-1400, -1300), (1600, -1300), (1600, 1200), (-1400, 1200)], name="Village")
    r = run(fc(village), {**JULY4, "expected_attendance": 1000, "alcohol": True}, settings, ctx)
    a = r["coverage"]["area"]
    assert a["capped"] and a["posts"] <= a["budget"] < a["uncapped_posts"]
    assert a["streets_only"]
    assert r["summary"]["on_duty"] <= 12
    assert any("km²" in w for w in r["warnings"])


def test_station_standby_replaces_response_team_and_relief(settings, ctx):
    long_day = {**JULY4, "start_time": "12:00", "end_time": "18:00"}
    near = run(fc(route(PARADE_ROUTE)), long_day, {**settings, "station_lat": 41.4005, "station_lng": -74.3290,
                                                    "station_name": "Village PD"}, ctx)
    assert near["summary"]["response"] == 0 and near["summary"]["relief"] == 0
    assert near["station"]["distance_m"] < 100
    assert any(b["key"] == "backup" and "Village PD" in b["detail"] for b in near["breakdown"])
    far = run(fc(route(PARADE_ROUTE)), long_day, {**settings, "station_lat": 41.45, "station_lng": -74.33}, ctx)
    assert far["summary"]["response"] == settings["response_team_size"] and far["summary"]["relief"] > 0
    assert any("standby reach" in w for w in far["warnings"])


def test_risk_brings_officers_closer(settings, ctx):
    calm = run(fc(route(PARADE_ROUTE)), {**JULY4, "date": "2027-05-12", "start_time": "10:00",
                                         "end_time": "12:00"}, settings, ctx)
    busy = run(fc(route(PARADE_ROUTE)), {**JULY4, "alcohol": True, "threat_level": "elevated"}, settings, ctx)
    assert busy["coverage"]["radius_m"] < calm["coverage"]["radius_m"]
    off = run(fc(route(PARADE_ROUTE)), {**JULY4, "alcohol": True}, {**settings, "risk_shrinks_reach": False}, ctx)
    assert off["coverage"]["risk_reach"] == 1.0


def test_bars_together_at_night_get_their_own_post(settings, ctx):
    r = run(fc(route(PARADE_ROUTE)), JULY4, settings, ctx)
    hot = by_type(r, "hotspot")
    assert len(hot) == 1
    assert "Main Street Tavern" in hot[0]["reason"]
    assert any("bars open nearby" in f["label"] for f in r["factors"])
    assert all(p["name"] != "Far Away Bar" for p in r["places"])


def test_same_bars_on_a_weekday_morning_do_not(settings, ctx):
    ev = {**JULY4, "date": "2027-05-12", "start_time": "10:00", "end_time": "12:00"}
    r = run(fc(route(PARADE_ROUTE)), ev, settings, ctx)
    assert by_type(r, "hotspot") == []
    assert not any("bars open nearby" in f["label"] for f in r["factors"])


def test_holiday_and_night_factors(settings, ctx):
    r = run(fc(route(PARADE_ROUTE)), JULY4, settings, ctx)
    labels = [f["label"] for f in r["factors"]]
    assert any("Independence Day" in x for x in labels)
    assert any("night" in x for x in labels)
    assert r["combined_factor"] > 1.5


def test_total_adds_up(settings, ctx):
    r = run(fc(route(PARADE_ROUTE)), JULY4, settings, ctx)
    s = r["summary"]
    posted = sum(p["base_officers"] for p in r["posts"])
    assert s["posted"] == posted
    assert s["on_duty"] == s["posted"] + s["reinforcement"] + s["response"] + s["relief"] + \
        s["supervisors"] + s["command"]
    assert sum(b["count"] for b in r["breakdown"]) == s["on_duty"]
    assert r["range"]["low"] <= s["on_duty"] <= r["range"]["high"]


def test_coverage_target_is_met(settings, ctx):
    r = run(fc(area([(-180, -90), (300, -90), (300, 90), (-180, 90)], name="Grounds")),
            {**JULY4, "event_type": "festival", "expected_attendance": 8000}, settings, ctx)
    assert r["coverage"]["covered_share"] >= settings["coverage_target"]


def test_solver_never_needs_more_posts_than_greedy(settings, ctx):
    s = {**settings, "foot_post_radius_m": 40}
    big = fc(area([(-400, -250), (500, -250), (500, 250), (-400, 250)], name="Fair"))
    ev = {**JULY4, "event_type": "market", "expected_attendance": 200000, "start_time": "10:00", "end_time": "16:00"}
    greedy = run(big, ev, s, ctx, use_solver=False, with_range=False)
    exact = run(big, ev, s, ctx, use_solver=True, solver_seconds=5, with_range=False)
    assert not exact["coverage"]["area"]["capped"]
    assert exact["coverage"]["foot_posts"] <= greedy["coverage"]["foot_posts"]
    assert exact["coverage"]["covered_share"] >= s["coverage_target"]
    # and along a route, with barricades that must be watched
    g = run(fc(route(PARADE_ROUTE)), JULY4, s, ctx, use_solver=False, with_range=False)
    e = run(fc(route(PARADE_ROUTE)), JULY4, s, ctx, use_solver=True, solver_seconds=5, with_range=False)
    assert e["coverage"]["foot_posts"] <= g["coverage"]["foot_posts"]


def test_planner_post_replaces_automatic_crossing(settings, ctx):
    own = point("post", 0, 0, name="Greenwich detail", post_type="traffic", officers=3)
    r = run(fc(route(PARADE_ROUTE), own), JULY4, settings, ctx)
    closures = by_type(r, "traffic") + by_type(r, "barricade")
    assert len([p for p in closures if p["source"] == "auto"]) == 6
    assert not any("Greenwich" in p["name"] for p in closures if p["source"] == "auto")
    mine = next(p for p in closures if p["source"] == "planner")
    assert mine["officers"] == 3


def test_side_streets_can_be_staffed(settings, ctx):
    s = {**settings, "minor_crossing_officers": 1}
    r = run(fc(route(PARADE_ROUTE)), JULY4, s, ctx)
    assert by_type(r, "barricade") == []
    assert sum(p["officers"] for p in by_type(r, "traffic")) == 2 + 6


def test_area_closures_name_the_edge(settings, ctx):
    a = area([(-180, -90), (300, -90), (300, 90), (-180, 90)], name="Grounds", close_roads=True)
    r = run(fc(a), {**JULY4, "event_type": "festival"}, settings, ctx)
    names = [p["name"] for p in by_type(r, "traffic") + by_type(r, "barricade")]
    assert "Main Street — west edge of Grounds" in names
    assert "Main Street — east edge of Grounds" in names
    assert any(n.startswith("Greenwich Avenue — north") for n in names)


def test_ratio_floor_when_the_department_wants_one(settings, ctx):
    s = {**settings, "crowd_ratio_floor": True}
    r = run(fc(route(PARADE_ROUTE)), {**JULY4, "expected_attendance": 30000, "alcohol": True}, s, ctx)
    assert r["summary"]["driver"] == "crowd"
    assert r["summary"]["reinforcement"] > 0
    assert r["summary"]["posted"] + r["summary"]["reinforcement"] == r["summary"]["crowd_needed"]


def test_hotspot_marked_by_planner_counts(settings, ctx):
    ev = {**JULY4, "date": "2027-05-12", "start_time": "10:00", "end_time": "12:00"}
    spot = point("hotspot", -150, 20, name="Known trouble corner", weight=5)
    r = run(fc(route(PARADE_ROUTE), spot), ev, settings, ctx)
    assert any(p["name"] == "Known trouble corner" and p["source"] == "planner" for p in r["places"])


def test_excluded_place_is_ignored(settings, ctx):
    base = run(fc(route(PARADE_ROUTE)), JULY4, settings, ctx)
    tavern = next(p["id"] for p in base["places"] if p["name"] == "Main Street Tavern")
    r = run(fc(route(PARADE_ROUTE)), JULY4, settings, ctx, excluded_venues=[tavern])
    assert all(p["name"] != "Main Street Tavern" for p in r["places"])


def test_long_detail_splits_into_shifts(settings, ctx):
    ev = {**JULY4, "start_time": "08:00", "end_time": "21:00"}
    r = run(fc(route(PARADE_ROUTE)), ev, settings, ctx)
    assert r["summary"]["shifts"] == 2
    assert r["summary"]["people_needed"] == 2 * r["summary"]["on_duty"]


def test_without_map_data_it_still_plans_and_says_so(settings):
    r = run(fc(route(PARADE_ROUTE)), JULY4, settings, None)
    assert r["summary"]["on_duty"] > 0
    assert any("Road data was not available" in w for w in r["warnings"])
    assert by_type(r, "traffic") == []


def test_estimated_attendance_warns(settings, ctx):
    ev = {k: v for k, v in JULY4.items() if k != "expected_attendance"}
    r = run(fc(route(PARADE_ROUTE)), ev, settings, ctx)
    assert r["crowd"]["source"] == "estimated"
    assert any("estimated" in w for w in r["warnings"])


def test_past_midnight(settings, ctx):
    ev = {**JULY4, "start_time": "22:00", "end_time": "01:00", "date": "2027-12-31"}
    r = run(fc(route(PARADE_ROUTE)), ev, settings, ctx)
    assert r["times"]["end"].startswith("2028-01-01T01:00")
    assert any("New Year's Eve" in f["label"] for f in r["factors"])


def test_needs_a_drawing_and_times(settings, ctx):
    with pytest.raises(PlanError):
        run(fc(), JULY4, settings, ctx)
    with pytest.raises(PlanError):
        run(fc(route(PARADE_ROUTE)), {**JULY4, "date": ""}, settings, ctx)


def test_calendar():
    assert str(next(d for d, n in federal_holidays(2027).items() if n == "Thanksgiving Day")) == "2027-11-25"
    assert str(next(d for d, n in high_activity_days(2027).items() if n == "Thanksgiving Eve")) == "2027-11-24"
    assert str(next(d for d, n in federal_holidays(2027).items() if n == "Memorial Day")) == "2027-05-31"
    from datetime import date
    s = {"custom_dates": [{"date": "06-12", "name": "Homecoming", "factor": 1.3}],
         "high_activity_day_factor": 1.25, "holiday_factor": 1.1}
    assert day_factor(date(2027, 6, 12), s)[0]["label"] == "Homecoming"


# ---------------------------------------------------------------- several event areas
WEST = [(-300, -100), (-60, -100), (-60, 100), (-300, 100)]
EAST = [(250, -120), (500, -120), (500, 120), (250, 120)]
FESTIVAL = {**JULY4, "event_type": "festival", "expected_attendance": 3000}


def area_posts(result, index):
    return [p for p in result["posts"] if p["zone"] == f"area:{index}"]


def test_every_area_gets_its_own_posts_and_line(settings, ctx):
    r = run(fc(area(WEST, name="Festival grounds"), area(EAST, name="Fireworks lawn")), FESTIVAL, settings, ctx)
    lines = {b["label"]: b for b in r["breakdown"]}
    assert "Foot posts: Festival grounds" in lines and "Foot posts: Fireworks lawn" in lines
    assert area_posts(r, 0) and area_posts(r, 1)
    zones = {z["name"]: z["crowd"] for z in r["crowd"]["zones"]}
    assert abs(sum(zones.values()) - 3000) <= 1                 # the event's crowd, shared by standing room
    assert sum(b["count"] for b in r["breakdown"]) == r["summary"]["on_duty"]


def test_each_area_can_have_its_own_crowd(settings, ctx):
    small = area(WEST, name="Craft market", crowd=300)
    big = area(EAST, name="Fireworks lawn", crowd=6000)
    r = run(fc(small, big), {**FESTIVAL, "expected_attendance": None}, settings, ctx)
    a = {x["name"]: x for x in r["coverage"]["areas"]}
    assert a["Craft market"]["crowd"] == 300 and a["Fireworks lawn"]["crowd"] == 6000
    assert a["Craft market"]["budget"] < a["Fireworks lawn"]["budget"]
    assert len(area_posts(r, 0)) <= a["Craft market"]["budget"]
    assert r["crowd"]["source"] == "area figures"


def test_area_figures_above_the_event_total_are_flagged(settings, ctx):
    r = run(fc(area(WEST, name="A", crowd=4000), area(EAST, name="B")), FESTIVAL, settings, ctx)
    assert r["crowd"]["attendance"] == 4000
    assert any("add up to 4,000" in w for w in r["warnings"])


def test_an_area_with_no_crowd_is_listed_with_no_posts(settings, ctx):
    r = run(fc(area(WEST, name="Staging lot", crowd=0), area(EAST, name="Lawn")), FESTIVAL, settings, ctx)
    line = next(b for b in r["breakdown"] if b["label"] == "Foot posts: Staging lot")
    assert line["count"] == 0 and "no crowd expected" in line["detail"]
    assert area_posts(r, 0) == []


def test_overlapping_areas_are_not_counted_twice(settings, ctx):
    one = area([(-300, -100), (0, -100), (0, 100), (-300, 100)], name="One")
    two = area([(-150, -100), (150, -100), (150, 100), (-150, 100)], name="Two")
    r = run(fc(one, two), FESTIVAL, settings, ctx)
    both = run(fc(area([(-300, -100), (150, -100), (150, 100), (-300, 100)], name="Both")), FESTIVAL, settings, ctx)
    assert abs(sum(z["standing_m2"] for z in r["crowd"]["zones"]) - both["crowd"]["standing_area_m2"]) < 50


def test_no_closure_between_two_closed_areas(settings, ctx):
    a = area(WEST, name="Block A", close_roads=True)
    b = area([(-60, -100), (180, -100), (180, 100), (-60, 100)], name="Block B", close_roads=True)
    r = run(fc(a, b), FESTIVAL, settings, ctx)
    names = [p["name"] for p in by_type(r, "traffic") + by_type(r, "barricade")]
    assert "Main Street — west edge of Block A" in names and "Main Street — east edge of Block B" in names
    assert not any("east edge of Block A" in n and n.startswith("Main Street") for n in names)


def test_route_and_area_share_the_crowd(settings, ctx):
    lawn = area([(200, 60), (420, 60), (420, 240), (200, 240)], name="Church Park lawn", crowd=1500)
    r = run(fc(route(PARADE_ROUTE), lawn), JULY4, settings, ctx)
    zones = {z["name"]: z["crowd"] for z in r["crowd"]["zones"]}
    assert zones == {"Route": 1500, "Church Park lawn": 1500}
    assert any(b["label"] == "Foot posts: Church Park lawn" for b in r["breakdown"])
