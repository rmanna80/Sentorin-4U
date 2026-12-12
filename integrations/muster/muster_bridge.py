"""Muster bridge: keeps Muster's open shifts in step with Detail's approved plans.

It talks to both apps only through their public APIs, so neither app changes
and neither reads the other's database:

    Detail  GET  /api/v1/muster/staffing-requests      (Bearer DETAIL_MUSTER_API_KEY)
            PUT  /api/v1/muster/staffing-requests/{id}/fill
    Muster  POST /api/auth/login                       (a scheduling account, e.g. "detail.bridge")
            POST /api/sync/push                        shift create / update / cancel, overtime offers
            GET  /api/shifts/{id}                      who filled each slot

Each slot in a staffing request has a fixed UUID, used as the Muster shift id, so
running the bridge twice never makes duplicate shifts. When a commander re-approves
a changed plan, only the slots that changed are touched: new posts become new
shifts, moved or re-timed posts are updated, and posts that disappeared are
cancelled (Muster tells any officer already assigned). A cancelled plan cancels
every slot. After each run the bridge reports "N of M slots filled" and the
overtime hours back to Detail.

Run it next to Muster (a scheduled task every minute or two is plenty):

    python integrations/muster/muster_bridge.py \\
        --detail-url https://detail.example.org --detail-key "$DETAIL_MUSTER_API_KEY" \\
        --muster-url https://muster.example.org --agency VGPD --user detail.bridge --password "$PW" \\
        --publish --offer-overtime --every 120

Options: --publish creates published open shifts (the default is drafts for the
scheduler to review, as the request's muster_hints ask); --offer-overtime also
sends each new open shift to Muster's overtime list (needs --publish). Rank titles
in Detail's Settings should match Muster's (e.g. "Patrol Officer") so overtime
offers reach the right list.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from detail_connector import DetailClient, plan_changes, shift_rows  # noqa: E402

OFFER_NAMESPACE = uuid.UUID("2b7c4f61-0d3e-4a8b-9c15-7e6f5a4d3c2b")
BATCH = 150                      # Muster accepts up to 200 operations per push
FIELDS = ("starts_at", "ends_at", "post", "note")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _same_time(a: str | None, b: str | None) -> bool:
    try:
        return datetime.fromisoformat(a) == datetime.fromisoformat(b)
    except (TypeError, ValueError):
        return a == b


class MusterError(RuntimeError):
    pass


class MusterClient:
    """A signed-in Muster session for one scheduling account."""

    def __init__(self, base_url: str, agency: str, username: str, password: str, *, timeout: float = 20.0,
                 device_id: str | None = None, transport: httpx.BaseTransport | None = None):
        self.agency, self.username, self.password = agency, username, password
        self.device_id = device_id or str(uuid.uuid5(uuid.NAMESPACE_URL, f"sentorin-detail-bridge:{agency}:{username}"))
        self.http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, transport=transport,
                                 headers={"x-muster-client": "web", "User-Agent": "SentorinDetailBridge/1"})
        self.signed_in = False

    def login(self) -> dict:
        r = self.http.post("/api/auth/login", json={"agency_code": self.agency, "username": self.username,
                                                    "password": self.password, "device_id": self.device_id})
        if r.status_code != 200:
            raise MusterError(f"Muster sign-in failed ({r.status_code}): {r.text[:200]}")
        self.signed_in = True
        return r.json()

    def _call(self, method: str, url: str, **kw) -> httpx.Response:
        if not self.signed_in:
            self.login()
        r = self.http.request(method, url, **kw)
        if r.status_code == 401:          # session ended: sign in again once
            self.login()
            r = self.http.request(method, url, **kw)
        return r

    def push(self, ops: list[dict]) -> list[dict]:
        out: list[dict] = []
        for i in range(0, len(ops), BATCH):
            r = self._call("POST", "/api/sync/push", json={"ops": ops[i:i + BATCH]})
            if r.status_code != 200:
                raise MusterError(f"Muster refused the changes ({r.status_code}): {r.text[:200]}")
            out += r.json()["results"]
        return out

    def get_shift(self, shift_id: str) -> dict | None:
        r = self._call("GET", f"/api/shifts/{shift_id}")
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise MusterError(f"Muster could not read shift {shift_id} ({r.status_code})")
        return r.json()


def _op(entity_type: str, entity_id: str, kind: str, changes: dict, reason: str, base_version: int | None = None):
    o = {"op_id": str(uuid.uuid4()), "entity_type": entity_type, "entity_id": entity_id, "kind": kind,
         "changes": changes, "reason": reason[:500], "client_ts": _now()}
    if base_version is not None:
        o["base_version"] = base_version
    return o


class Bridge:
    def __init__(self, detail: DetailClient, muster: MusterClient, state_path: str | Path, *,
                 publish: bool = False, offer_overtime: bool = False, agency_code: str | None = None):
        self.detail, self.muster = detail, muster
        self.state_path = Path(state_path)
        self.publish, self.offer_overtime = publish, offer_overtime and publish
        self.agency_code = agency_code
        self.state = self._load()

    # ------------------------------------------------------------ state
    def _load(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {"cursor": None, "requests": {}}

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1))
        os.replace(tmp, self.state_path)

    # ------------------------------------------------------------ one run
    def sync(self) -> dict:
        page = self.detail.list_requests(self.state["cursor"])
        report = {"requests": 0, "created": 0, "updated": 0, "cancelled": 0, "filled_cancelled": 0,
                  "offers": 0, "problems": [], "fills": {}}
        for req in page["requests"]:
            rid = req["request_id"]
            if self.agency_code and req["agency"]["code"] and req["agency"]["code"].lower() != self.agency_code.lower():
                report["problems"].append(f"{rid}: for agency {req['agency']['code']}, skipped")
                continue
            kept = self.state["requests"].get(rid)
            if kept and kept["revision"] == req["revision"] and kept["status"] == req["status"] and not kept.get("retry"):
                continue
            report["requests"] += 1
            self._apply(req, kept, report)
        self.state["cursor"] = page["server_time"]
        self._save()
        for rid, kept in self.state["requests"].items():
            if kept["status"] != "cancelled":
                report["fills"][rid] = self._report_fill(kept)
        self._save()
        return report

    def _apply(self, req: dict, kept: dict | None, report: dict) -> None:
        rid = req["request_id"]
        previous = kept["request"] if kept else None
        versions: dict[str, int] = dict(kept["versions"]) if kept else {}
        changes = plan_changes(previous, req)
        why = f"Sentorin Detail: {req['event']['name']} (plan revision {req['revision']})"
        status = "published" if self.publish else "draft"
        problems: list[str] = []

        # create new slots
        ops = [_op("shift", r["id"], "create", {**{k: r[k] for k in FIELDS}, "status": status}, why)
               for r in changes["create"]]
        update_rows = list(changes["update"])
        for r, res in zip(changes["create"], self.muster.push(ops) if ops else []):
            if res["outcome"] == "applied":
                versions[r["id"]] = res["version"]
                report["created"] += 1
            elif res.get("code") == "already_exists":      # an earlier run made it: bring it in line instead
                update_rows.append(r)
            else:
                problems.append(f"create {r['post']}: {res.get('message')}")

        # update moved / re-timed / re-noted slots
        for r in update_rows:
            current = self.muster.get_shift(r["id"])
            if current is None:
                problems.append(f"update {r['post']}: shift not found in Muster")
                continue
            versions[r["id"]] = current["version"]
            diff = {k: r[k] for k in FIELDS if not (_same_time(current[k], r[k]) if k in ("starts_at", "ends_at")
                                                  else (current[k] or None) == (r[k] or None))}
            if current["status"] == "cancelled":
                diff["status"] = status
            if not diff:
                continue
            res = self.muster.push([_op("shift", r["id"], "update", diff, why, current["version"])])[0]
            if res["outcome"] == "applied":
                versions[r["id"]] = res["version"]
                report["updated"] += 1
            else:
                problems.append(f"update {r['post']}: {res.get('message')}")

        # cancel slots the plan no longer has (or every slot of a cancelled plan)
        cancel_ops, cancel_ids = [], []
        reason = (f"{why}: the plan was cancelled" if req["status"] == "cancelled"
                  else f"{why}: this post is no longer in the plan")
        for sid in changes["cancel"]:
            current = self.muster.get_shift(sid)
            if current is None or current["status"] == "cancelled":
                versions.pop(sid, None)
                continue
            if current["officer_id"]:
                report["filled_cancelled"] += 1
            cancel_ops.append(_op("shift", sid, "cancel", {}, reason, current["version"]))
            cancel_ids.append(sid)
        for sid, res in zip(cancel_ids, self.muster.push(cancel_ops) if cancel_ops else []):
            if res["outcome"] == "applied":
                versions.pop(sid, None)
                report["cancelled"] += 1
            else:
                problems.append(f"cancel {sid}: {res.get('message')}")

        # send new open shifts to the overtime list
        if self.offer_overtime and req["status"] != "cancelled":
            offer_rows = [r for r in changes["create"] if r["id"] in versions
                          and datetime.fromisoformat(r["ends_at"]) > datetime.now(timezone.utc)]
            ops = [_op("overtime_offer", str(uuid.uuid5(OFFER_NAMESPACE, r["id"])), "create",
                       {"shift_id": r["id"], "rank_title": r["rank_title"],
                        "reason": f"{req['event']['name']} detail"[:300]}, why) for r in offer_rows]
            for r, res in zip(offer_rows, self.muster.push(ops) if ops else []):
                if res["outcome"] == "applied":
                    report["offers"] += 1
                elif res.get("code") not in ("already_exists", "duplicate"):
                    problems.append(f"overtime offer {r['post']}: {res.get('message')}")

        report["problems"] += [f"{rid}: {p}" for p in problems]
        self.state["requests"][rid] = {"revision": req["revision"], "status": req["status"], "request": req,
                                       "versions": versions, "retry": bool(problems), "applied_at": _now()}

    def _report_fill(self, kept: dict) -> dict:
        req = kept["request"]
        filled: dict[str, int] = {}
        hours = 0.0
        for row in shift_rows(req):
            s = self.muster.get_shift(row["id"])
            if s and s["officer_id"] and s["status"] != "cancelled":
                filled[row["position_id"]] = filled.get(row["position_id"], 0) + 1
                hours += (datetime.fromisoformat(s["ends_at"]) - datetime.fromisoformat(s["starts_at"])).total_seconds() / 3600
        total = sum(filled.values())
        note = f"{total} of {req['totals']['slots']} slots filled in Muster"
        self.detail.report_fill(req, filled, overtime_hours=round(hours, 2), note=note)
        return {"filled": total, "slots": req["totals"]["slots"], "overtime_hours": round(hours, 2)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--detail-url", required=True)
    ap.add_argument("--detail-key", default=os.environ.get("DETAIL_MUSTER_API_KEY"))
    ap.add_argument("--muster-url", required=True)
    ap.add_argument("--agency", required=True, help="Muster agency code")
    ap.add_argument("--user", required=True, help="Muster account with schedule.edit (scheduler or supervisor)")
    ap.add_argument("--password", default=os.environ.get("MUSTER_BRIDGE_PASSWORD"))
    ap.add_argument("--state", default="detail_bridge_state.json")
    ap.add_argument("--publish", action="store_true", help="create published open shifts (default: drafts)")
    ap.add_argument("--offer-overtime", action="store_true", help="send new open shifts to the overtime list")
    ap.add_argument("--every", type=int, default=0, help="repeat every N seconds (0 = once)")
    a = ap.parse_args(argv)
    if not a.detail_key or not a.password:
        ap.error("--detail-key and --password (or DETAIL_MUSTER_API_KEY / MUSTER_BRIDGE_PASSWORD) are required")
    bridge = Bridge(DetailClient(a.detail_url.rstrip("/"), a.detail_key),
                    MusterClient(a.muster_url, a.agency, a.user, a.password), a.state,
                    publish=a.publish, offer_overtime=a.offer_overtime, agency_code=a.agency)
    while True:
        try:
            print(json.dumps(bridge.sync()), flush=True)
        except (httpx.HTTPError, MusterError) as exc:
            print(json.dumps({"error": str(exc)[:300]}), flush=True)
            if not a.every:
                return 1
        if not a.every:
            return 0
        time.sleep(a.every)


if __name__ == "__main__":
    raise SystemExit(main())
