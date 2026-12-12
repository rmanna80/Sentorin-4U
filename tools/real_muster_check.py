"""End-to-end check against a real, running Muster: plan in Detail, shifts in Muster, fills back.

Needs Muster running with its demo data (python -m app.seed --reset) and Detail's
dependencies installed. It starts its own Detail on a free port with the synthetic
village map, so nothing touches real data:

    python tools/real_muster_check.py --muster-url http://127.0.0.1:8000

What it does, checking each step:
  1. plans a parade on Main Street with a festival on the green, adds a note for one
     post and a briefing, and approves it in Detail
  2. runs the bridge: every slot must appear in Muster as an open, published shift
     with the right post, times and note, and go to the overtime list
  3. officers accept three offers in Muster and the scheduler approves them; the
     bridge then reports "3 of N filled" back to Detail
  4. the commander edits the plan (route shortened, note changed) and re-approves:
     only changed slots are touched, a filled slot that disappeared is cancelled
     and counted, unchanged filled slots keep their officer
  5. the plan is cancelled: every remaining shift in Muster is cancelled
"""

from __future__ import annotations

import argparse
import math
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations" / "muster"))
from muster_bridge import Bridge, MusterClient  # noqa: E402
from detail_connector import DetailClient, shift_rows  # noqa: E402

KEY = "real-muster-check-key"
LAT0, LNG0 = 41.4020, -74.3240
KY, KX = 110_574.0, 111_320.0 * math.cos(math.radians(LAT0))
DEMO_PASSWORD = "Demo!2026"


def ll(x, y):
    return [LNG0 + x / KX, LAT0 + y / KY]


def features(route_end_x=550):
    ring = [ll(100, -10), ll(240, -10), ll(240, 130), ll(100, 130), ll(100, -10)]
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"kind": "route", "name": "Main Street parade"},
         "geometry": {"type": "LineString", "coordinates": [ll(-660, 0), ll(-330, 0), ll(0, 0), ll(route_end_x, 0)]}},
        {"type": "Feature", "properties": {"kind": "area", "name": "Village Green", "close_roads": True},
         "geometry": {"type": "Polygon", "coordinates": [ring]}}]}


class Step:
    n = 0

    def __init__(self, title):
        Step.n += 1
        self.title = f"{Step.n}. {title}"

    def __enter__(self):
        print(f"\n{self.title}")
        return self

    def __exit__(self, *exc):
        print("   ok" if exc[0] is None else f"   FAILED: {exc[1]}")
        return False


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print(f"   - {msg}")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def muster_session(url, user):
    c = httpx.Client(base_url=url, headers={"x-muster-client": "web"}, timeout=20)
    r = c.post("/api/auth/login", json={"agency_code": "DEMO", "username": user, "password": DEMO_PASSWORD,
                                        "device_id": str(uuid.uuid4())})
    r.raise_for_status()
    return c


def push(c, op):
    op = {"op_id": str(uuid.uuid4()), "client_ts": "2026-01-01T00:00:00+00:00", **op}
    r = c.post("/api/sync/push", json={"ops": [op]})
    r.raise_for_status()
    return r.json()["results"][0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--muster-url", default="http://127.0.0.1:8000")
    a = ap.parse_args()
    muster_url = a.muster_url.rstrip("/")
    tmp = Path(tempfile.mkdtemp(prefix="detail-real-muster-"))
    port = free_port()
    env = {**os.environ, "DETAIL_DB_PATH": str(tmp / "detail.db"), "DETAIL_MUSTER_API_KEY": KEY,
           "DETAIL_OSM_FIXTURE": str(ROOT / "backend/tests/fixtures/village.json"), "DETAIL_SOLVER_SECONDS": "3"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "detail.main:app", "--port", str(port)],
                            cwd=ROOT / "backend", env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    detail_url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(50):
            try:
                if httpx.get(f"{detail_url}/api/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        d = httpx.Client(base_url=detail_url, timeout=60)
        bridge = Bridge(DetailClient(detail_url, KEY), MusterClient(muster_url, "DEMO", "scheduler", DEMO_PASSWORD),
                        tmp / "bridge.json", publish=True, offer_overtime=True, agency_code="DEMO")
        sched = muster_session(muster_url, "scheduler")
        day = (date.today() + timedelta(days=14)).isoformat()
        event = {"name": "Real Muster check parade", "event_type": "parade", "date": day, "start_time": "17:00",
                 "end_time": "20:00", "expected_attendance": 4000, "alcohol": False,
                 "notes": "Radio channel 3. Park behind the fire house."}

        with Step("Plan and approve in Detail"):
            d.put("/api/settings", json={"agency_code": "DEMO", "agency_name": "Demo City Police Department",
                                         "rank_titles": {"officer": "Patrol Officer", "supervisor": "Sergeant",
                                                         "command": "Lieutenant"},
                                         "station_lat": LAT0 - 260 / KY, "station_lng": LNG0}).raise_for_status()
            body = {"features": features(), "event": event}
            res = d.post("/api/compute", json=body).json()
            post = next(p for p in res["posts"] if p["type"] == "hotspot")
            note = {"key": "n1", "post_id": post["id"], "type": post["type"], "lat": post["lat"], "lng": post["lng"],
                    "name": post["name"], "text": "Two officers at the side door of the bar row from 7 pm."}
            body["post_notes"] = [note]
            plan = d.post("/api/plans", json={**body, "name": event["name"], "result": res}).json()
            plan = d.post(f"/api/plans/{plan['id']}/approve", json={"approved_by": "Chief Test"}).json()
            req = d.get(f"/api/plans/{plan['id']}/staffing-request").json()
            check(plan["status"] == "approved", f"approved revision {plan['revision']}: "
                  f"{plan['result']['summary']['on_duty']} on duty, {req['totals']['slots']} slots")

        with Step("Bridge creates the shifts in Muster"):
            rep = bridge.sync()
            check(not rep["problems"], f"no problems ({rep['problems'][:2]})")
            check(rep["created"] == req["totals"]["slots"], f"{rep['created']} shifts created")
            check(rep["offers"] == req["totals"]["slots"], f"{rep['offers']} sent to the overtime list")
            rows = shift_rows(req)
            bad = []
            for r in rows:
                s = sched.get(f"/api/shifts/{r['id']}").json()
                if not (s["status"] == "published" and s["officer_id"] is None and s["post"] == r["post"]
                        and s["note"] == r["note"]):
                    bad.append((r["post"], s))
            check(not bad, f"all {len(rows)} shifts open, published, post and note as planned")
            noted = next(p for p in req["positions"] if p["instructions"])
            s = sched.get(f"/api/shifts/{noted['slots'][0]['slot_id']}").json()
            check(s["note"].startswith(note["text"]), f"'{noted['post']}' shift note starts with the sergeant's note")
            again = bridge.sync()
            check(again["created"] == 0 and again["updated"] == 0, "running the bridge again changes nothing")

        with Step("Officers take three shifts from the overtime list"):
            admin = muster_session(muster_url, "admin")
            names = {u["id"]: u["username"] for u in admin.get("/api/admin/users").json()["users"]}
            slot_ids = {r["id"] for r in rows}
            filled = []
            for attempt in range(30):
                pulled = sched.get("/api/sync/pull", params={"cursor": 0}).json()
                offers = [o for o in pulled["overtime_offers"] if o["shift_id"] in slot_ids
                          and o["status"] == "offering" and o.get("current_user_id")
                          and o["shift_id"] not in filled]
                if not offers or len(filled) >= 3:
                    break
                o = offers[0]
                officer = muster_session(muster_url, names[o["current_user_id"]])
                res = push(officer, {"entity_type": "overtime_offer", "entity_id": o["id"], "kind": "respond",
                                     "changes": {"accept": True}})
                if res["outcome"] != "applied":       # busy that day: decline and let it move on
                    push(officer, {"entity_type": "overtime_offer", "entity_id": o["id"], "kind": "respond",
                                   "changes": {"accept": False}})
                    continue
                rec = res["record"]
                dec = push(sched, {"entity_type": "overtime_offer", "entity_id": o["id"], "kind": "decide",
                                   "base_version": rec["version"], "changes": {"approve": True}})
                if dec["outcome"] == "applied":
                    filled.append(o["shift_id"])
            check(len(filled) == 3, f"3 shifts accepted and approved ({len(filled)})")
            rep = bridge.sync()
            fill = rep["fills"][req["request_id"]]
            check(fill["filled"] == 3, f"bridge reports {fill['filled']} of {fill['slots']} filled, "
                                       f"{fill['overtime_hours']} overtime hours")
            p = d.get(f"/api/plans/{plan['id']}").json()
            check(p["muster_fill"]["filled_total"] == 3 and not p["muster_fill"]["stale"],
                  f"Detail shows {p['muster_fill']['filled_total']} of {p['muster_fill']['required_total']} filled")

        with Step("Commander shortens the route, changes the note, re-approves"):
            body2 = {"features": features(route_end_x=0), "event": event,
                     "post_notes": [{**note, "text": "Side door of the bar row from 6 pm. Radio Sgt. on ch. 3."}]}
            r = d.put(f"/api/plans/{plan['id']}", json={**body2, "name": event["name"]})
            r.raise_for_status()
            check(r.json()["status"] == "changed", "editing an approved plan marks it changed")
            plan2 = d.post(f"/api/plans/{plan['id']}/approve", json={"approved_by": "Chief Test"}).json()
            req2 = d.get(f"/api/plans/{plan['id']}/staffing-request").json()
            new_ids = {r["id"] for r in shift_rows(req2)}
            gone_filled = [s for s in filled if s not in new_ids]
            rep = bridge.sync()
            check(not rep["problems"], f"no problems ({rep['problems'][:2]})")
            check(rep["cancelled"] == len(slot_ids - new_ids), f"{rep['cancelled']} shifts cancelled for removed posts")
            check(rep["created"] == len(new_ids - slot_ids), f"{rep['created']} shifts created for new posts")
            check(rep["filled_cancelled"] == len(gone_filled), f"{rep['filled_cancelled']} of them already filled "
                                                                "(Muster tells those officers)")
            noted2 = next(p for p in req2["positions"] if p["instructions"])
            s = sched.get(f"/api/shifts/{noted2['slots'][0]['slot_id']}").json()
            check(s["note"].startswith("Side door of the bar row from 6 pm"), "the changed note reached Muster")
            for sid in filled:
                if sid in new_ids:
                    s = sched.get(f"/api/shifts/{sid}").json()
                    check(s["officer_id"] is not None and s["status"] == "published",
                          f"filled shift '{s['post'][:40]}' kept its officer")
            check(plan2["revision"] == 2, "plan is at revision 2")

        with Step("Plan cancelled: every shift in Muster cancelled"):
            d.post(f"/api/plans/{plan['id']}/cancel").raise_for_status()
            rep = bridge.sync()
            left = [i for i in new_ids if sched.get(f"/api/shifts/{i}").json()["status"] != "cancelled"]
            check(rep["cancelled"] == len(new_ids) and not left, f"{rep['cancelled']} shifts cancelled, none left open")
        print("\nAll checks passed.")
        return 0
    except AssertionError:
        return 1
    finally:
        proc.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
