"""A plan as files other tools open: KML (Google Earth, ArcGIS Field Maps, TAK), GeoJSON and CSV.

The public version is for residents, businesses and the press: the route, the event
areas and the road closures only. Officer posts, numbers, sectors and notes stay out,
the way agencies publish a closure map without the deployment plan.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from xml.sax.saxutils import escape

TYPE_LABEL = {"traffic": "Traffic post", "barricade": "Barricade", "staging": "Staging", "dispersal": "Dispersal",
              "hotspot": "Busy spot", "foot": "Foot post", "entry": "Entry point", "fixed": "Fixed post",
              "command_post": "Command post"}
KML_COLOR = {"traffic": "ff0b9ef5", "barricade": "ff7a6a64", "staging": "ffa63d7c", "dispersal": "ffa63d7c",
             "hotspot": "ff2639dc", "foot": "ffd25a1d", "entry": "ff3d8a0f", "fixed": "ff3d8a0f",
             "command_post": "ff111111", "closure": "ff1d1dd6"}


def _time(iso: str | None) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%H:%M")
    except (TypeError, ValueError):
        return ""


def _closures(result: dict) -> list[dict]:
    """Every closed road: barricades, traffic posts and route ends that hold a closure."""
    out = []
    for p in result.get("posts") or []:
        if p.get("barrier") or (p["type"] in ("traffic", "barricade") and p.get("source") != "planner"):
            out.append(p)
    return out


def _event(plan: dict) -> dict:
    return (plan.get("data") or {}).get("event") or {}


def _drawn(plan: dict) -> list[dict]:
    feats = ((plan.get("data") or {}).get("features") or {}).get("features") or []
    return [f for f in feats if (f.get("properties") or {}).get("kind") in ("route", "area") and f.get("geometry")]


def to_geojson(plan: dict, public: bool = False) -> dict:
    result = plan.get("result") or {}
    ev = _event(plan)
    feats = []
    for f in _drawn(plan):
        props = f["properties"]
        feats.append({"type": "Feature", "geometry": f["geometry"],
                      "properties": {"kind": props["kind"], "name": props.get("name") or
                                     ("Parade route" if props["kind"] == "route" else "Event area")}})
    if public:
        for p in _closures(result):
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [p["lng"], p["lat"]]},
                          "properties": {"kind": "road_closure", "name": f"Road closed: {p['name'].split(' — ')[-1]}",
                                         "from": _time(p.get("report")), "until": _time(p.get("release"))}})
    else:
        for p in result.get("posts") or []:
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [p["lng"], p["lat"]]},
                          "properties": {"kind": "post", "post_type": p["type"], "name": p["name"],
                                         "officers": p["officers"], "sector": p.get("sector"),
                                         "barrier": p.get("barrier"), "report": p.get("report"),
                                         "release": p.get("release"), "reason": p.get("reason"),
                                         "instructions": p.get("note")}})
    return {"type": "FeatureCollection",
            "properties": {"event": ev.get("name") or plan.get("name"), "date": ev.get("date"),
                           "start": ev.get("start_time"), "end": ev.get("end_time"), "public": public,
                           "revision": plan.get("revision")},
            "features": feats}


def _coords(geom: dict) -> str:
    if geom["type"] == "LineString":
        pts = geom["coordinates"]
    elif geom["type"] == "Polygon":
        pts = geom["coordinates"][0]
    else:
        pts = [geom["coordinates"]]
    return " ".join(f"{x:.7f},{y:.7f},0" for x, y, *_ in pts)


def _placemark(name: str, style: str, desc: str, geom_xml: str) -> str:
    return (f"<Placemark><name>{escape(name)}</name><styleUrl>#{style}</styleUrl>"
            f"<description>{escape(desc)}</description>{geom_xml}</Placemark>")


def _point(lat: float, lng: float) -> str:
    return f"<Point><coordinates>{lng:.7f},{lat:.7f},0</coordinates></Point>"


def to_kml(plan: dict, public: bool = False) -> str:
    result = plan.get("result") or {}
    ev = _event(plan)
    title = ev.get("name") or plan.get("name") or "Event detail"
    styles = "".join(
        f'<Style id="{k}"><IconStyle><color>{c}</color><scale>1.0</scale><Icon><href>'
        f'http://maps.google.com/mapfiles/kml/shapes/placemark_circle.png</href></Icon></IconStyle></Style>'
        for k, c in KML_COLOR.items())
    styles += ('<Style id="route"><LineStyle><color>ff2d2318</color><width>5</width></LineStyle></Style>'
               '<Style id="area"><LineStyle><color>ffd25a1d</color><width>2</width></LineStyle>'
               '<PolyStyle><color>401d5ad2</color></PolyStyle></Style>')
    event_marks = []
    for f in _drawn(plan):
        props, g = f["properties"], f["geometry"]
        nm = props.get("name") or ("Parade route" if props["kind"] == "route" else "Event area")
        if g["type"] == "LineString":
            geom = f"<LineString><tessellate>1</tessellate><coordinates>{_coords(g)}</coordinates></LineString>"
        elif g["type"] == "Polygon":
            geom = (f"<Polygon><outerBoundaryIs><LinearRing><coordinates>{_coords(g)}</coordinates>"
                    "</LinearRing></outerBoundaryIs></Polygon>")
        else:
            continue
        event_marks.append(_placemark(nm, props["kind"], f"{ev.get('date', '')} {ev.get('start_time', '')}–"
                                      f"{ev.get('end_time', '')}", geom))
    folders = [f"<Folder><name>Event</name>{''.join(event_marks)}</Folder>"]
    if public:
        marks = [_placemark(f"Road closed: {p['name'].split(' — ')[-1]}", "closure",
                            f"Closed {_time(p.get('report'))}–{_time(p.get('release'))}", _point(p["lat"], p["lng"]))
                 for p in _closures(result)]
        folders.append(f"<Folder><name>Road closures</name>{''.join(marks)}</Folder>")
    else:
        sectors = result.get("sectors") or [{"id": None, "name": "Posts", "radio": None}]
        for sc in sectors:
            ps = [p for p in result.get("posts") or [] if sc["id"] is None or p.get("sector") == sc["id"]]
            marks = []
            for p in ps:
                desc = (f"{TYPE_LABEL.get(p['type'], p['type'])} · {p['officers']} officer"
                        f"{'' if p['officers'] == 1 else 's'} · {_time(p.get('report'))}–{_time(p.get('release'))}"
                        + (f" · {p['barrier']}" if p.get("barrier") else "")
                        + (f"\nInstructions: {p['note']}" if p.get("note") else "") + f"\n{p.get('reason', '')}")
                marks.append(_placemark(p["name"], p["type"] if p["type"] in KML_COLOR else "fixed", desc,
                                        _point(p["lat"], p["lng"])))
            name = sc["name"] + (f" — radio {sc['radio']}" if sc.get("radio") else "")
            folders.append(f"<Folder><name>{escape(name)}</name>{''.join(marks)}</Folder>")
    doc_name = f"{title} — {'road closures' if public else 'detail plan'}"
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            f"<name>{escape(doc_name)}</name>{styles}{''.join(folders)}</Document></kml>\n")


def to_csv(plan: dict) -> str:
    result = plan.get("result") or {}
    sectors = {sc["id"]: sc for sc in result.get("sectors") or []}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["sector", "radio", "post", "type", "officers", "report", "release", "barrier", "latitude",
                "longitude", "instructions", "why"])
    for p in sorted(result.get("posts") or [], key=lambda p: (p.get("sector") or "~", -p["officers"])):
        sc = sectors.get(p.get("sector")) or {}
        w.writerow([p.get("sector") or "", sc.get("radio") or "", p["name"], TYPE_LABEL.get(p["type"], p["type"]),
                    p["officers"], _time(p.get("report")), _time(p.get("release")), p.get("barrier") or "",
                    p["lat"], p["lng"], p.get("note") or "", p.get("reason") or ""])
    return buf.getvalue()
