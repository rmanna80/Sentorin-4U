"""Build tests/fixtures/town.json: a synthetic village in OpenStreetMap (Overpass) format.

All names are made up. Grid: Main Street runs east-west at y=0 with seven cross
streets every 120 m; Greenwich Avenue is the one major road. Three bars sit
together near Main & Greenwich.

    python backend/tests/fixtures/make_town.py
"""

import json
import math
from pathlib import Path

LAT0, LNG0 = 41.4000, -74.3300
KY = 110_574.0
KX = 111_320.0 * math.cos(math.radians(LAT0))


def ll(x, y):
    return {"lat": round(LAT0 + y / KY, 7), "lon": round(LNG0 + x / KX, 7)}


els, nid = [], [1000]


def way(name, highway, pts):
    nid[0] += 1
    els.append({"type": "way", "id": nid[0], "tags": {"highway": highway, "name": name},
                "geometry": [ll(x, y) for x, y in pts]})


def node(name, tags, x, y):
    nid[0] += 1
    els.append({"type": "node", "id": nid[0], **ll(x, y), "tags": {"name": name, **tags}})


way("Main Street", "secondary", [(-500, 0), (0, 0)])
way("Main Street", "secondary", [(0, 0), (700, 0)])
way("Erie Street", "residential", [(-500, 150), (700, 150)])
cross = [(-240, "Murray Avenue", "residential"), (-120, "Church Street", "residential"),
         (0, "Greenwich Avenue", "primary"), (120, "Park Place", "residential"),
         (240, "South Street", "residential"), (360, "Webster Avenue", "residential"),
         (480, "Erie Road", "tertiary")]
for x, name, hw in cross:
    way(name, hw, [(x, -300), (x, 0)])       # split at Main Street, as OSM often is
    way(name, hw, [(x, 0), (x, 300)])

node("Main Street Tavern", {"amenity": "bar"}, 60, 20)
node("The Rusty Nail", {"amenity": "pub"}, 90, -20)
node("Night Owl", {"amenity": "nightclub"}, 110, 25)
node("Corner Diner", {"amenity": "restaurant"}, -150, 20)
node("Village History Museum", {"tourism": "museum"}, 300, 40)
node("Church Park", {"leisure": "park"}, 200, -80)
node("Village Elementary School", {"amenity": "school"}, -200, -60)
node("Valley Medical Center", {"amenity": "hospital"}, 420, -140)
node("Main Street Wine & Spirits", {"shop": "alcohol"}, -50, -25)
node("Far Away Bar", {"amenity": "bar"}, 100, 900)  # outside every plan: must be ignored

out = Path(__file__).with_name("town.json")
out.write_text(json.dumps({"elements": els}, indent=1))
print(f"wrote {out} ({len(els)} elements)")
