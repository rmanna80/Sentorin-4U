import math
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
FIXTURE = BACKEND / "tests" / "fixtures" / "town.json"

LAT0, LNG0 = 41.4000, -74.3300
KY = 110_574.0
KX = 111_320.0 * math.cos(math.radians(LAT0))


def ll(x, y):
    """Metres east/north of the synthetic town's centre -> [lng, lat]."""
    return [LNG0 + x / KX, LAT0 + y / KY]


def route(points, **props):
    return {"type": "Feature", "properties": {"kind": "route", **props},
            "geometry": {"type": "LineString", "coordinates": [ll(x, y) for x, y in points]}}


def area(points, **props):
    ring = [ll(x, y) for x, y in points] + [ll(*points[0])]
    return {"type": "Feature", "properties": {"kind": "area", **props},
            "geometry": {"type": "Polygon", "coordinates": [ring]}}


def point(kind, x, y, **props):
    return {"type": "Feature", "properties": {"kind": kind, **props},
            "geometry": {"type": "Point", "coordinates": ll(x, y)}}


def fc(*features):
    return {"type": "FeatureCollection", "features": list(features)}


PARADE_ROUTE = [(-300, 3), (100, 2), (540, 4)]
JULY4 = {"name": "Fourth of July Parade", "event_type": "parade", "date": "2027-07-04", "start_time": "18:00",
         "end_time": "21:30", "expected_attendance": 3000, "alcohol": False}


@pytest.fixture
def ctx():
    import json
    from detail.osm import parse
    data = parse(json.loads(FIXTURE.read_text())["elements"])
    data["source"] = "fixture"
    return data


@pytest.fixture
def settings():
    from detail.config import merged_settings
    return merged_settings({})


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    """App wired to the synthetic town, a fresh database, and a Muster key."""
    from fastapi.testclient import TestClient

    def build(**env_overrides):
        values = {"DETAIL_DB_PATH": str(tmp_path / "t.db"), "DETAIL_OSM_FIXTURE": str(FIXTURE),
                  "DETAIL_MUSTER_API_KEY": "test-key", "DETAIL_SOLVER_SECONDS": "3", **env_overrides}
        for k, v in values.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
        from detail.config import get_env
        from detail.main import create_app
        return TestClient(create_app(get_env()))
    return build
