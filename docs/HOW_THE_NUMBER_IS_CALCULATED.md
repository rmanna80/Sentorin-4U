# How Sentorin Detail calculates staffing

Written for the commander who has to stand behind the number. Detail plans by
**placement**: put each officer where they watch the most, and count only the officers
those places need. It does not multiply a crowd ratio into a headcount. Every line of a
plan's breakdown comes from one of the steps below, and every default is a department
setting (Settings screen), not something fixed in the code.

## The short version

```
people on duty = officers at closed intersections (major roads)
               + staging and dispersal + busy places (bars, venues) + posts you place
               + the fewest foot posts that keep the route, and every barricaded side
                 street, within reach of an officer
               + foot posts in an event area, placed where they reach the most people,
                 never more than the crowd needs
               + supervisors and event command
```

Officers on **standby at the station** answer calls and surges and cover breaks, so the
detail carries no response team, reserve or relief officers when the event is within
reach of the station (2.5 km by default).

## Step by step

### 1. The ground

- **Parade route** (line): the road plus a strip of spectators on each side (default 5 m
  deep, editable per route). Everyone along it should be within reach of an officer.
- **Event area** (polygon): only the ground people use counts, meaning **streets** (20 m
  either side of the centre line) and the space around **busy places**. Yards, fields,
  parking lots behind buildings and water do not. If you draw most of a town, Detail says
  so and still plans only for where people gather.
- **Several areas** (a festival ground, a fireworks lawn, a craft market) are each planned
  on their own and each gets its own line in the breakdown. Give an area its own expected
  crowd in its card ("Crowd here"); areas without one share the event's crowd by how much
  standing room each has. Ground where two areas overlap counts once, and a road between
  two areas that both close their roads gets no closure, since it is inside the event.
- **Places nearby** come from OpenStreetMap: bars, pubs and nightclubs, liquor stores,
  stadiums and theatres, tourist attractions and landmarks, train and bus stations,
  parks, schools, markets, places of worship, restaurants, hotels. Hospitals are listed
  so the plan can remind you to keep their access clear. Places up to 150 m outside the
  drawing count. Any place can be switched off for one plan. The department can add places
  the map is missing, correct a name or kind, or mark a place closed; those changes apply
  to every plan. You can also mark plan-only hotspots (a known trouble corner, a fireworks
  launch site) with a weight from 1 to 5.

### 2. Posts that must be there

| Post | Rule (default) |
|---|---|
| Major-road closures | 2 officers where the route crosses a trunk, primary or secondary road. They also watch the crowd on their corner. |
| Side-street closures | **Barricade, no officer.** Every barricade must be within reach of some officer, so one foot post between two side streets watches both. Set "officers at side-street closures" to 1 to staff them instead. |
| Roads into an event area | When "Close roads into this area" is ticked, the same rules apply where roads cross the area's edge ("Main Street — west edge"). With no parade route, the foot posts that keep these barricades in sight get their own line ("Foot posts watching barricaded streets"). |
| Staging and dispersal | 2 officers where the parade forms up, 2 where it breaks up. A loop route forms up and breaks up in one place: one post of 2. When the route starts or ends on a closed crossing, one post holds both jobs (its officers are the end's 2 plus the closure's own), so the map never shows two markers on one corner. |
| Busy places | Places within 60 m of each other form a cluster. A cluster scoring 6 or more gets its own officer. Two bars open at the time of the event score 6. |
| Posts you place | Always included, with the number of officers you set. A post you place within 25 m of an automatic closure replaces it. |

**How much a place counts** depends on what it is and when the event runs. Weights:
bar 3, venue 2.5, attraction 2, transit 2, liquor store 1.5, park 1.5, school 1.5,
market 1.5, place of worship 1, restaurant 0.75, hotel 0.75. Each is scaled by the hours
of the event: a bar counts fully from 5 pm to 3 am and at 40% in the daytime; a school
counts fully on weekdays 7 am–5 pm and at 10% otherwise.

### 3. The fewest foot posts

This is where Detail lowers the number. Each officer watches about **80 m** (the
"foot-post reach"). The reach is shorter in a dense crowd (×0.75), longer in a light one
(×1.2), and shorter on higher-risk days (step 4).

- **Along a route**, Detail finds the fewest extra posts so that 95% of the route
  (weighted toward busy places) **and every barricade** is within reach, counting the
  officers already at closures, staging, dispersal and busy places. Street corners are
  preferred spots because an officer there sees two ways. It solves this exactly with a
  mixed-integer program (SciPy's HiGHS solver) when it can finish within a few seconds,
  and says **"proven fewest"** when it did.
- **In each event area**, foot posts go where each one reaches the most people and busy
  places, and there are **never more than that area's crowd needs** (its crowd ÷ 500 ×
  risk factor, at least 1 when people are expected). Each area also gets its own reach from
  its own density, so a packed fireworks lawn gets officers closer together than a quiet
  market.
  The plan says how many it would take to cover every street, so the commander can see
  what the cap saved. If the crowd fills the area, fewer posts than the cap may be enough.

### 4. Risk factors

Factors multiply together (capped at 2.5). By default they **bring officers closer
together**: reach ÷ √factor, never below 70% of the normal reach. A risky day adds posts
where they are needed, not a reserve of bodies.

| Factor | Default |
|---|---|
| Event type | parade 1.0, festival 1.0, concert 1.2, sporting 1.1, fireworks 1.1, demonstration 1.3, market 0.8 |
| Alcohol served at the event | × 1.5 |
| Bars open nearby during the event | × (1 + 0.05 per bar), up to × 1.3 |
| High-activity day (July 4th, New Year's Eve and Day, St. Patrick's Day, Cinco de Mayo, Halloween, Thanksgiving Eve) | × 1.25 |
| Other federal holiday | × 1.1 |
| Department dates (homecoming, a parade held the Sunday before St. Patrick's Day) | your factor |
| Runs into the night (ends after 9 pm) | × 1.15 |
| Friday or Saturday night | × 1.1 more |
| Past incidents at this event | minor × 1.1, serious × 1.3 |
| Threat level | elevated × 1.25, high × 1.5 |
| VIP attending | × 1.15 |
| Weather | hot × 1.1, severe × 1.2; rain likely shrinks the expected crowd to 85% |

### 5. The crowd ratio, for comparison

The plan always shows what a flat ratio would give: **1 officer per 500 attendees** is the
default in CNA's public safety staffing calculator, taken from the *Special Events
Contingency Planning Job Aids Manual*. In Detail that ratio only caps foot posts in an
event area. A department that is required to staff to a ratio can turn on **"also use it
as a minimum headcount"**; any shortfall then doubles up the busiest posts, and the rest
is held in reserve.

### 6. Backup, supervision, time

- **Standby at the station**: with the station within 2.5 km (set its location under
  Settings → Pick on map), the detail has no response team and no break relief. If the
  station is farther, the plan adds a 2-officer response team for crowds of 1,000+, and
  break relief (1 per 8 posted officers) for details over 5 hours, and it says why.
- **Supervisors**: 1 sergeant per 8 officers. **Event command**: 1 lieutenant once the
  detail reaches 15 people.
- **Times**: closures and staging start 60 minutes before the event, foot posts 30
  minutes before, and everyone stays 45 minutes after it ends for dispersal. A detail
  longer than 10 hours is split into shifts.
- **The range**: the plan is recalculated for a smaller and a larger crowd (75%–135% of an
  entered crowd) so you can see how much the number depends on the crowd guess.

### 7. Sectors, radio, closures and hours (they don't change the number)

- **Sectors**: the staffed posts are put in order along the route (start to finish), then
  around each event area (clockwise), and cut into as many sectors as there are
  supervisors, each with about the same number of officers. Barricades join the sector of
  the officer who watches them. Each sector gets a supervisor position of its own in
  Muster, placed where its officers are.
- **Radio**: list the channels in Settings, command first ("Ch 1 Command, Ch 3 Events A,
  Ch 4 Events B"). Command, supervisors and the station use the first; sectors take the
  rest in turn. Without channels, the printed plan leaves lines to write them in.
- **What closes each road**: a block vehicle (DPW truck, plow or water-filled barrier) at
  the major-road closures by default; the setting can be every closure on the route, every
  closure, or none. An elevated or high threat level raises it one step. Each closure also
  needs barricades (2 by default). When a route with 1,000 or more people has side streets
  closed by barricades only, the plan says so: a car can drive through a sawhorse, and
  CISA's vehicle-ramming guidance after the Waukesha parade attack is to block vehicle
  access where traffic can reach the crowd.
- **Hours and cost**: each officer's hours on post (report to release), supervisors and
  command for the whole detail, relief and response teams for their windows; each person
  is paid at least the department's minimum hours, if it has one. With hourly rates
  entered per rank, the plan shows a cost.
- **Room for the crowd** (Jacobs method): standing space × 2 people per m² is the most it
  holds before it is a dense crowd; past 2 per m² the plan warns, past 4 it warns of crush
  risk.

## What it does not know (yet)

- **Your history.** The after-action record (actual crowd, officers used, "too few / about
  right / too many") is the start of this. After three events rated "about right", the
  Settings screen shows what your department actually ran at. It suggests; it never
  changes a setting by itself.
- **OpenStreetMap is only as good as its mappers.** Small towns can be missing bars or
  have old names. Check the places list and mark what is missing as hotspots.
- **Intelligence and judgement.** Threat level is one dropdown. A protest with known
  counter-protesters, a dignitary's protection detail, or a specific threat needs a
  commander's plan. Detail gives the floor, not the ceiling.
- **Opening hours.** Places are weighted by type and time of day, not their actual hours.
