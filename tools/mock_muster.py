"""A stand-in for Muster, to demo and test the connection without touching Muster.

It receives Detail's signed webhook, checks the signature, pretends to fill
most of the slots from the overtime list, and reports the count back.

    # terminal 1 (Detail)
    $env:DETAIL_MUSTER_API_KEY="dev-key"
    $env:DETAIL_MUSTER_WEBHOOK_URL="http://127.0.0.1:8090/webhook"
    $env:DETAIL_MUSTER_WEBHOOK_SECRET="dev-secret"
    cd backend; python -m uvicorn detail.main:app --port 8100

    # terminal 2 (pretend Muster)
    $env:DETAIL_URL="http://127.0.0.1:8100"; $env:DETAIL_MUSTER_API_KEY="dev-key"; $env:DETAIL_MUSTER_WEBHOOK_SECRET="dev-secret"
    python tools/mock_muster.py

Approve a plan in Detail: this window prints the shifts it would create, and
Detail's approve panel shows "N of M slots filled" a moment later.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations" / "muster"))
from detail_connector import DetailClient, plan_changes, verify_webhook  # noqa: E402

SECRET = os.environ.get("DETAIL_MUSTER_WEBHOOK_SECRET", "dev-secret")
CLIENT = DetailClient(os.environ.get("DETAIL_URL", "http://127.0.0.1:8100"),
                      os.environ.get("DETAIL_MUSTER_API_KEY", "dev-key"))
FILL_SHARE = float(os.environ.get("MOCK_FILL_SHARE", "0.85"))

app = FastAPI(title="Mock Muster")
applied: dict[str, dict] = {}


def fill_later(req: dict) -> None:
    time.sleep(2)
    filled = {p["position_id"]: len(p["slots"]) for p in req["positions"]}
    short = len([s for p in req["positions"] for s in p["slots"]]) - int(req["totals"]["slots"] * FILL_SHARE)
    officer_posts = [p for p in req["positions"] if p["role"] not in ("supervisor", "event_command")]
    for p in reversed(officer_posts):             # pretend the overtime list ran dry on the last officer posts
        while short > 0 and filled[p["position_id"]] > 0:
            filled[p["position_id"]] -= 1
            short -= 1
    hours = sum(
        (time.mktime(time.strptime(s["ends_at"][:19], "%Y-%m-%dT%H:%M:%S")) -
         time.mktime(time.strptime(s["starts_at"][:19], "%Y-%m-%dT%H:%M:%S"))) / 3600
        for p in req["positions"] for s in p["slots"][:filled[p["position_id"]]])
    try:
        print("fill reported:", CLIENT.report_fill(req, filled, overtime_hours=round(hours, 1)))
    except Exception as exc:  # demo tool: show the problem and keep running
        print("could not report fill:", exc)


@app.post("/webhook")
async def webhook(request: Request):
    body = await request.body()
    if not verify_webhook(SECRET, dict(request.headers), body):
        raise HTTPException(401, "bad signature")
    req = (await request.json())["staffing_request"]
    changes = plan_changes(applied.get(req["request_id"]), req)
    applied[req["request_id"]] = req
    print(f"\n{request.headers.get('x-sentorin-event')}: {req['event']['name']} rev {req['revision']} — "
          f"create {len(changes['create'])}, update {len(changes['update'])}, cancel {len(changes['cancel'])}")
    if req["event"].get("briefing"):
        print(f"  briefing for everyone: {req['event']['briefing']}")
    for row in changes["create"][:12]:
        print(f"  open shift {row['starts_at'][11:16]}-{row['ends_at'][11:16]}  {row['rank_title']:<10} {row['post']}")
        if row.get("instructions"):
            print(f"      note for this post: {row['instructions']}")
    for row in changes["update"][:12]:
        print(f"  updated  {row['post']}" + (f"  note: {row['instructions']}" if row.get("instructions") else ""))
    if len(changes["create"]) > 12:
        print(f"  … and {len(changes['create']) - 12} more")
    if req["status"] != "cancelled":
        threading.Thread(target=fill_later, args=(req,), daemon=True).start()
    return {"accepted": True}


@app.get("/")
def index():
    return {"requests": {k: {"revision": v["revision"], "status": v["status"], "slots": v["totals"]["slots"]}
                         for k, v in applied.items()}}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("MOCK_MUSTER_PORT", "8090")))
