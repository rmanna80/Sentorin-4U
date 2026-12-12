# Connecting Muster to Sentorin Detail

Detail and Muster stay separate apps with separate databases. Detail never writes into
Muster. When a commander approves a plan, Detail freezes a **staffing request**; Muster
reads it, turns each slot into an open shift, fills it from the overtime list, and tells
Detail how many it filled. **No officer names cross the connection in either direction.**

```
 Detail                                              Muster
 ──────                                              ──────
 commander approves plan ──► staffing request (rev N)
                              │  webhook (signed) ─────────► create/update/cancel open shifts
                              │  or Muster pulls  ◄───────── GET  /api/v1/muster/staffing-requests
                                                             offer shifts on the overtime list
 "17 of 20 slots filled" ◄──────────────────────────────── PUT  /api/v1/muster/staffing-requests/{id}/fill
```

Muster can use **pull only** (simplest: poll every few minutes), **webhook only**, or
both (webhook for speed, pull as the backstop if a push is missed).

**Fastest way to connect today: the Muster bridge.** It needs no change to either app:
it runs beside Muster, reads approved plans from Detail with the API key, and writes the
shifts through Muster's own sync API with a scheduling account, exactly as a scheduler
would. See [The Muster bridge](#the-muster-bridge) below.

## Setup

On the **Detail** server:

| Variable | Value |
|---|---|
| `DETAIL_MUSTER_API_KEY` | A long random value (e.g. `python -c "import secrets; print(secrets.token_urlsafe(32))"`). Muster sends it as `Authorization: Bearer …`. |
| `DETAIL_MUSTER_WEBHOOK_URL` | Optional. Muster's address for pushes, e.g. `https://muster.example.org/api/integrations/detail/webhook`. |
| `DETAIL_MUSTER_WEBHOOK_SECRET` | Optional. Shared secret for webhook signatures. |
| `DETAIL_PUBLIC_URL` | Detail's own address, so each request carries a link back to the plan. |

In Detail's **Settings**, set **Agency code in Muster** to the agency's code in Muster
(e.g. `VGPD`) and the **rank titles** to exactly the ones Muster uses, because Muster's
overtime list offers a shift to people with the same rank title. Muster's demo data uses
"Patrol Officer", "Sergeant" and "Lieutenant"; Detail's defaults are Officer, Sergeant,
Lieutenant, so change Officer to Patrol Officer.

On the **Muster** side, store Detail's address, the same API key and (if used) the
webhook secret as server settings, e.g. `MUSTER_DETAIL_URL`, `MUSTER_DETAIL_API_KEY`,
`MUSTER_DETAIL_WEBHOOK_SECRET`.

## Endpoints Muster calls

All need `Authorization: Bearer <DETAIL_MUSTER_API_KEY>`. They answer `503` when the key
is not configured on the Detail server and `401` for a missing or wrong key. Interactive
docs: `/docs` on the Detail server.

```powershell
$h = @{ Authorization = "Bearer $env:MUSTER_DETAIL_API_KEY" }
Invoke-RestMethod "$env:MUSTER_DETAIL_URL/api/v1/muster/ping" -Headers $h
Invoke-RestMethod "$env:MUSTER_DETAIL_URL/api/v1/muster/staffing-requests?updated_since=2027-06-01T00:00:00+00:00" -Headers $h
```

| Method | Path | What it does |
|---|---|---|
| GET | `/api/v1/muster/ping` | Connection check; returns the schema id and agency code. |
| GET | `/api/v1/muster/staffing-requests?updated_since=&include_cancelled=true` | Approved (and cancelled) requests changed since a time. Keep `server_time` from the answer as the next `updated_since`. |
| GET | `/api/v1/muster/staffing-requests/{request_id}` | One request. |
| PUT | `/api/v1/muster/staffing-requests/{request_id}/fill` | Muster reports counts: `{revision, required_total, filled_total, positions:[{position_id, required, filled}], overtime_hours?, overtime_cost?, note?}`. |

## The staffing request

Schema: [`contracts/staffing_request.v1.schema.json`](../contracts/staffing_request.v1.schema.json).
Example from the synthetic test town: [`contracts/examples/staffing_request.example.json`](../contracts/examples/staffing_request.example.json).

- `request_id` (`sr_<plan id>`) stays the same for the life of a plan; `revision`
  goes up each time it is approved again.
- `positions[]`: one per post or role (traffic closure, foot post, staging, response
  team, supervisor…) with `rank_title`, a `post` label (≤ 80 characters), a `note`
  (≤ 500), a map `location`, and report and release times.
- `slots[]` inside each position: **one per officer per shift block**, each with a
  deterministic UUID `slot_id`, `starts_at` and `ends_at` (always 24 hours or less).
- `positions[].instructions`: the sergeant's note for the officers at that post, or null.
  It also starts the position's `note`, so it survives Muster's 500-character limit; show
  it to the officer who takes the shift. `event.briefing` is the note for everyone on the
  detail (radio channel, parking, who is in charge).
- `positions[].sector` and `positions[].radio`: the sector the post belongs to (A, B, …)
  and its radio channel. Each sector has its own supervisor position (`supervisor:A`,
  `supervisor:B`, …) located where that sector's officers are; a supervisor beyond one per
  sector is the plain `supervisor` position. The shift note starts with the instructions,
  then "Sector A · radio Ch 3 · block vehicle here".
- `sectors[]`, `radio` (command channel and one row per sector) and `equipment` (road
  closures, block vehicles, barricades): for Muster screens or the scheduler's briefing.
- `totals.hours` and `totals.estimated_cost`: hours in the plan, and a cost when the
  department has entered hourly rates (otherwise null).
- `status`: `approved` or `cancelled`. Pulled requests also carry `pending_changes: true`
  when the plan was edited after this revision was approved (Muster keeps working from
  the approved revision until the commander approves again).

### How it maps onto Muster

Muster's `shift_assignments` already fits this shape:

| Staffing request | Muster |
|---|---|
| `slot.slot_id` | `shift_assignments.id` (client-generated UUID, so a re-send never duplicates) |
| `slot.starts_at` / `ends_at` | `starts_at` / `ends_at` |
| `position.post` | `post` |
| `position.note` | `note` (begins with the post's instructions, when there are any) |
| (none) | `officer_id = NULL`: an open shift until someone takes it |
| `muster_hints.create_shifts_as` | `status = 'draft'`: the scheduler reviews, then publishes |
| `position.rank_title` | `overtime_offers.rank_title`: who may be offered the shift |

### Applying a new revision

Compare the slot IDs Muster already holds for the request with the new revision:

- **New slot IDs:** create open shifts.
- **Same ID with different times or label:** update the shift.
- **IDs missing from the new revision:** cancel the open shift. If someone already
  took it, tell the scheduler and the officer rather than dropping it quietly.
- **`status: cancelled`:** cancel all of the request's shifts the same way.

Slot IDs come from the plan, the position and the officer's index, so a closure that did
not move keeps its IDs across revisions. Foot posts can move when the plan changes, and
then they get new IDs.

## Webhook

Detail `POST`s `{"event": "...", "staffing_request": {...}}` with these headers:

| Header | Value |
|---|---|
| `X-Sentorin-Event` | `staffing_request.approved` or `staffing_request.cancelled` |
| `X-Sentorin-Timestamp` | Unix seconds |
| `X-Sentorin-Signature` | `sha256=` + hex HMAC-SHA256 of `timestamp + "." + raw body`, keyed with the webhook secret |
| `X-Sentorin-Delivery` | Unique delivery id |

Muster should check the signature against the **raw body** and refuse timestamps older
than 5 minutes (replays). Reply with any 2xx. Detail records each delivery; if one fails,
the commander can press **Send again**, and a Muster that also pulls will catch up on its own.

## Reference code for Muster

[`integrations/muster/detail_connector.py`](../integrations/muster/detail_connector.py) has
no Muster imports and is covered by Detail's tests. It provides `DetailClient`
(ping, pull, report fill), `verify_webhook`, `shift_rows` (request → `shift_assignments`
rows) and `plan_changes` (create / update / cancel between revisions). To adopt it,
copy it into Muster (for example `backend/app/modules/detail/`) and connect the three
hand-off points to Muster's own services:

1. create and update: `scheduling.shifts.internal_create` / `internal_update` with the row's id, times, post and note, status `draft`;
2. cancel: Muster's shift cancel path, which already notifies anyone assigned;
3. overtime: start an overtime offer per open shift with the position's `rank_title`.

Then add a webhook route that calls `verify_webhook`, and/or a timer that calls
`sync_once` every few minutes. (Or skip this and run the bridge, above.)

## The Muster bridge

[`integrations/muster/muster_bridge.py`](../integrations/muster/muster_bridge.py) connects
the two apps today without changing either. Give it a Muster account that can edit the
schedule (a scheduler, or a supervisor whose scope covers the shifts) and run it every
minute or two (a scheduled task, cron, or `--every 120`):

```
python integrations/muster/muster_bridge.py --detail-url https://detail.example.org \
    --detail-key "$DETAIL_MUSTER_API_KEY" --muster-url https://muster.example.org \
    --agency VGPD --user detail.bridge --password "$MUSTER_BRIDGE_PASSWORD" \
    --publish --offer-overtime --every 120
```

Each run:

1. pulls the requests changed since the last run (`GET /api/v1/muster/staffing-requests`);
2. works out what changed since the revision it last applied (`plan_changes`), and sends
   Muster `shift create` / `update` / `cancel` operations through `POST /api/sync/push`, with
   the slot id as the shift id. A shift that is already there is brought in line instead
   of duplicated; every change carries a reason ("Sentorin Detail: … (plan revision 2)"),
   which Muster's audit log keeps;
3. with `--offer-overtime` (needs `--publish`), sends each new open shift to Muster's
   overtime list for the position's rank title;
4. reads each slot's shift (`GET /api/shifts/{id}`) and reports the filled count and the
   overtime hours to Detail (`PUT .../fill`).

It keeps what it applied in a small JSON file (`--state`), so a restart neither duplicates
nor misses anything. Without `--publish`, shifts arrive as drafts for the scheduler to
review and publish, as the request's `muster_hints` ask. Requests for another agency code
are skipped.

### Tested against a real Muster

[`tools/real_muster_check.py`](../tools/real_muster_check.py) runs the whole story against
a running Muster with its demo data (`python -m app.seed --reset`): Detail plans a parade
with a festival, a note and a briefing, and approves it; the bridge creates every shift,
published and open, with the right post, times and note, and sends them to the overtime
list; three officers accept offers and the scheduler approves them; Detail shows "3 of 19
filled" with the overtime hours; the commander shortens the route and changes the note,
and only the changed shifts are touched while filled ones keep their officers; cancelling
the plan cancels every shift. Each step is checked.

## Try it without Muster

[`tools/mock_muster.py`](../tools/mock_muster.py) stands in for Muster: it checks the
signature, prints the open shifts it would create, and reports a fill back a moment
later. The README has the commands.

## Security notes

- Use HTTPS in production; the key and secret are bearer credentials.
- Rotate the API key by changing it on both servers; nothing else is tied to it.
- What crosses the connection is post names, map positions, times, counts and rank
  titles. Treat staffing requests as sensitive (they show where officers will stand)
  even though they hold no personal data.
