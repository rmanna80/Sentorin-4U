# Sentorin Detail

**Event staffing planner for police departments.** Draw the parade route or the event's
streets on a map, describe the event, and Detail works out the fewest officers needed by
placing each one where they watch the most: which corners need an officer, which side
streets only need a barricade that a nearby officer can watch, which bars and busy places
need their own officer, and how holidays, alcohol, night hours, weather and past incidents
bring officers closer together. Officers on standby at the station back up the detail. A commander approves the plan, and **Sentorin Muster** picks it up
as open shifts to fill from the overtime list.

Detail is a separate app from Muster. They connect through a small API (see
[Connecting Muster](docs/MUSTER_INTEGRATION.md)); neither writes into the other's database.

> All demo and test data is synthetic. A pilot stays on synthetic data until the
> security, legal, procurement and hosting reviews are complete. This is not a CJIS
> compliance claim.

## What a plan gives you

- **One headcount with its reasons**: every line of the breakdown says why it is there
  ("7 intersections: 1 on a major road × 2, 6 side streets × 1").
- **Posts on the map**: closures, staging and dispersal, busy-place posts and foot posts,
  each with its report and release time.
- **The fewest foot posts** that keep the route, and every barricaded side street, within
  reach of an officer, found by an exact optimiser where it can finish in time
  ("proven fewest"). In an event area only streets and busy places count, and foot posts
  never exceed what the crowd needs.
- **Several sites in one plan**: draw as many event areas as the event has. Each is planned
  on its own, with its own crowd (typed in, or its share of the event's), density, reach
  and line in the breakdown.
- **Station standby as backup**: no response team or relief officers on the detail when
  the station is close. A flat crowd ratio is shown for comparison, not used as a headcount.
- **Places around the event** from OpenStreetMap (bars, venues, attractions, transit,
  schools, parks), weighted by the hours of the event, plus hotspots you mark yourself.
- **The department's own places**: add a bar or building OpenStreetMap is missing, rename
  or re-type a map place (a restaurant that is a bar at night), or mark one closed. Saved
  once, used by every plan, even when the map service is down.
- **Commander control**: "Keep as my post" locks any calculated post in place (drag it,
  change its officers), and the next calculation plans around it. "Copy" turns last year's
  plan into this year's draft.
- **Notes for the officers at each post**: "Add note" on any post with officers ("Watch the
  side door of Murphy's at closing"). Notes stay with their post when the plan is
  recalculated, print with the plan, and go to Muster at the start of each officer's shift
  note. The event's briefing goes to everyone on the detail.
- **Sectors with a supervisor each**: the posts are split into sectors (a stretch of the
  route or a slice of an area) with about the same number of officers, one sergeant per
  sector, like ICS divisions. List your radio channels in Settings and command gets the
  first, sectors take the rest.
- **A printed operations plan** laid out like the Incident Action Plan forms departments
  already use for events: objectives and briefing (ICS 202), map, who is in charge and the
  radio plan (ICS 203/205), road closures, and one assignment sheet per sector (ICS 204)
  with each post's times, instructions and lines to write officers' names on.
- **Road closures and vehicle barriers**: every closure says what holds it, a block vehicle
  (DPW truck, plow or water-filled barrier) or barricades, with the equipment count. After
  the Waukesha parade attack, CISA's vehicle-ramming guidance is to block vehicle access to
  crowds; a plan with barricade-only closures on a crowded route says so, and an elevated
  or high threat level puts block vehicles at more closures.
- **Hours and cost**: officer, supervisor and command hours for the plan, and a cost when
  the department enters its hourly rates (with a call-out minimum if the contract has one).
- **Files for other tools**: KML for Google Earth, ArcGIS Field Maps and TAK (ATAK, iTAK,
  WinTAK), GeoJSON, the assignment list as CSV, and a **public road-closure map** with the
  route, areas and closures only (no officer posts or notes) for residents and the press.
- **Crowd room check** (Jacobs method): how many people the drawn standing space holds at
  2 per m², and a warning when the expected crowd would be dense.
- **Risk factors** for event type, alcohol, holidays and high-activity days (July 4th, New
  Year's Eve, St. Patrick's Day, Thanksgiving Eve…), night, weekend, incidents, threat
  level, VIPs and the National Weather Service forecast. They shorten each officer's
  reach, so risky days add posts where they matter.
- **A range** (what happens if the crowd is smaller or bigger), counts before, during and
  after the event, and shift splits for long details.
- **Approve → Muster**: a versioned staffing request with one slot per officer; Muster
  reports back how many it filled and the overtime hours. The **Muster bridge** keeps
  Muster's open shifts in step with approved plans through both apps' public APIs, and has
  been run against a real Muster: shifts created, offered on the overtime list, taken by
  officers, filled counts back in Detail, changes and cancellations applied.
- **After-action records** that, over time, show whether the department's numbers run
  high or low.

How the number is worked out, with every default and where it came from:
[docs/HOW_THE_NUMBER_IS_CALCULATED.md](docs/HOW_THE_NUMBER_IS_CALCULATED.md).

## Run it on your computer (Windows / PowerShell)

Needs Python 3.11 or newer.

```powershell
git clone https://github.com/rmanna80/Sentorin-4U.git
cd Sentorin-4U
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
cd backend
python -m uvicorn detail.main:app --reload --port 8100
```

Open <http://127.0.0.1:8100>. Plans are saved in `data\detail.db` (created on first run).

Detail uses port **8100** because Muster's development server uses 8000, so both can run
side by side. If a browser ever shows Muster's sign-in page at Detail's address, it is
Muster's offline copy left in the browser; reload once and Detail removes it.

### Your first plan

1. Type the town in **Find a town or address** on the map.
2. **Parade route**: click along the route from start to finish, then click the last
   point again. Or **Event area**: outline the area and click the first point to close it.
3. Fill in **When and what**: date, times, expected crowd, alcohol, and so on.
   **Get forecast** fills the weather from the National Weather Service (US, about 7 days ahead).
4. Check **Places nearby**: untick anything that does not apply to this event, use **Edit**
   to fix a wrong name or kind or mark a place closed, and **+ Add a missing place** for
   a bar or building the map does not have.
5. **Calculate staffing**. Click any post in the list to find it on the map; tick
   **Show each post's reach** to see the coverage circles. **Add note** leaves instructions
   for the officers at a post.
6. **Save**, then **Approve and send** to hand the plan to Muster.
7. **Print operations plan** for the briefing, or download the map for field apps, the
   assignments, or the public road-closure map.

Set the department's own numbers under **Settings**: first the **station** (Pick on map),
then foot-post reach, closure staffing, block vehicles, radio channels, hourly rates,
supervisor ratio, rank titles (use Muster's, e.g. "Patrol Officer", so overtime offers
reach the right list) and department dates. The defaults are starting points, not standards.

## Connect Muster

Full guide: [docs/MUSTER_INTEGRATION.md](docs/MUSTER_INTEGRATION.md). In short: set
`DETAIL_MUSTER_API_KEY` on Detail; Muster pulls approved plans from
`/api/v1/muster/staffing-requests` with that key and reports fills back. Optionally set a
webhook URL and secret so approvals are pushed immediately (HMAC-signed).
[`integrations/muster/detail_connector.py`](integrations/muster/detail_connector.py) is
reference code for Muster's side.

### The Muster bridge (no changes to Muster)

[`integrations/muster/muster_bridge.py`](integrations/muster/muster_bridge.py) runs next to
Muster and signs in with a scheduling account. Each run it pulls approved plans from Detail,
creates, updates or cancels the matching shifts in Muster (one shift per slot, so it never
duplicates), optionally sends new open shifts to the overtime list, and reports the filled
count and overtime hours back to Detail.

```powershell
$env:DETAIL_MUSTER_API_KEY="dev-key"; $env:MUSTER_BRIDGE_PASSWORD="..."
python integrations\muster\muster_bridge.py --detail-url http://127.0.0.1:8100 `
  --muster-url http://127.0.0.1:8000 --agency VGPD --user detail.bridge --publish --offer-overtime --every 120
```

Without `--publish` the shifts arrive as drafts for the scheduler to review.
`python tools\real_muster_check.py` runs the whole story against a running Muster with its
demo data (plan, shifts, overtime, fills, changes, cancellation) and checks each step.

### Demo the connection with a pretend Muster

Two PowerShell windows, both in the repository folder with the virtual environment active:

```powershell
# window 1: Detail, set up to push to the pretend Muster
$env:DETAIL_MUSTER_API_KEY="dev-key"
$env:DETAIL_MUSTER_WEBHOOK_URL="http://127.0.0.1:8090/webhook"
$env:DETAIL_MUSTER_WEBHOOK_SECRET="dev-secret"
cd backend; python -m uvicorn detail.main:app --port 8100
```

```powershell
# window 2: the pretend Muster
$env:DETAIL_URL="http://127.0.0.1:8100"; $env:DETAIL_MUSTER_API_KEY="dev-key"; $env:DETAIL_MUSTER_WEBHOOK_SECRET="dev-secret"
python tools\mock_muster.py
```

Approve a plan: window 2 lists the open shifts Muster would create. Reopen the plan a
couple of seconds later and the approve panel shows "N of M slots filled".

## Settings (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `DETAIL_DB_PATH` | `data/detail.db` | SQLite file for plans and settings |
| `DETAIL_UI_PASSWORD` | (none) | Password for the planner screens. **Set it on any server others can reach.** |
| `DETAIL_PUBLIC_URL` | (none) | Detail's address, used in links sent to Muster |
| `DETAIL_MUSTER_API_KEY` | (none) | Turns on the Muster API (Bearer token) |
| `DETAIL_MUSTER_WEBHOOK_URL` / `_SECRET` | (none) | Push approvals to Muster |
| `DETAIL_CONTACT_EMAIL` | `admin@example.com` | Sent to OpenStreetMap services, as their usage policies ask |
| `DETAIL_OVERPASS_URL` | public Overpass | Map data server for places and roads |
| `DETAIL_NOMINATIM_URL` | public Nominatim | Address search |
| `DETAIL_SOLVER_SECONDS` | `8` | Time allowed for the exact fewest-posts solver |
| `DETAIL_OSM_FIXTURE` | (none) | Read map data from a file instead (tests, offline demos) |

The public OpenStreetMap servers (map tiles, Overpass, Nominatim) are free with
fair-use limits; that is fine for a pilot. For production, point these at a paid
provider or a self-hosted copy. Map data is cached in the database for 3 days.

## Deploy on Render

`render.yaml` describes one web service with a 1 GB disk for the database. In Render:
**New → Blueprint**, pick this repository, then fill in the values marked `sync: false`.
**Always set `DETAIL_UI_PASSWORD`**: a plan shows where officers will stand.

## Tests

```powershell
pip install -r requirements-dev.txt
cd backend; python -m pytest                   # engine, scenarios, API, exports, Muster contract and bridge
python -m playwright install chromium
python tests\e2e_smoke.py                      # browser: draw, calculate, approve, pretend-Muster fills
```

The synthetic town (`backend/tests/fixtures/make_town.py`) is a made-up street grid with
a major road, three bars together, a museum, a school and a hospital. The bigger synthetic
village (`make_village.py`) has a 1.6 km Main Street, a state route, a diagonal county road,
dead ends, a village green, a bar row and about 40 places; `tests/test_scenarios.py` runs 15
kinds of events on it (parades, loops, closed festivals, several sites, New Year's Eve, high
threat, two-shift days, huge crowds) and checks every plan adds up and holds together.

## Layout

```
backend/detail/       server: engine.py (the calculation, sectors, barriers, hours), api.py (planner),
                      integration.py (Muster API), muster.py (staffing request + webhooks), exports.py
                      (KML, GeoJSON, CSV), notes.py, library.py, osm.py, weather.py, calendar_factors.py, venues.py
backend/tests/        unit, API and contract tests; e2e_smoke.py; fixtures/
frontend/             the planner screens and the printed operations plan (print.html), plain JavaScript,
                      Leaflet + Geoman, no build step
contracts/            staffing request JSON schema and an example
integrations/muster/  reference connector for Muster's side, and the Muster bridge
tools/                mock_muster.py (pretend Muster for demos), real_muster_check.py (end to end with Muster)
docs/                 how the number is calculated; connecting Muster
```

## Next steps

- User accounts and roles (planner, approving commander), sign-in shared with Muster
- Postgres instead of SQLite when more than one department uses it
- Describe the event in plain English and have the form filled in
- Learn the factors from after-action records and call history at past events
- Multi-day events and saved templates ("same as last year's parade")
- Live event day: officers' locations on the map from Muster, posts marked on or off post
- Offline map tiles for command posts with poor signal
