"""Build tests/fixtures/village.json: a bigger synthetic village for scenario tests and timing.

Laid out like a typical small downtown (all names made up): a 1.6 km Main Street
(secondary) crossed by a state route (primary), a diagonal county road (tertiary),
a residential grid about every 110 m with some dead ends and T-junctions, a
village green, a bar row, restaurants, churches, schools, a train station, a
hotel, the fire and police stations and a hospital at the edge. Ways are split
at junctions in places, the way OpenStreetMap often is.

    python backend/tests/fixtures/make_village.py
"""

import json
import math
from pathlib import Path

LAT0, LNG0 = 41.4020, -74.3240
KY = 110_574.0
KX = 111_320.0 * math.cos(math.radians(LAT0))

els, nid = [], [5000]


def ll(x, y):
    return {"lat": round(LAT0 + y / KY, 7), "lon": round(LNG0 + x / KX, 7)}


def way(name, highway, pts, **tags):
    nid[0] += 1
    t = {"highway": highway, **tags}
    if name:
        t["name"] = name
    els.append({"type": "way", "id": nid[0], "tags": t, "geometry": [ll(x, y) for x, y in pts]})


def node(name, tags, x, y):
    nid[0] += 1
    els.append({"type": "node", "id": nid[0], **ll(x, y), "tags": {"name": name, **tags} if name else tags})


def area_way(name, tags, x, y):
    """A mapped area (park, school grounds): Overpass 'out center' gives its centre."""
    nid[0] += 1
    els.append({"type": "way", "id": nid[0], "center": ll(x, y), "tags": {"name": name, **tags}})


# Main Street: east-west, split every few blocks
for a, b in ((-800, -330), (-330, 0), (0, 330), (330, 800)):
    way("Main Street", "secondary", [(a, 0), (b, 0)])
# State route north-south through the centre
way("Route 207", "primary", [(0, -700), (0, -220), (0, 0)])
way("Route 207", "primary", [(0, 0), (0, 260), (10, 700)])
# County road on a diagonal from the south-west
way("Erie Street", "tertiary", [(-760, -520), (-440, -220), (-220, 0)])
way("Erie Street", "tertiary", [(-220, 0), (-110, 140), (40, 330)])
# Parallel residential streets
way("Church Street", "residential", [(-700, 120), (700, 120)])
way("Grand Street", "residential", [(-620, -120), (650, -120)])
way("Webster Avenue", "residential", [(-500, 240), (520, 240)])
way("Park Place", "residential", [(-450, -240), (480, -240)])
# Cross streets about every 110 m (some end at Church or Grand: T-junctions)
cross = [(-660, "Murray Avenue", 240, -240), (-550, "Greenwich Avenue", 240, -240),
         (-440, "Railroad Avenue", 120, -240), (-330, "Scotchtown Avenue", 240, -240),
         (-110, "South Church Street", 240, -120), (110, "Green Street", 240, -240),
         (220, "Court Street", 120, -120), (330, "Ronan Street", 240, -240),
         (440, "Clinton Street", 240, -240), (550, "Lake Street", 120, -240), (660, "Hill Street", 240, -120)]
for x, name, top, bottom in cross:
    way(name, "residential", [(x, bottom), (x, 0)])
    way(name, "residential", [(x, 0), (x, top)])
# A cul-de-sac and an unnamed connector
way("Orchard Lane", "residential", [(270, -120), (270, -190)])
way(None, "unclassified", [(-800, 400), (-330, 240)])
way("Main Street", "living_street", [(800, 0), (900, 20)])

# The village green between Main and Church, Green Street to Court Street
area_way("Village Green", {"leisure": "park"}, 165, 60)
# Bar row on Main Street east of the state route
node("The Brass Rail", {"amenity": "bar"}, 60, 18)
node("O'Malley's Pub", {"amenity": "pub"}, 85, -18)
node("Station House Tavern", {"amenity": "bar"}, 120, 20)
node("Club 207", {"amenity": "nightclub"}, 150, -22)
node("Railroad Ale House", {"amenity": "pub"}, -430, -100)
node("Lakeside Lounge", {"amenity": "bar"}, 560, -230)
node("Village Spirits", {"shop": "alcohol"}, -60, 20)
# Food
for i, (x, y) in enumerate([(-40, -20), (40, -22), (190, 18), (240, -18), (-150, 20), (-260, -22),
                            (300, 20), (-380, 18), (420, -20), (20, 130)]):
    node(f"Restaurant {i + 1}", {"amenity": "restaurant"}, x, y)
for i, (x, y) in enumerate([(-90, 22), (130, 125), (260, 20), (-230, 118)]):
    node(f"Cafe {i + 1}", {"amenity": "cafe"}, x, y)
node("Main Street Pizza", {"amenity": "fast_food"}, 350, -18)
# Draws and civic places
node("Goshen-style Historic Track", {"tourism": "attraction"}, 470, 160)
node("County History Museum", {"tourism": "museum"}, -200, 140)
node("Village Theatre", {"amenity": "theatre"}, 210, 22)
node("First Presbyterian Church", {"amenity": "place_of_worship"}, 120, 140)
node("St. John's Church", {"amenity": "place_of_worship"}, -330, 130)
node("Grace Methodist Church", {"amenity": "place_of_worship"}, 440, -130)
area_way("Village Elementary School", {"amenity": "school"}, -560, 180)
area_way("Valley High School", {"amenity": "school"}, 600, -330)
node("Erie Train Station", {"railway": "station"}, -440, -260)
node("Main Street Inn", {"tourism": "hotel"}, -120, -20)
node("Farmers Market", {"amenity": "marketplace"}, -280, 60)
node("Village Fire Department", {"amenity": "fire_station"}, -110, -130)
node("Village Police Department", {"amenity": "police"}, 0, -260)
node("Orange Regional Hospital", {"amenity": "hospital"}, 760, 420)

out = Path(__file__).with_name("village.json")
out.write_text(json.dumps({"elements": els}, indent=1))
print(f"wrote {out} ({len(els)} elements)")
