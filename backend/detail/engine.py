"""The staffing calculation.

    total = posts that must be staffed (traffic, staging, busy places, planner's own)
          + the fewest foot posts that put the area within reach of an officer
          + crowd-size reinforcement, if the crowd needs more people than the posts give
          + response team, break relief, supervisors and command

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
from shapely.geometry import LineString, MultiPoint, Point, shape
from shapely.ops import unary_union

from . import calendar_factors
from .geo import LocalFrame, frame_for, grid_points, points_along, to_line, to_polygon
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


COMPASS = ["east", "north-east", "north", "north-west", "west", "south-west", "south", "south-east"]


def area_closures(poly, roads_m, area_name: str = "") -> list[dict]:
    ring = poly.exterior if poly.geom_type == "Polygon" else unary_union([g.exterior for g in poly.geoms])
    edge = ring.buffer(10)
    centre = poly.centroid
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
                side = COMPASS[round(math.atan2(p.y - centre.y, p.x - centre.x) / (math.pi / 4)) % 8]
                hits.append({"pt": p, "name": road["name"], "major": road["major"], "highway": road["highway"],
                             "edge": f"{side} edge" + (f" of {area_name}" if area_name else "")})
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


def solve_cover(cand: np.ndarray, dem: np.ndarray, w: np.ndarray, pre: np.ndarray, radius: float,
                target: float, use_solver: bool, seconds: float) -> dict:
    """Fewest candidate points so that `target` of the demand weight is within `radius`."""
    from scipy.sparse import csr_matrix
    from scipy.spatial import cKDTree

    total = float(w.sum())
    if total <= 0 or len(cand) == 0:
        return {"chosen": [], "method": "none", "optimal": True, "covered": 1.0}
    goal = target * total
    if float(w[pre].sum()) >= goal - 1e-9:
        return {"chosen": [], "method": "none", "optimal": True, "covered": float(w[pre].sum()) / total}

    lists = cKDTree(dem).query_ball_point(cand, r=radius)
    rows = np.repeat(np.arange(len(cand)), [len(x) for x in lists])
    cols = np.concatenate([np.asarray(x, dtype=np.int64) for x in lists]) if len(rows) else np.zeros(0, np.int64)
    A = csr_matrix((np.ones(len(cols), dtype=np.float64), (rows, cols)), shape=(len(cand), len(dem)))
    A.sort_indices()
    n = len(dem)

    # Greedy, then drop any post that became redundant.
    covered = pre.copy()
    chosen: list[int] = []
    while float(w[covered].sum()) < goal - 1e-9:
        gains = A @ (w * ~covered)
        best = int(np.argmax(gains))
        if gains[best] <= 1e-9:
            break
        chosen.append(best)
        covered |= _reach(A, [best], n)
    own = {c: float(w[_reach(A, [c], n) & ~pre].sum()) for c in chosen}
    for c in sorted(chosen, key=lambda c: own[c]):
        rest = [k for k in chosen if k != c]
        if float(w[pre | _reach(A, rest, n)].sum()) >= goal - 1e-9:
            chosen = rest
    greedy = chosen
    result = {"chosen": greedy, "method": "greedy", "optimal": False, "lower_bound": None}

    if use_solver and len(greedy) > 1:
        try:
            result = _milp(A, w, pre, goal, greedy, seconds) or result
        except Exception:  # solver trouble never blocks a plan; greedy stands
            pass
    result["covered"] = float(w[pre | _reach(A, result["chosen"], n)].sum()) / total
    return result


def _milp(A, w, pre, goal, greedy, seconds):
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_matrix, hstack, identity, vstack

    reachable = np.asarray(A.sum(axis=0)).ravel() > 0
    keep_d = ~pre & reachable
    di = np.where(keep_d)[0]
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
    res = milp(c, constraints=LinearConstraint(M, lb, ub), integrality=integrality,
               bounds=Bounds(np.zeros(nc + nd), np.ones(nc + nd)),
               options={"time_limit": float(seconds), "disp": False})
    if res.x is None:
        return None
    chosen = [int(ci[k]) for k in np.where(res.x[:nc] > 0.5)[0]]
    if float(w[pre | _reach(A, chosen, len(w))].sum()) < goal - 1e-6 or len(chosen) > len(greedy):
        return None
    bound = getattr(res, "mip_dual_bound", None)
    return {"chosen": chosen, "method": "milp", "optimal": res.status == 0,
            "lower_bound": math.ceil(bound - 1e-6) if bound is not None and np.isfinite(bound) else None,
            "greedy_count": len(greedy)}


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
    spectator = unary_union([line.buffer(half_w + d).difference(line.buffer(half_w)) for _, line, d in routes]) \
        if routes else None
    coverage_area = unary_union(([area_union] if area_union else []) + strips)
    crowd_area = (area_union.area * s["area_usable_share"] if area_union else 0.0) + \
        (spectator.difference(area_union).area if spectator is not None and area_union else
         (spectator.area if spectator is not None else 0.0))
    route_len = sum(line.length for _, line, _ in routes)

    # --- places (OpenStreetMap + planner's hotspots)
    venue_zone = coverage_area.buffer(s["venue_buffer_m"])
    excluded = set(excluded_venues or ())
    places = []
    osm_ok = bool(ctx and ctx.get("available", True) and ctx.get("venues") is not None)
    for v in (ctx or {}).get("venues") or []:
        if v["id"] in excluded:
            continue
        x, y = frame.xy(v["lng"], v["lat"])
        if not venue_zone.contains(Point(x, y)):
            continue
        share = time_share(v["category"], times["start"], times["end"])
        places.append({**v, "x": x, "y": y, "share": share,
                       "weight": round(base_weight(v["category"], s) * share, 3), "source": "openstreetmap"})
    for f in feats["hotspot"]:
        lng, lat = f["geometry"]["coordinates"][:2]
        x, y = frame.xy(lng, lat)
        wgt = max(0.0, min(5.0, float(f["properties"].get("weight") or 3)))
        places.append({"id": f["properties"]["id"], "name": f["properties"].get("name") or "Marked hotspot",
                       "category": "hotspot", "lat": lat, "lng": lng, "x": x, "y": y, "share": 1.0,
                       "weight": wgt, "source": "planner", "note": f["properties"].get("note") or ""})
    for p in places:
        p["inside"] = bool(coverage_area.buffer(1).contains(Point(p["x"], p["y"])))
        p["distance_m"] = 0 if p["inside"] else round(coverage_area.distance(Point(p["x"], p["y"])))
    active_bars = sum(1 for p in places if p["category"] == "bar" and p["share"] >= 0.99)
    hospitals = [p for p in places if p["category"] == "hospital"]

    # --- crowd
    density_level = event.get("crowd_density") or "moderate"
    entered = event.get("expected_attendance")
    if attendance_override is not None:
        attendance = float(attendance_override)
        source = "scenario"
    elif entered:
        attendance = float(entered)
        source = "entered"
    else:
        attendance = crowd_area * DENSITY.get(density_level, 1.0)
        source = "estimated"
        warnings.append("Attendance is estimated from the area and crowd density. Enter the expected crowd "
                        "if you have it (permit, ticket count, last year's figure).")
    if (event.get("weather") == "rain") and source != "scenario":
        attendance *= s["rain_attendance_share"]
    implied = attendance / crowd_area if crowd_area > 0 else 0.0
    if source in ("entered", "scenario") and crowd_area > 0:
        density_level = "light" if implied < 0.75 else ("moderate" if implied < 1.5 else "dense")
    if implied >= 4.0:
        warnings.append(f"About {implied:.1f} people per square metre in the standing space drawn: very dense. "
                        "Check the area (it may be too small) and the crowd safety plan.")
    elif implied >= 2.0:
        warnings.append(f"About {implied:.1f} people per square metre: a dense crowd. Plan crowd-safety measures.")

    factors, factor, capped = crowd_factors(event, s, times, active_bars)
    if capped:
        warnings.append(f"Factors multiply to more than the cap of {s['multiplier_cap']}; the cap is used. "
                        "An event this demanding needs a commander's own assessment.")
    radius = s["foot_post_radius_m"] * RADIUS_FACTOR.get(density_level, 1.0)

    # --- roads
    roads_m = []
    if osm_ok:
        for r in (ctx or {}).get("roads") or []:
            line = LineString([frame.xy(lng, lat) for lng, lat in r["coords"]])
            if line.length > 0:
                roads_m.append((r, line))
    elif routes or any(f["properties"].get("close_roads") for f, _ in areas):
        warnings.append("Road data was not available, so crossings and closures were not counted. "
                        "Add traffic posts by hand or try again.")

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
    for f, poly in areas:
        if f["properties"].get("close_roads"):
            traffic_hits += [{**h, "why": "closure"}
                             for h in area_closures(poly, roads_m, f["properties"].get("name") or "")]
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
        for f, line, _ in routes:
            nm = f["properties"].get("name") or "parade route"
            for which, pt in (("staging", Point(line.coords[0])), ("dispersal", Point(line.coords[-1]))):
                if any(pt.distance(m) <= MANUAL_OVERRIDE_M for m in manual_pts):
                    continue
                posts.append(Post(id=f"{which}:{f['properties']['id']}", type=which,
                                  name=f"{'Staging' if which == 'staging' else 'Dispersal'} — {nm}"[:80],
                                  x=pt.x, y=pt.y, officers=s["route_end_posts"], cover_r=radius,
                                  reason=("Parade forms up here: units, floats and spectators arriving"
                                          if which == "staging" else
                                          "Parade breaks up here: units leaving, crowd moving out")))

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

    # --- coverage: fewest foot posts so the area is within reach
    spacing_d = max(12.0, radius / 3)
    dem = grid_points(coverage_area, spacing_d, 6000)
    extra_d = [points_along(line, spacing_d, (half_w + d / 2, -(half_w + d / 2))) for _, line, d in routes]
    if extra_d:
        dem = np.vstack([dem] + extra_d) if len(dem) else np.vstack(extra_d)
    spacing_c = max(15.0, radius / 2)
    cand = grid_points(coverage_area, spacing_c, 2500)
    extra_c = [points_along(line, spacing_c, (half_w + 2, -(half_w + 2))) for _, line, _ in routes]
    if extra_c:
        cand = np.vstack([cand] + extra_c) if len(cand) else np.vstack(extra_c)
    w = np.ones(len(dem))
    if scored and len(dem):
        pv = np.array([[p["x"], p["y"]] for p in scored])
        pw = np.array([p["weight"] for p in scored])
        dist = np.sqrt(((dem[:, None, :] - pv[None, :, :]) ** 2).sum(axis=2))
        w = w + (falloff(dist) * pw[None, :]).sum(axis=1)
    pre = np.zeros(len(dem), dtype=bool)
    for p in posts:
        if p.cover_r > 0 and len(dem):
            pre |= ((dem[:, 0] - p.x) ** 2 + (dem[:, 1] - p.y) ** 2) <= p.cover_r ** 2
    cover = solve_cover(cand, dem, w, pre, radius, s["coverage_target"], use_solver, solver_seconds) \
        if len(dem) else {"chosen": [], "method": "none", "optimal": True, "covered": 1.0}

    def street_near(x, y) -> str:
        pt = Point(x, y)
        best = min(((line.distance(pt), r["name"]) for r, line in roads_m if r["name"]), default=(1e9, ""))
        return best[1] if best[0] <= 40 else ""

    def place_near(x, y) -> str:
        best = min(((math.hypot(p["x"] - x, p["y"] - y), p["name"]) for p in places if p["name"]),
                   default=(1e9, ""))
        return best[1] if best[0] <= 35 else ""

    for n, c in enumerate(cover["chosen"], start=1):
        x, y = float(cand[c, 0]), float(cand[c, 1])
        street, place = street_near(x, y), place_near(x, y)
        label = f"Foot post {n}" + (f" — {street}" if street else "") + (f" near {place}" if place else "")
        wt = 1.0
        if scored:
            wt += float(sum(falloff(math.hypot(p["x"] - x, p["y"] - y)) * p["weight"] for p in scored))
        posts.append(Post(id=f"foot:{n}", type="foot", name=label[:80], x=x, y=y,
                          officers=s["officers_per_foot_post"], cover_r=radius, weight=wt,
                          reason=f"Keeps this part of the area within {radius:.0f} m of an officer"))

    # --- people
    posted = sum(p.officers for p in posts)
    crowd_needed = math.ceil(attendance * factor / s["attendees_per_officer"]) if attendance > 0 else 0
    extra = max(0, crowd_needed - posted)
    reserve = 0
    if extra:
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
    response = s["response_team_size"] if attendance >= s["response_team_min_attendance"] else 0
    static = posted + extra
    field_total = static + response
    duty_hours = (times["release"] - times["report"]).total_seconds() / 3600
    relief = math.ceil(static / s["break_relief_ratio"]) if duty_hours > s["break_relief_after_hours"] and static else 0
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
        "foot": [p for p in posts if p.type == "foot"],
    }
    breakdown = []

    def add_line(key, label, count, detail):
        if count or key in ("foot",):
            breakdown.append({"key": key, "label": label, "count": int(count), "detail": detail})

    tr = groups["traffic"]
    maj = [p for p in tr if p.meta.get("major")]
    add_line("traffic", "Traffic control at closures", sum(p.officers for p in tr),
         f"{len(tr)} intersection{'s' if len(tr) != 1 else ''}"
         + (f": {len(maj)} on major roads × {s['major_crossing_officers']}, "
            f"{len(tr) - len(maj)} side streets × {s['minor_crossing_officers']}" if tr else ""))
    add_line("ends", "Staging and dispersal areas", sum(p.officers for p in groups["ends"]),
         f"{len(groups['ends'])} post{'s' if len(groups['ends']) != 1 else ''} × {s['route_end_posts']}")
    add_line("hotspot", "Busy places nearby", sum(p.officers for p in groups["hotspot"]),
         f"{len(groups['hotspot'])} cluster{'s' if len(groups['hotspot']) != 1 else ''} of bars, venues or "
         "attractions scored high enough for their own post")
    add_line("planner", "Posts you placed", sum(p.officers for p in groups["planner"]),
         f"{len(groups['planner'])} post{'s' if len(groups['planner']) != 1 else ''}")
    method = {"milp": "proven fewest" if cover.get("optimal") else "best found by the solver in time",
              "greedy": "near-fewest (greedy method)", "none": "the posts above already reach it"}[cover["method"]]
    add_line("foot", "Foot posts covering the area", sum(p.officers for p in groups["foot"]),
         f"{len(groups['foot'])} post{'s' if len(groups['foot']) != 1 else ''} put {cover['covered']*100:.0f}% of "
         f"the area within {radius:.0f} m of an officer ({method})")
    add_line("reinforce", "Crowd-size reinforcement", extra,
         f"The crowd needs {crowd_needed}, the posts give {posted}; the difference doubles up the busiest posts"
         + (f" with {reserve} held in reserve" if reserve else ""))
    add_line("response", "Response team", response, f"Mobile unit for calls inside the event (crowds of "
         f"{s['response_team_min_attendance']:,}+)")
    add_line("relief", "Break relief", relief, f"1 per {s['break_relief_ratio']} posted officers for a "
         f"{duty_hours:.1f}-hour detail")
    add_line("supervisors", f"Supervisors ({s['rank_titles']['supervisor']})", supervisors,
         f"1 per {s['supervisor_span']} officers")
    add_line("command", f"Event command ({s['rank_titles']['command']})", command,
         f"Added at {s['command_threshold']}+ people on the detail")
    if barr := groups["barricade"]:
        breakdown.append({"key": "barricade", "label": "Side streets barricaded (no officer)", "count": 0,
                          "detail": f"{len(barr)} barricade point{'s' if len(barr) != 1 else ''}"})

    driver = ("crowd" if extra else "coverage")
    explanation = [
        (f"Coverage drives this number: covering the area and its closures takes {posted} officers on posts, "
         f"more than the {crowd_needed} the crowd alone would need."
         if driver == "coverage" else
         f"Crowd size drives this number: {attendance:,.0f} people × factor {factor:.2f} ÷ "
         f"{s['attendees_per_officer']} per officer = {crowd_needed}, more than the {posted} the posts need."),
    ]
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

    out_posts = []
    for p in posts:
        lat, lng = ll(p.x, p.y)
        a, b = p.meta["window"]
        out_posts.append({"id": p.id, "type": p.type, "name": p.name, "lat": lat, "lng": lng,
                          "officers": p.officers + p.extra, "base_officers": p.officers, "added": p.extra,
                          "reason": p.reason, "radius_m": round(p.cover_r), "source": p.source,
                          "report": a.isoformat(), "release": b.isoformat()})

    summary = {
        "on_duty": on_duty, "people_needed": on_duty * shifts, "shifts": shifts,
        "field_officers": field_total + relief, "supervisors": supervisors, "command": command,
        "posted": posted, "crowd_needed": crowd_needed, "reinforcement": extra, "reserve": reserve,
        "response": response, "relief": relief, "barricades": len(groups["barricade"]), "driver": driver,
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
                  "route_length_m": round(route_len), "people_per_m2": round(implied, 2)},
        "coverage": {"radius_m": round(radius), "method": cover["method"], "optimal": cover.get("optimal", False),
                     "lower_bound": cover.get("lower_bound"), "greedy_count": cover.get("greedy_count"),
                     "covered_share": round(cover["covered"], 3), "target": s["coverage_target"],
                     "foot_posts": len(groups["foot"])},
        "posts": out_posts,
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
