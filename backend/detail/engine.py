"""The staffing calculation.

    total = posts that must be staffed (closed intersections, staging, busy places, planner's own)
          + the fewest foot posts that keep the route, and every barricaded side street,
            within reach of an officer
          + foot posts in an event area, placed where they reach the most people and capped
            at what the crowd needs (the station's standby covers the rest)
          + break relief, supervisors and command
          (+ a response team only when the station is out of reach, and crowd-size
           reinforcement only if the department turns the ratio floor on)

Every number in the result comes with the reason for it, so a commander can
explain the plan line by line. Nothing here is a black box: the "AI" part is
an optimisation (set cover) that finds the fewest posts, solved exactly when
SciPy's MILP solver finishes in time and by a greedy method otherwise.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import shapely
from shapely.geometry import LineString, MultiPoint, Point, shape
from shapely.ops import unary_union

from . import calendar_factors
from .geo import frame_for, grid_points, points_along, to_line, to_polygon
from .venues import CATEGORY_LABELS, base_weight, falloff, time_share

DENSITY = {"light": 0.5, "moderate": 1.0, "dense": 2.0}          # people per square metre
RADIUS_FACTOR = {"light": 1.2, "moderate": 1.0, "dense": 0.75}    # dense crowds are harder to see across and move through
CROSSING_MERGE_M = 30
MANUAL_OVERRIDE_M = 25


class PlanError(ValueError):
    pass


@dataclass
class Post:
    id: str
    type: str          # traffic | barricade | staging | dispersal | hotspot | foot | entry | fixed | command_post
    name: str
    x: float
    y: float
    officers: int
    reason: str
    cover_r: float = 0.0
    weight: float = 1.0
    source: str = "auto"
    extra: int = 0     # crowd reinforcement added to this post
    meta: dict = field(default_factory=dict)


# ---------------------------------------------------------------- inputs
def _features(fc: dict) -> dict:
    out = {"area": [], "route": [], "post": [], "hotspot": []}
    for i, f in enumerate((fc or {}).get("features") or []):
        props = f.setdefault("properties", {})
        kind = props.get("kind")
        if kind in out and f.get("geometry"):
            props.setdefault("id", f"{kind}-{i}")
            out[kind].append(f)
    if not out["area"] and not out["route"]:
        raise PlanError("Draw an event area or a parade route first.")
    return out


def event_times(event: dict, settings: dict) -> dict:
    tz = ZoneInfo(settings.get("timezone") or "America/New_York")
    try:
        d = date.fromisoformat(event["date"])
        st = time.fromisoformat(event["start_time"])
        et = time.fromisoformat(event["end_time"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PlanError("Set the event date, start time and end time.") from exc
    start = datetime.combine(d, st, tz)
    end = datetime.combine(d, et, tz)
    if end <= start:
        end += timedelta(days=1)  # runs past midnight
    if end - start > timedelta(hours=24):
        raise PlanError("Plan events of up to 24 hours; split longer ones into days.")
    report = start - timedelta(minutes=settings["pre_event_minutes"])
    release = end + timedelta(minutes=settings["dispersal_minutes"])
    return {"tz": tz, "date": d, "start": start, "end": end, "report": report, "release": release}


# ---------------------------------------------------------------- factors
def crowd_factors(event: dict, settings: dict, times: dict, active_bars: int) -> tuple[list[dict], float, bool]:
    f: list[dict] = []

    def add(label, value, why=""):
        if value and abs(value - 1.0) > 1e-9:
            f.append({"label": label, "value": round(float(value), 3), "why": why})

    etype = event.get("event_type") or "other"
    add(f"Event type: {etype.replace('_', ' ')}", settings["event_type_factors"].get(etype, 1.0))
    if event.get("alcohol"):
        add("Alcohol served at the event", settings["alcohol_factor"])
    if active_bars:
        v = 1 + min(settings["bar_factor_max"], settings["bar_factor_per_bar"] * active_bars)
        add(f"{active_bars} bar{'s' if active_bars != 1 else ''} open nearby during the event", v,
            "Bars, pubs and nightclubs within reach of the area, open at these hours")
    for c in calendar_factors.day_factor(times["date"], settings):
        add(c["label"], c["value"])
    end_local, start_local = times["end"], times["start"]
    night = end_local.hour >= 21 or end_local.date() > start_local.date()
    if night:
        add("Runs into the night (ends after 9 pm)", settings["night_factor"])
        if start_local.weekday() in (4, 5):
            add("Friday or Saturday night", settings["weekend_night_factor"])
    hist = event.get("incident_history") or "none"
    add(f"Past incidents at this event: {hist}", settings["incident_factors"].get(hist, 1.0))
    threat = event.get("threat_level") or "low"
    add(f"Threat level: {threat}", settings["threat_factors"].get(threat, 1.0))
    if event.get("vip"):
        add("VIP or dignitary attending", settings["vip_factor"],
            "Protection details are planned separately; this covers the extra crowd attention")
    weather = event.get("weather") or "normal"
    add(f"Weather: {weather}", settings["weather_factors"].get(weather, 1.0))
    combined = math.prod(x["value"] for x in f) if f else 1.0
    capped = combined > settings["multiplier_cap"]
    return f, min(combined, settings["multiplier_cap"]), capped


# ---------------------------------------------------------------- roads
def _direction(line: LineString, near: Point | None = None) -> np.ndarray:
    if near is not None and line.length > 2:
        d = line.project(near)
        a = line.interpolate(max(0, d - 10))
        b = line.interpolate(min(line.length, d + 10))
        v = np.array([b.x - a.x, b.y - a.y])
    else:
        c = list(line.coords)
        v = np.array([c[-1][0] - c[0][0], c[-1][1] - c[0][1]])
    n = np.linalg.norm(v)
    return v / n if n else v


def route_crossings(route: LineString, roads_m: list[tuple[dict, LineString]]) -> tuple[list[dict], list]:
    """Places where another road meets or crosses the route; and the route's own streets (name, line)."""
    near = route.buffer(15)
    corridor = route.buffer(20)
    hits, route_streets = [], []
    for road, line in roads_m:
        if not line.intersects(near):
            continue
        along = line.intersection(corridor).length
        touching = line.intersection(near)
        if touching.is_empty:
            continue
        p = route.interpolate(route.project(touching.centroid))
        piece = to_line(line.intersection(route.buffer(35))) or line
        parallel = abs(float(np.dot(_direction(piece), _direction(route, p)))) > 0.87  # within 30 degrees
        if along > 60 or parallel:   # the route's own street (or its continuation past the ends)
            if road["name"]:
                route_streets.append((road["name"], line))
            continue
        hits.append({"pt": p, "name": road["name"], "major": road["major"], "highway": road["highway"]})
    return hits, route_streets




def edge_side(poly, p: Point) -> str:
    """Which side of the area a point on its edge is: 'north edge', 'south-west corner'...
    Measured against the area's extent, so a long, flat area's top edge reads 'north', not 'north-east'."""
    minx, miny, maxx, maxy = poly.bounds
    ax = (p.x - (minx + maxx) / 2) / max(1.0, (maxx - minx) / 2)
    ay = (p.y - (miny + maxy) / 2) / max(1.0, (maxy - miny) / 2)
    ns, ew = ("north" if ay > 0 else "south"), ("east" if ax > 0 else "west")
    if abs(ax) > 0.8 and abs(ay) > 0.8:
        return f"{ns}-{ew} corner"
    return f"{ns} edge" if abs(ay) >= abs(ax) else f"{ew} edge"


def area_closures(poly, roads_m, area_name: str = "") -> list[dict]:
    ring = poly.exterior if poly.geom_type == "Polygon" else unary_union([g.exterior for g in poly.geoms])
    edge = ring.buffer(10)
    hits = []
    for road, line in roads_m:
        if not line.intersects(ring):
            continue
        if line.intersection(edge).length > 60:   # runs along the edge, not into the area
            continue
        inter = line.intersection(ring)
        pts = [inter] if inter.geom_type == "Point" else list(getattr(inter, "geoms", []))
        for p in pts:
            if p.geom_type == "Point":
                hits.append({"pt": p, "name": road["name"], "major": road["major"], "highway": road["highway"],
                             "edge": edge_side(poly, p) + (f" of {area_name}" if area_name else "")})
    return hits


def merge_points(hits: list[dict], dist: float) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for h in hits:
        for g in groups:
            if any(h["pt"].distance(o["pt"]) <= dist for o in g):
                g.append(h)
                break
        else:
            groups.append([h])
    return groups


# ---------------------------------------------------------------- coverage
def _reach(A, rows, n: int) -> np.ndarray:
    """Demand points reached by the chosen candidate rows of sparse matrix A."""
    out = np.zeros(n, dtype=bool)
    for r in rows:
        out[A.indices[A.indptr[r]:A.indptr[r + 1]]] = True
    return out


def _matrix(cand: np.ndarray, dem: np.ndarray, radius: float):
    from scipy.sparse import csr_matrix
    from scipy.spatial import cKDTree

    lists = cKDTree(dem).query_ball_point(cand, r=radius)
    rows = np.repeat(np.arange(len(cand)), [len(x) for x in lists])
    cols = np.concatenate([np.asarray(x, dtype=np.int64) for x in lists]) if len(rows) else np.zeros(0, np.int64)
    A = csr_matrix((np.ones(len(cols), dtype=np.float64), (rows, cols)), shape=(len(cand), len(dem)))
    A.sort_indices()
    return A


def solve_cover(cand: np.ndarray, dem: np.ndarray, w: np.ndarray, pre: np.ndarray, radius: float,
                target: float, use_solver: bool, seconds: float, must: np.ndarray | None = None) -> dict:
    """Fewest candidate points so that `target` of the demand weight is within `radius`
    and every `must` point (a barricade) is within reach of someone."""
    n = len(dem)
    total = float(w.sum())
    if total <= 0 or len(cand) == 0 or n == 0:
        return {"chosen": [], "method": "none", "optimal": True, "covered": 1.0}
    must = np.zeros(n, dtype=bool) if must is None else must
    goal = target * total
    A = _matrix(cand, dem, radius)
    reachable = np.asarray(A.sum(axis=0)).ravel() > 0
    must = must & reachable & ~pre

    def done(cov):
        return float(w[cov].sum()) >= goal - 1e-9 and not (must & ~cov).any()

    if done(pre):
        return {"chosen": [], "method": "none", "optimal": True, "covered": float(w[pre].sum()) / total}

    # Greedy (barricades first, then weighted ground), then drop any post that became redundant.
    covered = pre.copy()
    chosen: list[int] = []
    while not done(covered):
        gains = A @ (w * ~covered)
        if (must & ~covered).any():
            gains = gains + 1e6 * (A @ (must & ~covered).astype(float))
        best = int(np.argmax(gains))
        if gains[best] <= 1e-9:
            break
        chosen.append(best)
        covered |= _reach(A, [best], n)
    own = {c: float(w[_reach(A, [c], n) & ~pre].sum()) for c in chosen}
    for c in sorted(chosen, key=lambda c: own[c]):
        rest = [k for k in chosen if k != c]
        if done(pre | _reach(A, rest, n)):
            chosen = rest
    greedy = chosen
    result = {"chosen": greedy, "method": "greedy", "optimal": False, "lower_bound": None}

    if use_solver and len(greedy) > 1:
        try:
            result = _milp(A, w, pre, goal, must, greedy, seconds) or result
        except Exception:  # solver trouble never blocks a plan; greedy stands
            pass
    result["covered"] = float(w[pre | _reach(A, result["chosen"], n)].sum()) / total
    return result


def _milp(A, w, pre, goal, must, greedy, seconds):
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_matrix, hstack, identity, vstack

    reachable = np.asarray(A.sum(axis=0)).ravel() > 0
    di = np.where(~pre & reachable)[0]
    sub_d = A[:, di]
    ci = np.where(np.asarray(sub_d.sum(axis=1)).ravel() > 0)[0]
    sub = sub_d[ci]
    need = goal - float(w[pre].sum())
    nc, nd = len(ci), len(di)
    # rows: y_d - sum_c a_cd x_c <= 0  (ground only counts when a chosen post reaches it)
    m1 = hstack([-coo_matrix(sub.T), identity(nd)])
    m2 = hstack([coo_matrix((1, nc)), coo_matrix(w[di].reshape(1, -1))])
    M = vstack([m1, m2]).tocsr()
    lb = np.concatenate([np.full(nd, -np.inf), [need]])
    ub = np.concatenate([np.zeros(nd), [np.inf]])
    c = np.concatenate([np.ones(nc), np.zeros(nd)])
    integrality = np.concatenate([np.ones(nc), np.zeros(nd)])
    y_lb = must[di].astype(float)                 # a barricade must be watched: y = 1
    res = milp(c, constraints=LinearConstraint(M, lb, ub), integrality=integrality,
               bounds=Bounds(np.concatenate([np.zeros(nc), y_lb]), np.ones(nc + nd)),
               options={"time_limit": float(seconds), "disp": False})
    if res.x is None:
        return None
    chosen = [int(ci[k]) for k in np.where(res.x[:nc] > 0.5)[0]]
    cov = pre | _reach(A, chosen, len(w))
    if float(w[cov].sum()) < goal - 1e-6 or (must & ~cov).any() or len(chosen) > len(greedy):
        return None
    bound = getattr(res, "mip_dual_bound", None)
    return {"chosen": chosen, "method": "milp", "optimal": res.status == 0,
            "lower_bound": math.ceil(bound - 1e-6) if bound is not None and np.isfinite(bound) else None,
            "greedy_count": len(greedy)}


def max_cover(cand: np.ndarray, dem: np.ndarray, w: np.ndarray, pre: np.ndarray, radius: float,
              budget: int) -> dict:
    """The `budget` posts that reach the most (weighted) ground not already watched."""
    n = len(dem)
    total = float(w.sum()) or 1.0
    if budget <= 0 or len(cand) == 0 or n == 0:
        return {"chosen": [], "method": "budget", "covered": float(w[pre].sum()) / total}
    A = _matrix(cand, dem, radius)
    covered, chosen = pre.copy(), []
    for _ in range(budget):
        gains = A @ (w * ~covered)
        best = int(np.argmax(gains))
        if gains[best] <= 1e-9:
            break
        chosen.append(best)
        covered |= _reach(A, [best], n)
    return {"chosen": chosen, "method": "budget", "optimal": False, "covered": float(w[covered].sum()) / total}


# ---------------------------------------------------------------- organisation
SECTOR_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"   # no I or O: they read as 1 and 0 on a radio log
BARRIER_LEVELS = ("none", "major", "route", "all")


def radio_channels(s: dict) -> list[str]:
    raw = s.get("radio_channels") or ""
    return [c.strip()[:40] for c in raw.replace(";", ",").split(",") if c.strip()][:30]


def assign_sectors(posts: list[Post], supervisors: int, routes, zones, radius: float, s: dict) -> list[dict]:
    """Split the staffed posts into one sector per supervisor (ICS divisions), each a stretch of the
    route or a slice of an area, with about the same number of officers. Barricades join the sector of
    the officer who watches them. The first radio channel is command; sectors take the rest in turn."""
    staffed = [p for p in posts if p.officers + p.extra > 0]
    if not staffed or supervisors <= 0:
        return []
    k = max(1, min(supervisors, len(staffed), len(SECTOR_LETTERS)))
    near_route = max(60.0, radius * 1.5)

    def order(p: Post):
        pt = Point(p.x, p.y)
        best = None
        for ri, (_, line, _) in enumerate(routes):
            d = line.distance(pt)
            if d <= near_route and (best is None or d < best[0]):
                best = (d, ri, line.project(pt))
        if best:
            return (0, best[1], best[2])                       # along the route, start to finish
        placed = [(z["ground"].distance(pt), z) for z in zones if z["ground"] is not None]
        if placed:
            _, z = min(placed, key=lambda t: t[0])
            c = z["ground"].centroid
            return (1, z["index"], (math.degrees(math.atan2(p.x - c.x, p.y - c.y)) + 360) % 360)  # clockwise
        return (2, 0, 0.0)

    ordered = sorted(staffed, key=order)
    for i, p in enumerate(ordered):
        p.meta["order"] = i
    total = sum(p.officers + p.extra for p in ordered)
    groups: list[list[Post]] = [[] for _ in range(k)]
    acc = 0
    for p in ordered:
        n = p.officers + p.extra
        groups[min(k - 1, int((acc + n / 2) * k / total))].append(p)
        acc += n
    groups = [g for g in groups if g]
    chans = radio_channels(s)
    sectors = []
    for i, g in enumerate(groups):
        letter = SECTOR_LETTERS[i]
        n = sum(p.officers + p.extra for p in g)
        for p in g:
            p.meta["sector"] = letter
        radio = chans[1 + i % (len(chans) - 1)] if len(chans) > 1 else (chans[0] if chans else None)
        sectors.append({"id": letter, "name": f"Sector {letter}", "officers": n, "posts": [p.id for p in g],
                        "first": g[0].name, "last": g[-1].name, "radio": radio,
                        "x": sum(p.x * (p.officers + p.extra) for p in g) / n,
                        "y": sum(p.y * (p.officers + p.extra) for p in g) / n})
    for p in posts:
        if p.officers + p.extra <= 0:
            watcher = min(staffed, key=lambda q: math.hypot(q.x - p.x, q.y - p.y))
            p.meta["sector"], p.meta["order"] = watcher.meta.get("sector"), watcher.meta["order"] + 0.5
    for sc in sectors:
        sc["barricades"] = sum(1 for p in posts if p.officers + p.extra <= 0 and p.meta.get("sector") == sc["id"])
    return sectors


def radio_plan(s: dict, sectors: list[dict]) -> dict | None:
    """ICS 205 in short: who talks on which channel. None when the department has not listed channels."""
    chans = radio_channels(s)
    if not chans:
        return None
    return {"command": chans[0],
            "rows": [{"use": "Command, supervisors and the station", "channel": chans[0]}]
            + [{"use": sc["name"], "channel": sc["radio"]} for sc in sectors]}


def vehicle_barriers(posts: list[Post], s: dict, event: dict, routes, attendance: float) -> dict:
    """What closes each road: a block vehicle (DPW truck, plow, water-filled barrier) or barricades.
    After vehicle-ramming attacks on crowds (Waukesha's parade in 2021), CISA's Vehicle Ramming Action
    Guide recommends blocking vehicle access to the crowd; elevated or high threat raises the level."""
    level = s.get("block_vehicles_at") or "major"
    level = level if level in BARRIER_LEVELS else "major"
    raised = False
    if level not in ("none", "all") and (event.get("threat_level") or "low") in ("elevated", "high"):
        level, raised = BARRIER_LEVELS[BARRIER_LEVELS.index(level) + 1], True
    closures = [p for p in posts if (p.source == "auto" and p.type in ("traffic", "barricade"))
                or p.meta.get("closure")]
    block = 0
    for p in closures:
        major, on_route = bool(p.meta.get("major")), p.meta.get("why") == "route crossing"
        use = level == "all" or (level == "route" and (on_route or major)) or (level == "major" and major)
        p.meta["barrier"] = "block vehicle" if use else "barricades"
        block += bool(use)
    per = max(0, int(s.get("barricades_per_closure") or 0))
    where = {"major": "the major-road closures", "route": "every closure on the route and every major road",
             "all": "every closure", "none": ""}[level]
    out = {"closures": len(closures), "block_vehicles": block, "barricades": len(closures) * per,
           "level": level, "raised_for_threat": raised}
    parts = [f"{len(closures)} road closure{'s' if len(closures) != 1 else ''}"]
    if block:
        parts.append(f"{block} block vehicle{'s' if block != 1 else ''} (DPW trucks, plows or water-filled "
                     f"barriers) at {where}" + (" (raised for the threat level)" if raised else ""))
    if per:
        parts.append(f"{out['barricades']} barricades ({per} per closure)")
    out["summary"] = "Closures: " + "; ".join(parts) + "."
    soft = [p for p in closures if p.meta["barrier"] == "barricades" and p.meta.get("why") == "route crossing"]
    if soft and routes and attendance >= 1000 and level in ("none", "major"):
        out["warning"] = (f"{len(soft)} closed side street{'s' if len(soft) != 1 else ''} on the route "
                          f"{'have' if len(soft) != 1 else 'has'} barricades only, so a car could drive through "
                          "into the crowd. CISA's vehicle-ramming guidance: a block vehicle or rated barrier where "
                          "traffic can reach the route (Settings: Block vehicles at).")
    return out


def cost_estimate(posts: list[Post], s: dict, times: dict, shifts: int, supervisors: int, command: int,
                  relief: int, floaters: int, lead: timedelta) -> dict:
    """Hours by rank, and a cost when the department has entered hourly rates."""
    minimum = float(s.get("minimum_billable_hours") or 0)

    def person_hours(a, b):            # each shift block is one person, paid at least the minimum
        return max((b - a).total_seconds() / 3600 / shifts, minimum) * shifts

    hours = {"officer": 0.0, "supervisor": 0.0, "command": 0.0}
    for p in posts:
        if p.officers + p.extra:
            hours["officer"] += (p.officers + p.extra) * person_hours(*p.meta["window"])
    hours["officer"] += relief * person_hours(times["start"], times["end"])
    hours["officer"] += floaters * person_hours(times["start"] - lead, times["release"])
    hours["supervisor"] += supervisors * person_hours(times["report"], times["release"])
    hours["command"] += command * person_hours(times["report"], times["release"])
    rates = {k: float((s.get("hourly_rates") or {}).get(k) or 0) for k in hours}
    estimate = round(sum(hours[k] * rates[k] for k in hours), 2) if any(rates.values()) else None
    return {"hours": {k: round(v, 2) for k, v in hours.items()}, "total_hours": round(sum(hours.values()), 2),
            "rates": rates, "estimate": estimate, "minimum_hours": minimum}


# ---------------------------------------------------------------- main
def compute(fc: dict, event: dict, settings: dict, ctx: dict | None, *, excluded_venues=(),
            use_solver: bool = True, solver_seconds: float = 8.0, with_range: bool = True,
            attendance_override: float | None = None) -> dict:
    feats = _features(fc)
    times = event_times(event, settings)
    frame = frame_for(feats["area"] + feats["route"])
    warnings: list[str] = []
    s = settings

    # --- geometry
    half_w, depth = s["road_half_width_m"], s["spectator_depth_m"]
    areas = []
    for f in feats["area"]:
        poly = to_polygon(frame.to_m(shape(f["geometry"])))
        if poly is not None and poly.area > 1:
            areas.append((f, poly))
    routes = []
    for f in feats["route"]:
        line = to_line(frame.to_m(shape(f["geometry"])))
        if line is not None and line.length > 5:
            d = float(f["properties"].get("spectator_depth_m") or depth)
            routes.append((f, line, d))
    if not areas and not routes:
        raise PlanError("The drawn shapes are too small. Draw the area or route again.")
    area_union = unary_union([p for _, p in areas]) if areas else None
    strips = [line.buffer(half_w + d) for _, line, d in routes]
    route_zone = unary_union(strips) if strips else None
    spectator = unary_union([line.buffer(half_w + d).difference(line.buffer(half_w)) for _, line, d in routes]) \
        if routes else None
    drawn = unary_union([g for g in (area_union, route_zone) if g is not None])
    route_len = sum(line.length for _, line, _ in routes)

    # --- roads
    osm_ok = bool(ctx and ctx.get("available", True) and ctx.get("venues") is not None)
    roads_m = []
    if osm_ok:
        for r in (ctx or {}).get("roads") or []:
            line = LineString([frame.xy(lng, lat) for lng, lat in r["coords"]])
            if line.length > 0:
                roads_m.append((r, line))
    elif routes or any(f["properties"].get("close_roads") for f, _ in areas):
        warnings.append("Road data was not available, so crossings and closures were not counted. "
                        "Add traffic posts by hand or try again.")

    # --- places (OpenStreetMap + planner's hotspots)
    venue_zone = drawn.buffer(s["venue_buffer_m"])
    excluded = set(excluded_venues or ())
    places = []
    for v in (ctx or {}).get("venues") or []:
        if v["id"] in excluded:
            continue
        x, y = frame.xy(v["lng"], v["lat"])
        if not venue_zone.contains(Point(x, y)):
            continue
        share = time_share(v["category"], times["start"], times["end"])
        places.append({**v, "x": x, "y": y, "share": share,
                       "weight": round(base_weight(v["category"], s) * share, 3),
                       "source": v.get("source", "openstreetmap")})
    for f in feats["hotspot"]:
        lng, lat = f["geometry"]["coordinates"][:2]
        x, y = frame.xy(lng, lat)
        wgt = max(0.0, min(5.0, float(f["properties"].get("weight") or 3)))
        places.append({"id": f["properties"]["id"], "name": f["properties"].get("name") or "Marked hotspot",
                       "category": "hotspot", "lat": lat, "lng": lng, "x": x, "y": y, "share": 1.0,
                       "weight": wgt, "source": "planner", "note": f["properties"].get("note") or ""})
    for p in places:
        p["inside"] = bool(drawn.buffer(1).contains(Point(p["x"], p["y"])))
        p["distance_m"] = 0 if p["inside"] else round(drawn.distance(Point(p["x"], p["y"])))
    active_bars = sum(1 for p in places if p["category"] == "bar" and p["share"] >= 0.99)
    hospitals = [p for p in places if p["category"] == "hospital"]

    # --- each event area: the ground people use (streets and busy places, not yards and fields),
    # its own crowd, density and reach. Areas are planned one by one so none is left without officers.
    walk = None
    if area_union is not None and s["area_streets_only"] and roads_m:
        near = [line for _, line in roads_m if line.intersects(area_union)]
        busy = [Point(p["x"], p["y"]).buffer(60) for p in places if p["weight"] >= 1.0]
        if near:
            walk = shapely.union_all(np.array(shapely.buffer(np.array(near, dtype=object),
                                                             s["street_watch_m"]).tolist() + busy, dtype=object))
    streets_only = walk is not None
    zones: list[dict] = []
    taken = route_zone                    # ground already planned for: the route, then earlier areas
    seen_names: dict[str, int] = {}
    for i, (f, poly) in enumerate(areas):
        ground = poly.difference(taken) if taken is not None else poly
        taken = poly if taken is None else taken.union(poly)
        if walk is not None:
            ground = ground.intersection(walk)
        name = (f["properties"].get("name") or "Event area").strip()[:60] or "Event area"
        seen_names[name] = seen_names.get(name, 0) + 1
        if seen_names[name] > 1:
            name = f"{name} {seen_names[name]}"
        given = f["properties"].get("crowd")
        given = None if given in (None, "") else max(0.0, float(given))
        standing = 0.0 if ground.is_empty else (ground.area if streets_only else ground.area * s["area_usable_share"])
        zones.append({"index": i, "name": name, "ground": None if ground.is_empty else ground,
                      "standing": standing, "given": given, "poly_m2": poly.area})
        if poly.area > 1_000_000:
            warnings.append(f"{name} is {poly.area / 1e6:.1f} km², most of a town. Officers are placed where "
                            "people gather; draw only the streets and spaces the event uses for a tighter plan.")
    area_ground = unary_union([z["ground"] for z in zones if z["ground"] is not None]) if zones else None
    if area_ground is not None and area_ground.is_empty:
        area_ground = None
    coverage_area = unary_union([g for g in (route_zone, area_ground) if g is not None])
    if coverage_area.is_empty:
        coverage_area = drawn
    area_standing = sum(z["standing"] for z in zones)
    route_standing = 0.0 if spectator is None else \
        (spectator.difference(area_union).area if area_union is not None else spectator.area)
    crowd_area = area_standing + route_standing

    # --- crowd: the event's figure, the areas' own figures, or an estimate; then shared out
    density_level = event.get("crowd_density") or "moderate"
    entered = event.get("expected_attendance")
    entered = None if entered in (None, "") else max(0.0, float(entered))   # 0 is a figure: nobody expected
    given_total = sum(z["given"] for z in zones if z["given"] is not None)
    open_standing = sum(z["standing"] for z in zones if z["given"] is None) + route_standing
    if entered is not None:
        attendance = float(entered)
        source = "entered"
        if given_total > attendance:
            warnings.append(f"The areas' own crowd figures add up to {given_total:,.0f}, more than the event's "
                            f"{attendance:,.0f}; the plan uses {given_total:,.0f}.")
            attendance = given_total
        rest = attendance - given_total

        def share(standing):
            return rest * standing / open_standing if open_standing > 0 else 0.0
    else:
        def share(standing):
            return min(standing, 50_000.0) * DENSITY.get(density_level, 1.0)
    for z in zones:
        z["crowd"] = z["given"] if z["given"] is not None else share(z["standing"])
    route_crowd = share(route_standing) if routes else 0.0
    if entered is None:
        attendance = sum(z["crowd"] for z in zones) + route_crowd
        estimated_any = bool(routes) or any(z["given"] is None for z in zones)
        source = "estimated" if estimated_any else "area figures"
        if estimated_any:
            warnings.append("Attendance is estimated from the drawing and crowd density. Enter the expected crowd "
                            "(or each area's own) if you have it: permit, ticket count, last year's figure.")
    scale = 1.0
    if attendance_override is not None:
        scale = float(attendance_override) / attendance if attendance > 0 else 0.0
        source = "scenario"
    elif event.get("weather") == "rain":
        scale = s["rain_attendance_share"]
    attendance *= scale
    route_crowd *= scale
    for z in zones:
        z["crowd"] *= scale
    known = source in ("entered", "scenario", "area figures")

    def level_for(crowd, standing, crowd_known):
        if not crowd_known or standing <= 0:
            return density_level
        d = crowd / standing
        return "light" if d < 0.75 else ("moderate" if d < 1.5 else "dense")

    def crowd_warning(crowd, standing, where):
        d = crowd / standing if standing > 0 else 0.0
        if d >= 4.0:
            warnings.append(f"About {d:.1f} people per square metre {where}: very dense. Check the drawing "
                            "(it may be too small) and the crowd safety plan.")
        elif d >= 2.0:
            warnings.append(f"About {d:.1f} people per square metre {where}: a dense crowd. Plan crowd-safety measures.")

    implied = attendance / crowd_area if crowd_area > 0 else 0.0
    route_level = level_for(route_crowd, route_standing, known)
    if routes:
        crowd_warning(route_crowd, route_standing, "along the route" if zones else "in the standing space drawn")
    for z in zones:
        z["level"] = level_for(z["crowd"], z["standing"], known or z["given"] is not None)
        crowd_warning(z["crowd"], z["standing"], f"in {z['name']}")
    density_level = level_for(attendance, crowd_area, known)

    factors, factor, capped = crowd_factors(event, s, times, active_bars)
    if capped:
        warnings.append(f"Factors multiply to more than the cap of {s['multiplier_cap']}; the cap is used. "
                        "An event this demanding needs a commander's own assessment.")
    risk_reach = min(1.15, max(0.7, factor ** -0.5)) if s["risk_shrinks_reach"] else 1.0

    def reach(level):
        return s["foot_post_radius_m"] * RADIUS_FACTOR.get(level, 1.0) * risk_reach

    radius = reach(route_level if routes else density_level)
    for z in zones:
        z["radius"] = reach(z["level"])

    posts: list[Post] = []
    for f in feats["post"]:
        lng, lat = f["geometry"]["coordinates"][:2]
        x, y = frame.xy(lng, lat)
        ptype = f["properties"].get("post_type") or "fixed"
        officers = max(0, int(f["properties"].get("officers") or 1))
        posts.append(Post(id=f"planner:{f['properties']['id']}", type=ptype,
                          name=f["properties"].get("name") or {"traffic": "Traffic post", "entry": "Entry point",
                                                               "command_post": "Command post"}.get(ptype, "Fixed post"),
                          x=x, y=y, officers=officers, reason="Placed by the planner", source="planner",
                          cover_r=radius * (s["traffic_post_coverage_share"] if ptype == "traffic" else 1.0)
                          if officers else 0.0))
    manual_pts = [Point(p.x, p.y) for p in posts]

    traffic_hits, route_streets = [], []
    for f, line, _ in routes:
        hits, own = route_crossings(line, roads_m)
        traffic_hits += [{**h, "why": "route"} for h in hits]
        route_streets += own
    route_names = {n for n, _ in route_streets}
    closed_areas = [(f, poly) for f, poly in areas if f["properties"].get("close_roads")]
    inside_closed = unary_union([poly for _, poly in closed_areas]).buffer(-3) if closed_areas else None
    for f, poly in closed_areas:
        for h in area_closures(poly, roads_m, f["properties"].get("name") or ""):
            if not inside_closed.contains(h["pt"]):   # a road between two closed areas stays inside the event
                traffic_hits.append({**h, "why": "closure"})
    for i, g in enumerate(merge_points(traffic_hits, CROSSING_MERGE_M)):
        pt = MultiPoint([h["pt"] for h in g]).centroid
        if any(pt.distance(m) <= MANUAL_OVERRIDE_M for m in manual_pts):
            continue  # the planner's own post here wins
        major = any(h["major"] for h in g)
        names = sorted({h["name"] for h in g if h["name"] and h["name"] not in route_names}) or \
            sorted({h["name"] for h in g if h["name"]})
        on = ""
        if any(h["why"] == "route" for h in g) and route_streets:
            dist, nm = min((ln.distance(pt), nm) for nm, ln in route_streets)
            on = nm if dist <= 30 and nm not in names else ""
        label = (f"{on} at {' / '.join(names)}" if on and names else (" / ".join(names) or "Unnamed road"))
        if not on and all(h["why"] == "closure" for h in g):
            label += f" — {g[0]['edge']}"
        officers = s["major_crossing_officers"] if major else s["minor_crossing_officers"]
        kind = "route crossing" if any(h["why"] == "route" for h in g) else "road into the event area"
        cls = "major road" if major else "side street"
        posts.append(Post(id=f"traffic:{i}", type="traffic" if officers else "barricade", name=label[:80],
                          x=pt.x, y=pt.y, officers=officers,
                          reason=f"Closure at a {kind} ({cls})" + ("" if officers else " — barricade, no officer"),
                          cover_r=radius * s["traffic_post_coverage_share"] if officers else 0.0,
                          meta={"major": major, "why": kind}))

    if s["route_end_posts"] > 0:
        end_text = {"staging": ("Staging", "Parade forms up here: units, floats and spectators arriving"),
                    "dispersal": ("Dispersal", "Parade breaks up here: units leaving, crowd moving out"),
                    "both": ("Staging and dispersal", "Parade forms up and breaks up here (the route is a loop)")}
        for f, line, _ in routes:
            nm = f["properties"].get("name") or "parade route"
            first, last = Point(line.coords[0]), Point(line.coords[-1])
            ends = [("both", first)] if first.distance(last) <= CROSSING_MERGE_M else \
                [("staging", first), ("dispersal", last)]
            for which, pt in ends:
                if any(pt.distance(m) <= MANUAL_OVERRIDE_M for m in manual_pts):
                    continue
                label, reason = end_text[which]
                officers, x, y, name, meta = s["route_end_posts"], pt.x, pt.y, f"{label} — {nm}", {"end": which}
                # An end on a closed crossing: one post holds both, so the map shows one marker there.
                near = min(((pt.distance(Point(q.x, q.y)), q) for q in posts
                            if q.source == "auto" and q.type in ("traffic", "barricade")),
                           default=(1e9, None), key=lambda t: t[0])
                if near[0] <= CROSSING_MERGE_M:
                    q = near[1]
                    posts.remove(q)
                    officers += q.officers
                    x, y, name = q.x, q.y, f"{label} — {q.name}"
                    reason += (f"; also holds the closure at {q.name}"
                               + (f" ({q.officers} officers for the major road)" if q.officers else ""))
                    meta.update(closure=q.name, closure_officers=q.officers, major=q.meta.get("major"),
                                why=q.meta.get("why"))
                ptype = "dispersal" if which == "dispersal" else "staging"
                posts.append(Post(id=f"{ptype}:{f['properties']['id']}", type=ptype, name=name[:80], x=x, y=y,
                                  officers=officers, cover_r=radius, reason=reason, meta=meta))

    # busy places that earn their own post
    scored = [p for p in places if p["weight"] > 0]
    parent = list(range(len(scored)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(scored)):
        for j in range(i + 1, len(scored)):
            if math.hypot(scored[i]["x"] - scored[j]["x"], scored[i]["y"] - scored[j]["y"]) <= s["cluster_radius_m"]:
                parent[root(i)] = root(j)
    clusters: dict[int, list[dict]] = {}
    for i, p in enumerate(scored):
        clusters.setdefault(root(i), []).append(p)
    cluster_out = []
    for k, members in enumerate(sorted(clusters.values(), key=lambda m: -sum(p["weight"] for p in m))):
        score = sum(p["weight"] for p in members)
        wsum = score or 1.0
        cx = sum(p["x"] * p["weight"] for p in members) / wsum
        cy = sum(p["y"] * p["weight"] for p in members) / wsum
        names = [p["name"] or CATEGORY_LABELS[p["category"]] for p in members]
        cluster_out.append({"score": round(score, 2), "names": names, "posted": False})
        for p in members:
            p["cluster"] = k
        if score < s["hotspot_post_threshold"]:
            continue
        pt = Point(cx, cy)
        near = [q for q in posts if q.type not in ("traffic", "barricade") and pt.distance(Point(q.x, q.y)) <= 40]
        listing = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
        if near:
            near[0].reason += f"; also watches {listing}"
            continue
        cluster_out[-1]["posted"] = True
        posts.append(Post(id=f"hotspot:{k}", type="hotspot", name=f"Busy spot — {names[0]}"[:80], x=cx, y=cy,
                          officers=s["officers_per_foot_post"], cover_r=radius,
                          reason=f"{listing} (score {score:.1f}, posts start at {s['hotspot_post_threshold']:g})",
                          weight=1 + score))

    # --- coverage: the fewest foot posts, placed where one officer watches the most
    spacing_d = max(12.0, radius / 3)
    spacing_c = max(15.0, min([radius] + [z["radius"] for z in zones]) / 2)
    empty = np.zeros((0, 2))

    def weights(pts: np.ndarray) -> np.ndarray:
        w = np.ones(len(pts))
        if scored and len(pts):
            pv = np.array([[p["x"], p["y"]] for p in scored])
            pw = np.array([p["weight"] for p in scored])
            dist = np.sqrt(((pts[:, None, :] - pv[None, :, :]) ** 2).sum(axis=2))
            w = w + (falloff(dist) * pw[None, :]).sum(axis=1)
        return w

    def watched(pts: np.ndarray, spots: list[tuple[float, float, float]]) -> np.ndarray:
        out = np.zeros(len(pts), dtype=bool)
        for x, y, r in spots:
            if r > 0 and len(pts):
                out |= ((pts[:, 0] - x) ** 2 + (pts[:, 1] - y) ** 2) <= r * r
        return out

    cand_parts = [grid_points(coverage_area, spacing_c, 2500)]
    cand_parts += [points_along(line, spacing_c, (half_w + 2, -(half_w + 2))) for _, line, _ in routes]
    corners = {}
    for _, line in roads_m:                     # street corners: where an officer sees two ways
        for x, y in line.coords:
            key = (round(x / 5), round(y / 5))
            if key not in corners and coverage_area.contains(Point(x, y)):
                corners[key] = (x, y)
    if corners:
        cand_parts.append(np.array(list(corners.values())))
    cand = np.vstack([c for c in cand_parts if len(c)]) if any(len(c) for c in cand_parts) else empty
    fixed_spots = [(p.x, p.y, p.cover_r) for p in posts]

    barricades = [p for p in posts if p.type == "barricade"]
    route_dem = grid_points(route_zone, spacing_d, 4000) if route_zone is not None else empty
    extra_d = [points_along(line, spacing_d, (half_w + d / 2, -(half_w + d / 2))) for _, line, d in routes]
    must_pts = np.array([[p.x, p.y] for p in barricades]) if barricades and s["barricades_must_be_watched"] else empty
    parts = [x for x in [route_dem, *extra_d, must_pts] if len(x)]
    route_dem = np.vstack(parts) if parts else empty
    must = np.zeros(len(route_dem), dtype=bool)
    if len(must_pts):
        must[-len(must_pts):] = True
    if len(route_dem):
        cover_r = solve_cover(cand, route_dem, weights(route_dem), watched(route_dem, fixed_spots), radius,
                              s["coverage_target"], use_solver, solver_seconds, must=must)
    else:
        cover_r = {"chosen": [], "method": "none", "optimal": True, "covered": 1.0}
    route_chosen = list(cover_r["chosen"])

    # Each event area in turn: its own reach, and foot posts capped at what its own crowd needs.
    # Ground the route's posts (or an earlier area's) already watch counts as covered.
    area_info: list[dict] = []
    area_chosen: list[tuple[int, int]] = []          # (candidate, area index)
    spots = fixed_spots + [(cand[c, 0], cand[c, 1], radius) for c in route_chosen]
    for z in zones:
        info = {"name": z["name"], "posts": 0, "crowd": round(z["crowd"]), "given": z["given"] is not None,
                "density_level": z["level"], "radius_m": round(z["radius"]), "budget": 0, "capped": False,
                "uncapped_posts": 0, "covered_share": 1.0, "method": "none", "optimal": True,
                "ground_m2": round(z["ground"].area) if z["ground"] is not None else 0,
                "streets_only": streets_only, "note": None}
        area_info.append(info)
        dem = grid_points(z["ground"], max(12.0, z["radius"] / 3), 4000) if z["ground"] is not None else empty
        if not len(dem):
            info["note"] = "no streets or busy places inside it to cover"
            continue
        if z["crowd"] <= 0:
            info["note"] = "no crowd expected here"
            continue
        w_a = weights(dem)
        pre_a = watched(dem, spots)
        budget = max(1, math.ceil(z["crowd"] * factor / s["attendees_per_officer"]))
        quick = solve_cover(cand, dem, w_a, pre_a, z["radius"], s["coverage_target"], False, 0)
        if len(quick["chosen"]) > budget:
            res, capped_area = max_cover(cand, dem, w_a, pre_a, z["radius"], budget), True
        else:
            res = solve_cover(cand, dem, w_a, pre_a, z["radius"], s["coverage_target"], use_solver,
                              solver_seconds) if len(quick["chosen"]) > 1 else quick
            capped_area = False
        taken_c = set(route_chosen) | {c for c, _ in area_chosen}
        new = [c for c in res["chosen"] if c not in taken_c]
        area_chosen += [(c, z["index"]) for c in new]
        spots += [(cand[c, 0], cand[c, 1], z["radius"]) for c in new]
        info.update(posts=len(new), budget=budget, capped=capped_area, uncapped_posts=len(quick["chosen"]),
                    covered_share=round(res["covered"], 3), method=res["method"], optimal=bool(res.get("optimal")))
        if not new and not quick["chosen"]:
            info["note"] = "already within reach of the posts nearby"

    def street_near(x, y) -> str:
        pt = Point(x, y)
        best = min(((line.distance(pt), r["name"]) for r, line in roads_m if r["name"]), default=(1e9, ""))
        return best[1] if best[0] <= 40 else ""

    def place_near(x, y) -> str:
        best = min(((math.hypot(p["x"] - x, p["y"] - y), p["name"]) for p in places if p["name"]),
                   default=(1e9, ""))
        return best[1] if best[0] <= 35 else ""

    chosen_all = [(c, None) for c in route_chosen] + area_chosen
    for n, (c, zi) in enumerate(chosen_all, start=1):
        x, y = float(cand[c, 0]), float(cand[c, 1])
        street, place = street_near(x, y), place_near(x, y)
        label = f"Foot post {n}" + (f" — {street}" if street else "") + (f" near {place}" if place else "")
        wt = 1.0
        if scored:
            wt += float(sum(falloff(math.hypot(p["x"] - x, p["y"] - y)) * p["weight"] for p in scored))
        r = radius if zi is None else zones[zi]["radius"]
        near_b = [b.name.split(" at ")[-1] for b in barricades if math.hypot(b.x - x, b.y - y) <= r]
        if zi is None and routes:
            why, zone = f"Watches this stretch of the route within {r:.0f} m", "route"
        elif zi is None:       # no route: placed so every barricaded street into a closed area is watched
            why, zone = f"Keeps the barricaded streets within {r:.0f} m in sight", "barricades"
        else:
            why = f"Placed where one officer reaches the most people and busy places in {zones[zi]['name']} ({r:.0f} m)"
            zone = f"area:{zi}"
        if near_b:
            why += f"; watches the barricade{'s' if len(near_b) > 1 else ''} at {', '.join(near_b[:3])}"
        posts.append(Post(id=f"foot:{n}", type="foot", name=label[:80], x=x, y=y,
                          officers=s["officers_per_foot_post"], cover_r=r, weight=wt, reason=why,
                          meta={"zone": zone}))

    # --- people
    posted = sum(p.officers for p in posts)
    crowd_needed = math.ceil(attendance * factor / s["attendees_per_officer"]) if attendance > 0 else 0
    extra = reserve = 0
    if s["crowd_ratio_floor"] and crowd_needed > posted:
        extra = crowd_needed - posted
        targets = sorted([p for p in posts if p.type in ("foot", "hotspot", "staging", "dispersal")],
                         key=lambda p: -p.weight)
        left = extra
        while left and targets:          # round-robin, busiest first, at most 2 added per post
            moved = False
            for p in targets:
                if left and p.extra < 2:
                    p.extra += 1
                    left -= 1
                    moved = True
            if not moved:
                break
        reserve = left

    station = None
    if s.get("station_lat") is not None and s.get("station_lng") is not None:
        sx, sy = frame.xy(float(s["station_lng"]), float(s["station_lat"]))
        station = {"name": s.get("station_name") or "the police station", "lat": float(s["station_lat"]),
                   "lng": float(s["station_lng"]), "distance_m": round(drawn.distance(Point(sx, sy)))}
    backup = bool(s["standby_at_station"]) and (station is None or station["distance_m"] <= s["standby_reach_m"])
    if s["standby_at_station"] and station and not backup:
        warnings.append(f"{station['name']} is {station['distance_m'] / 1000:.1f} km from the event, beyond the "
                        f"{s['standby_reach_m'] / 1000:.1f} km standby reach, so the detail carries a response team.")
    response = 0 if backup else (s["response_team_size"] if attendance >= s["response_team_min_attendance"] else 0)
    static = posted + extra
    field_total = static + response
    duty_hours = (times["release"] - times["report"]).total_seconds() / 3600
    relief = math.ceil(static / s["break_relief_ratio"]) if duty_hours > s["break_relief_after_hours"] and static else 0
    if backup and s["standby_covers_breaks"]:
        relief = 0
    field_on_duty = field_total + relief
    supervisors = max(1, math.ceil(field_on_duty / s["supervisor_span"])) if field_on_duty else 0
    command = 1 if field_on_duty + supervisors >= s["command_threshold"] else 0
    on_duty = field_on_duty + supervisors + command
    shifts = max(1, math.ceil(duty_hours / s["max_shift_hours"]))
    if shifts > 1:
        warnings.append(f"On duty for {duty_hours:.1f} hours, longer than the {s['max_shift_hours']}-hour limit: "
                        f"split into {shifts} shifts, so {on_duty * shifts} people are needed in all.")

    # --- time windows
    lead = timedelta(minutes=s["foot_post_lead_minutes"])
    windows = {
        "traffic": (times["report"], times["release"]), "barricade": (times["report"], times["release"]),
        "entry": (times["report"], times["release"]), "command_post": (times["report"], times["release"]),
        "staging": (times["report"], times["end"]), "dispersal": (times["start"], times["release"]),
        "foot": (times["start"] - lead, times["release"]), "hotspot": (times["start"] - lead, times["release"]),
        "fixed": (times["start"] - lead, times["release"]),
    }
    for p in posts:
        p.meta["window"] = windows.get(p.type, (times["start"] - lead, times["release"]))
        if p.meta.get("end") == "both" or p.meta.get("closure"):   # held from set-up until the crowd is gone
            p.meta["window"] = (times["report"], times["release"])

    sectors = assign_sectors(posts, supervisors, routes, zones, radius, s)
    posts.sort(key=lambda p: (p.meta.get("sector") or "~", p.meta.get("order", 0)))   # sector by sector, in order
    for n, p in enumerate((p for p in posts if p.type == "foot"), start=1):         # number them in that order
        p.name = f"Foot post {n}" + p.name[p.name.index(" —"):] if " —" in p.name else f"Foot post {n}"
    equipment = vehicle_barriers(posts, s, event, routes, attendance)
    cost = cost_estimate(posts, s, times, shifts, supervisors, command, relief, response + reserve, lead)

    # --- explanation
    def ll(x, y):
        lng, lat = frame.lnglat(x, y)
        return round(lat, 6), round(lng, 6)

    groups = {
        "traffic": [p for p in posts if p.type == "traffic" and p.source == "auto"],
        "barricade": [p for p in posts if p.type == "barricade"],
        "ends": [p for p in posts if p.type in ("staging", "dispersal")],
        "hotspot": [p for p in posts if p.type == "hotspot"],
        "planner": [p for p in posts if p.source == "planner"],
        "foot_route": [p for p in posts if p.type == "foot" and p.meta.get("zone") == "route"],
        "foot_barricade": [p for p in posts if p.type == "foot" and p.meta.get("zone") == "barricades"],
        "foot_area": [p for p in posts if p.type == "foot" and str(p.meta.get("zone", "")).startswith("area:")],
    }
    breakdown = []

    def add_line(key, label, count, detail, always=False):
        if count or always:
            breakdown.append({"key": key, "label": label, "count": int(count), "detail": detail})

    def plural(n, word):
        return f"{n} {word}{'' if n == 1 else 's'}"

    tr = groups["traffic"]
    maj = [p for p in tr if p.meta.get("major")]
    add_line("traffic", "Officers at closed intersections", sum(p.officers for p in tr),
             plural(len(tr), "intersection") + (f": {len(maj)} on major roads × {s['major_crossing_officers']}" if maj else "")
             + (f", {len(tr) - len(maj)} side streets × {s['minor_crossing_officers']}" if len(tr) > len(maj) else "")
             + (". They also watch the crowd on their corner" if s["traffic_post_coverage_share"] >= 1 else ""))
    barr = groups["barricade"]
    if barr:
        watched_all = s["barricades_must_be_watched"]
        breakdown.append({"key": "barricade", "label": "Side streets barricaded (no officer)", "count": 0,
                          "detail": plural(len(barr), "barricade")
                          + (f", each within {radius:.0f} m of an officer who watches it" if watched_all else "")})
    held = [p for p in groups["ends"] if p.meta.get("closure")]
    add_line("ends", "Staging and dispersal areas", sum(p.officers for p in groups["ends"]),
             f"{plural(len(groups['ends']), 'post')} × {s['route_end_posts']}"
             + "".join(f"; {p.name.split(' — ')[0].lower()} also holds the closure at {p.meta['closure']}"
                       + (f" (+{p.meta['closure_officers']} for the major road)" if p.meta["closure_officers"] else "")
                       for p in held))
    add_line("hotspot", "Busy places nearby", sum(p.officers for p in groups["hotspot"]),
             f"{plural(len(groups['hotspot']), 'cluster')} of bars, venues or attractions busy enough for "
             "their own officer")
    add_line("planner", "Posts you placed", sum(p.officers for p in groups["planner"]),
             plural(len(groups["planner"]), "post"))
    method = {"milp": "proven fewest" if cover_r.get("optimal") else "best found by the solver in time",
              "greedy": "near-fewest", "none": "the posts above already reach it"}.get(cover_r["method"], "")
    if routes:
        fr = groups["foot_route"]
        add_line("foot_route", "Foot posts along the route", sum(p.officers for p in fr),
                 f"{plural(len(fr), 'post')} so {cover_r['covered'] * 100:.0f}% of the route"
                 + (" and every barricade" if barr and s["barricades_must_be_watched"] else "")
                 + f" is within {radius:.0f} m of an officer ({method})", always=True)
    fb = groups["foot_barricade"]
    add_line("foot_barricade", "Foot posts watching barricaded streets", sum(p.officers for p in fb),
             f"{plural(len(fb), 'post')} so every barricaded street into the area is within {radius:.0f} m of "
             f"an officer ({method})")
    for zi, info in enumerate(area_info):          # one line per event area, so each is accounted for
        fa = [p for p in posts if p.type == "foot" and p.meta.get("zone") == f"area:{zi}"]
        who = f"{info['crowd']:,} people ({'its own figure' if info['given'] else 'share of the event'}), " \
              f"{info['density_level']} crowd, reach {info['radius_m']} m"
        if info["note"]:
            d = f"No foot posts: {info['note']}. {who}"
        elif info["capped"]:
            d = (f"{plural(len(fa), 'post')}, capped at what its crowd needs (1 per {s['attendees_per_officer']} "
                 f"× {factor:.2f} = {info['budget']}) and placed where each reaches the most people and busy "
                 f"places; covering all of it would take {info['uncapped_posts']}. {who}")
        else:
            d = (f"{plural(len(fa), 'post')} put {info['covered_share'] * 100:.0f}% of its "
                 f"{'streets and busy places' if info['streets_only'] else 'ground'} within reach. {who}")
        add_line(f"foot_area:{zi}", f"Foot posts: {info['name']}", sum(p.officers for p in fa), d, always=True)
    add_line("reinforce", "Crowd-size reinforcement", extra,
             f"Department minimum of 1 per {s['attendees_per_officer']}: the crowd needs {crowd_needed}, the posts "
             f"give {posted}" + (f"; {reserve} held in reserve" if reserve else ""))
    if backup:
        where = (f"{station['name']}, {station['distance_m']:,} m away" if station
                 else "the station (set its location in Settings to check the distance)")
        breakdown.append({"key": "backup", "label": "Backup: standby officers at the station", "count": 0,
                          "detail": f"{where}; they answer calls and surges"
                                    + (" and cover breaks" if s["standby_covers_breaks"] else "")
                                    + ", so the detail carries no response team"
                                    + (" or relief officers" if s["standby_covers_breaks"] else "")})
    add_line("response", "Response team", response, f"Mobile unit for calls inside the event (crowds of "
             f"{s['response_team_min_attendance']:,}+)")
    add_line("relief", "Break relief", relief, f"1 per {s['break_relief_ratio']} posted officers for a "
             f"{duty_hours:.1f}-hour detail")
    add_line("supervisors", f"Supervisors ({s['rank_titles']['supervisor']})", supervisors,
             f"1 per {s['supervisor_span']} officers")
    add_line("command", f"Event command ({s['rank_titles']['command']})", command,
             f"Added at {s['command_threshold']}+ people on the detail")

    driver = "crowd" if extra else "placement"
    if driver == "crowd":
        first = (f"Crowd size drives this number: the department minimum of 1 officer per "
                 f"{s['attendees_per_officer']} (× {factor:.2f}) needs {crowd_needed}, more than the {posted} the "
                 "posts need.")
    else:
        first = (f"Placement decides this number: {posted} officers on posts cover the "
                 + ("route, closures and busy spots" if routes else
                    "busy parts of each area" if len(zones) > 1 else "busy parts of the area")
                 + (", and each barricaded side street is watched by an officer nearby" if barr else "")
                 + f". For comparison, a flat 1 officer per {s['attendees_per_officer']} people would call for "
                 f"{crowd_needed}.")
    explanation = [first]
    capped_areas = [a for a in area_info if a["capped"]]
    if capped_areas:
        names = ", ".join(a["name"] for a in capped_areas)
        explanation.append(f"{names} {'is' if len(capped_areas) == 1 else 'are'} bigger than {'its crowd uses' if len(capped_areas) == 1 else 'their crowds use'}, "
                           "so foot posts there are capped at what each crowd needs and placed where they reach the "
                           "most people and places" + ("; standby at the station covers the rest." if backup else "."))
    if risk_reach < 0.999:
        explanation.append(f"Risk factors ({factor:.2f}) bring officers closer together: reach "
                           f"{radius:.0f} m instead of {radius / risk_reach:.0f} m.")
    if places:
        top = sorted(places, key=lambda p: -p["weight"])[:3]
        explanation.append("Busiest places nearby: " + ", ".join(
            f"{p['name'] or CATEGORY_LABELS[p['category']]} ({CATEGORY_LABELS[p['category']].lower()})" for p in top) + ".")
    for h in hospitals[:3]:
        warnings.append(f"Keep emergency access clear to {h['name'] or 'the hospital'}.")

    units = [(p.officers + p.extra, *p.meta["window"]) for p in posts]
    units += [(response + reserve, times["start"] - lead, times["release"]), (relief, times["start"], times["end"])]
    phases = []
    for name, a, b in (("Before (closures, staging)", times["report"], times["start"]),
                       ("During the event", times["start"], times["end"]),
                       ("Dispersal", times["end"], times["release"])):
        n = sum(k for k, ws, we in units if ws < b and we > a)   # anyone on duty at some point in the phase
        phases.append({"name": name, "start": a.isoformat(), "end": b.isoformat(), "officers": n,
                       "with_supervision": n + supervisors + command})

    if equipment["closures"]:
        explanation.append(equipment["summary"])
    if equipment.get("warning"):
        warnings.append(equipment["warning"])

    # every post gets its own name: officers and Muster tell posts apart by it
    seen: dict[str, int] = {}
    for p in posts:
        base = p.name[:74]
        seen[base] = seen.get(base, 0) + 1
        if seen[base] > 1:
            p.name = f"{base} ({seen[base]})"
    by_id = {p.id: p for p in posts}
    for sc in sectors:                    # names are final now
        sc["first"], sc["last"] = by_id[sc["posts"][0]].name, by_id[sc["posts"][-1]].name

    out_posts = []
    for p in posts:
        lat, lng = ll(p.x, p.y)
        a, b = p.meta["window"]
        out_posts.append({"id": p.id, "type": p.type, "name": p.name, "lat": lat, "lng": lng,
                          "officers": p.officers + p.extra, "base_officers": p.officers, "added": p.extra,
                          "reason": p.reason, "radius_m": round(p.cover_r), "source": p.source,
                          "zone": p.meta.get("zone"), "sector": p.meta.get("sector"),
                          "barrier": p.meta.get("barrier"),
                          "report": a.isoformat(), "release": b.isoformat()})
    for sc in sectors:
        sc["lat"], sc["lng"] = ll(sc.pop("x"), sc.pop("y"))

    summary = {
        "on_duty": on_duty, "people_needed": on_duty * shifts, "shifts": shifts,
        "field_officers": field_total + relief, "supervisors": supervisors, "command": command,
        "posted": posted, "crowd_needed": crowd_needed, "reinforcement": extra, "reserve": reserve,
        "response": response, "relief": relief, "barricades": len(groups["barricade"]), "driver": driver,
        "backup_at_station": backup,
    }
    result = {
        "summary": summary,
        "breakdown": breakdown,
        "explanation": explanation,
        "factors": factors,
        "combined_factor": round(factor, 3),
        "factor_capped": capped,
        "crowd": {"attendance": round(attendance), "source": source, "density_level": density_level,
                  "standing_area_m2": round(crowd_area), "coverage_area_m2": round(coverage_area.area),
                  "route_length_m": round(route_len), "people_per_m2": round(implied, 2),
                  "ratio_reference": crowd_needed,
                  # Jacobs method: standing room × density. 2 per m² is a dense crowd, 4 is crush risk.
                  "capacity": {"at_1": round(crowd_area), "at_2": round(crowd_area * 2),
                               "at_4": round(crowd_area * 4)},
                  "zones": ([{"name": "Route", "crowd": round(route_crowd), "standing_m2": round(route_standing),
                              "density_level": route_level}] if routes else [])
                  + [{"name": z["name"], "crowd": round(z["crowd"]), "standing_m2": round(z["standing"]),
                      "density_level": z["level"], "given": z["given"] is not None} for z in zones]},
        "coverage": {"radius_m": round(radius), "risk_reach": round(risk_reach, 3),
                     "method": cover_r["method"], "optimal": bool(cover_r.get("optimal")),
                     "lower_bound": cover_r.get("lower_bound"), "greedy_count": cover_r.get("greedy_count"),
                     "covered_share": round(cover_r["covered"] if routes or not area_info
                                            else min(a["covered_share"] for a in area_info), 3),
                     "target": s["coverage_target"],
                     "foot_posts": len(groups["foot_route"]) + len(groups["foot_area"]) + len(groups["foot_barricade"]),
                     "areas": area_info, "area": area_info[0] if area_info else None},
        "station": station,
        "posts": out_posts,
        "sectors": sectors,
        "radio": radio_plan(s, sectors),
        "equipment": {k: v for k, v in equipment.items() if k not in ("summary", "warning")},
        "cost": cost,
        "places": [{k: p[k] for k in ("id", "name", "category", "lat", "lng", "weight", "share", "source",
                                      "inside", "distance_m")} | {"cluster": p.get("cluster"),
                                                                   "label": CATEGORY_LABELS[p["category"]]}
                   for p in sorted(places, key=lambda p: -p["weight"])],
        "clusters": cluster_out,
        "phases": phases,
        "times": {k: times[k].isoformat() for k in ("report", "start", "end", "release")} |
                 {"timezone": str(times["tz"]), "duty_hours": round(duty_hours, 2)},
        "map_data": {"available": osm_ok, "source": (ctx or {}).get("source"), "roads": len(roads_m)},
        "warnings": warnings,
        "range": None,
    }
    if with_range and attendance > 0 and source != "scenario":
        lo_share, hi_share = (0.75, 1.35) if source == "entered" else (0.6, 1.5)
        lo = compute(fc, event, settings, ctx, excluded_venues=excluded_venues, use_solver=False,
                     with_range=False, attendance_override=attendance * lo_share)["summary"]["on_duty"]
        hi = compute(fc, event, settings, ctx, excluded_venues=excluded_venues, use_solver=False,
                     with_range=False, attendance_override=attendance * hi_share)["summary"]["on_duty"]
        result["range"] = {"low": min(lo, on_duty), "expected": on_duty, "high": max(hi, on_duty),
                           "attendance_low": round(attendance * lo_share),
                           "attendance_high": round(attendance * hi_share)}
    return result
