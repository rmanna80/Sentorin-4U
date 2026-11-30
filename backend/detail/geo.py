"""Geometry in metres around the event.

Events cover a few kilometres at most, so a local equirectangular projection
around the plan's centre is accurate to well under one percent and needs no
projection library.
"""

from __future__ import annotations

import math

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, shape
from shapely.ops import unary_union

M_PER_DEG_LAT = 110_574.0
M_PER_DEG_LNG_EQ = 111_320.0


class LocalFrame:
    def __init__(self, lat0: float, lng0: float):
        self.lat0, self.lng0 = lat0, lng0
        self.kx = M_PER_DEG_LNG_EQ * math.cos(math.radians(lat0))
        self.ky = M_PER_DEG_LAT

    def xy(self, lng: float, lat: float) -> tuple[float, float]:
        return (lng - self.lng0) * self.kx, (lat - self.lat0) * self.ky

    def lnglat(self, x: float, y: float) -> tuple[float, float]:
        return self.lng0 + x / self.kx, self.lat0 + y / self.ky

    def to_m(self, geom):
        return shapely.transform(geom, lambda c: np.column_stack(((c[:, 0] - self.lng0) * self.kx,
                                                                  (c[:, 1] - self.lat0) * self.ky)))

    def to_ll(self, geom):
        return shapely.transform(geom, lambda c: np.column_stack((self.lng0 + c[:, 0] / self.kx,
                                                                  self.lat0 + c[:, 1] / self.ky)))

    def xy_array(self, lnglats: np.ndarray) -> np.ndarray:
        out = np.empty_like(lnglats, dtype=float)
        out[:, 0] = (lnglats[:, 0] - self.lng0) * self.kx
        out[:, 1] = (lnglats[:, 1] - self.lat0) * self.ky
        return out


def frame_for(features: list[dict]) -> LocalFrame:
    geoms = [shape(f["geometry"]) for f in features if f.get("geometry")]
    if not geoms:
        raise ValueError("Draw an event area or a parade route first.")
    c = unary_union(geoms).centroid
    return LocalFrame(c.y, c.x)


def grid_points(poly, spacing: float, limit: int) -> np.ndarray:
    """Points on a square grid inside `poly`; the spacing grows until under `limit`."""
    if poly.is_empty:
        return np.zeros((0, 2))
    minx, miny, maxx, maxy = poly.bounds
    from shapely import contains_xy  # shapely 2
    while True:
        xs = np.arange(minx + spacing / 2, maxx, spacing)
        ys = np.arange(miny + spacing / 2, maxy, spacing)
        if len(xs) * len(ys) <= limit * 4 or spacing > 500:
            gx, gy = np.meshgrid(xs, ys)
            gx, gy = gx.ravel(), gy.ravel()
            inside = contains_xy(poly, gx, gy)
            pts = np.column_stack([gx[inside], gy[inside]])
            if len(pts) <= limit:
                return pts
        spacing *= 1.25


def points_along(line: LineString, step: float, offsets: tuple[float, ...] = (0.0,)) -> np.ndarray:
    """Points every `step` metres along a line, optionally offset to each side."""
    if line.length == 0:
        return np.zeros((0, 2))
    n = max(2, int(line.length // step) + 1)
    out = []
    for i in range(n):
        d = min(line.length, i * step)
        p = line.interpolate(d)
        if offsets == (0.0,):
            out.append((p.x, p.y))
            continue
        a = line.interpolate(max(0.0, d - 1.0))
        b = line.interpolate(min(line.length, d + 1.0))
        dx, dy = b.x - a.x, b.y - a.y
        norm = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / norm, dx / norm
        for o in offsets:
            out.append((p.x + nx * o, p.y + ny * o))
    return np.array(out, dtype=float)


def to_line(geom) -> LineString | None:
    if isinstance(geom, LineString):
        return geom
    if geom.geom_type == "MultiLineString":
        return max(geom.geoms, key=lambda g: g.length)
    return None


def to_polygon(geom) -> Polygon | None:
    if geom.geom_type in ("Polygon", "MultiPolygon"):
        return geom if geom.is_valid else geom.buffer(0)
    return None


def nearest_distance(pt: Point, geoms) -> float:
    return min((pt.distance(g) for g in geoms), default=math.inf)
