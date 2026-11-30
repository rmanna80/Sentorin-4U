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
    traffic = by_type(r, "traffic")
    assert len(traffic) == 7
    names = {p["name"] for p in traffic}
    assert "Main Street at Greenwich Avenue" in names
    greenwich = next(p for p in traffic if "Greenwich" in p["name"])
    assert greenwich["officers"] == settings["major_crossing_officers"]
    assert sum(p["officers"] for p in traffic) == 2 + 6
    assert len(by_type(r, "staging")) == 1 and len(by_type(r, "dispersal")) == 1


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
    ev = {**JULY4, "event_type": "market", "expected_attendance": 2000, "start_time": "10:00", "end_time": "16:00"}
    greedy = run(big, ev, s, ctx, use_solver=False, with_range=False)
    exact = run(big, ev, s, ctx, use_solver=True, solver_seconds=5, with_range=False)
    assert exact["coverage"]["foot_posts"] <= greedy["coverage"]["foot_posts"]
    assert exact["coverage"]["covered_share"] >= s["coverage_target"]


def test_planner_post_replaces_automatic_crossing(settings, ctx):
    own = point("post", 0, 0, name="Greenwich detail", post_type="traffic", officers=3)
    r = run(fc(route(PARADE_ROUTE), own), JULY4, settings, ctx)
    traffic = by_type(r, "traffic")
    assert len([p for p in traffic if p["source"] == "auto"]) == 6
    mine = next(p for p in traffic if p["source"] == "planner")
    assert mine["officers"] == 3


def test_side_streets_can_be_barricade_only(settings, ctx):
    s = {**settings, "minor_crossing_officers": 0}
    r = run(fc(route(PARADE_ROUTE)), JULY4, s, ctx)
    assert len(by_type(r, "barricade")) == 6
    assert sum(p["officers"] for p in by_type(r, "traffic")) == 2
    assert r["summary"]["barricades"] == 6


def test_area_closures_name_the_edge(settings, ctx):
    a = area([(-180, -90), (300, -90), (300, 90), (-180, 90)], name="Grounds", close_roads=True)
    r = run(fc(a), {**JULY4, "event_type": "festival"}, settings, ctx)
    names = [p["name"] for p in by_type(r, "traffic")]
    assert "Main Street — west edge of Grounds" in names
    assert "Main Street — east edge of Grounds" in names
    assert any(n.startswith("Greenwich Avenue — north") for n in names)


def test_big_crowd_drives_the_number(settings, ctx):
    r = run(fc(route(PARADE_ROUTE)), {**JULY4, "expected_attendance": 30000, "alcohol": True}, settings, ctx)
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
