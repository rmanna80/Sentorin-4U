# How Sentorin Detail calculates staffing

Written for the commander who has to stand behind the number. Every line of a plan's
breakdown comes from one of the steps below, and every default is a department setting
(Settings screen) rather than something fixed in the code.

## The short version

```
people on duty = posts that must be staffed
               + the fewest foot posts that keep the whole area within reach of an officer
               + crowd-size reinforcement (only if the crowd needs more people than the posts give)
               + response team + break relief + supervisors + event command
```

The two halves check each other. **Coverage** asks "how many officers does it take to
reach every part of this ground?" **Crowd size** asks "how many officers does a crowd
this big, on this day, need?" The plan uses whichever is larger and says which one
decided it ("Coverage drives this number…" or "Crowd size drives this number…").

## Step by step

### 1. The ground

- **Event area** (polygon): the whole area is covered. A share of it counts as standing
  room for the crowd estimate (default 50%, because buildings and lots take space).
- **Parade route** (line): the road itself plus a strip of spectators on each side
  (default 5 m deep, editable per route).
- **Places nearby** come from OpenStreetMap: bars, pubs and nightclubs, liquor stores,
  stadiums and theatres, tourist attractions and landmarks, train and bus stations,
  parks, schools, markets, places of worship, restaurants, hotels. Hospitals are listed
  so the plan can remind you to keep their access clear. Places up to 150 m outside the
  drawing count. Any place can be switched off, and you can mark your own hotspots
  (a known trouble corner, a fireworks launch site) with a weight from 1 to 5.

### 2. Posts that must be staffed

| Post | Rule (default) |
|---|---|
| Route crossings | Every road that meets or crosses the parade route is closed. 2 officers on major roads (trunk, primary, secondary), 1 on side streets. Side streets can be set to 0 = barricade only. |
| Road closures into an area | When "Close roads into this area" is ticked, every road crossing the area's edge gets a closure post, named by the edge ("Main Street — west edge"). |
| Staging and dispersal | 2 officers where the parade forms up, 2 where it breaks up. |
| Busy places | Places within 60 m of each other form a cluster. A cluster that scores 6 or more gets its own post. Two bars open at the time of the event score 6. |
| Posts you place | Always included, with the number of officers you set. A post you place within 25 m of an automatic closure replaces it. |

**How much a place counts** depends on what it is and when the event runs. Weights:
bar 3, venue 2.5, attraction 2, transit 2, liquor store 1.5, park 1.5, school 1.5,
market 1.5, place of worship 1, restaurant 0.75, hotel 0.75. Each is scaled by the hours
of the event: a bar counts fully from 5 pm to 3 am and at 40% in the daytime; a school
counts fully on weekdays 7 am–5 pm and at 10% otherwise; a place of worship counts
fully on weekend mornings.

### 3. The fewest foot posts

This is the "least number of people" part. Every point of the drawn ground should be
within the **foot-post reach** of an officer (default 80 m: how far one officer is
expected to watch and get to quickly). The reach shrinks in a dense crowd (×0.75) and
grows in a light one (×1.2).

Detail lays a fine grid over the ground, gives each point a weight (1, plus more near
busy places), and picks the fewest posts that put at least **95%** of that weight within
reach. Officers already standing at closures count for half the reach, because their
job is traffic.

It solves this exactly with a mixed-integer program (SciPy's HiGHS solver) when it can
finish within a few seconds, and says **"proven fewest"** when it did. Otherwise it uses
a greedy method with clean-up, and says so.

### 4. Crowd size

```
crowd officers = expected crowd × combined factor ÷ attendees per officer
```

- **Attendees per officer** defaults to **500**: the default in CNA's public safety
  staffing calculator, taken from the *Special Events Contingency Planning Job Aids
  Manual*. Departments and cities differ widely on this (Minneapolis asks event
  organisers for 1 per 500 with alcohol and 1 per 1,000 without), so set your own.
- **Expected crowd**: what you enter, or an estimate from the standing room × density
  (light 0.5, moderate 1, dense 2 people per m²). An estimate is flagged on the plan.
- **Factors** multiply together, capped at 2.5:

| Factor | Default |
|---|---|
| Event type | parade 1.0, festival 1.0, concert 1.2, sporting 1.1, fireworks 1.1, demonstration 1.3, market 0.8 |
| Alcohol served at the event | × 1.5 |
| Bars open nearby during the event | × (1 + 0.05 per bar), up to × 1.3 |
| High-activity day (July 4th, New Year's Eve and Day, St. Patrick's Day, Cinco de Mayo, Halloween, Thanksgiving Eve) | × 1.25 |
| Other federal holiday | × 1.1 |
| Department dates (homecoming, town festival) | your factor |
| Runs into the night (ends after 9 pm) | × 1.15 |
| Friday or Saturday night | × 1.1 more |
| Past incidents at this event | minor × 1.1, serious × 1.3 |
| Threat level | elevated × 1.25, high × 1.5 |
| VIP attending | × 1.15 |
| Weather | hot × 1.1, severe × 1.2; rain likely shrinks the expected crowd to 85% |

If the crowd needs more officers than the posts give, the difference doubles up the
busiest posts (at most 2 extra each) and any remainder is held as a central reserve.

### 5. People around the posts

- **Response team**: 2 officers, mobile, for crowds of 1,000+.
- **Break relief**: 1 per 8 posted officers when the detail runs over 5 hours.
- **Supervisors**: 1 sergeant per 8 officers.
- **Event command**: 1 lieutenant once the detail reaches 15 people.
- **Shifts**: a detail longer than 10 hours is split into shifts, and the plan shows both
  the number on duty at once and the total people needed.

### 6. Times

Closures and staging start 60 minutes before the event, foot posts 30 minutes before,
and everyone stays 45 minutes after it ends for dispersal. The plan shows the count
before, during and after the event, and each post's report and release time goes to Muster.

### 7. The range

The plan is recalculated for a smaller and a larger crowd (75%–135% of an entered crowd;
60%–150% of an estimate) and shows the range, so you can see how much the number depends
on the crowd guess.

## What it does not know (yet)

- **Your history.** The after-action record (actual crowd, officers used, "too few / about
  right / too many") is the start of this. After three events rated "about right", the
  Settings screen shows what ratio your department actually ran at. It suggests; it never
  changes a setting by itself.
- **OpenStreetMap is only as good as its mappers.** Small towns can be missing bars or
  have old names. Check the places list and mark what is missing as hotspots.
- **Intelligence and judgement.** Threat level is one dropdown. A protest with known
  counter-protesters, a dignitary's protection detail, or a specific threat needs a
  commander's plan; Detail gives the floor, not the ceiling.
- **Opening hours.** Places are weighted by type and time of day, not their actual hours.
