"""Notes a sergeant leaves for the officers at a post ("watch the side door of Murphy's at closing").

A plan is recalculated often, and calculated posts get new ids and can shift a few metres
each time. So a note is stored with where its post stood, and after every calculation it
is put back on the same post:

  1. a post the planner placed keeps its id, so its note follows it wherever it is dragged;
  2. otherwise the nearest post of the same kind within 40 m;
  3. otherwise any post with officers within 25 m (say the planner kept that post as their own).

A note that finds no post is not dropped: it comes back in `unmatched_notes` so the planner
can move it to another post or delete it.
"""

from __future__ import annotations

import math

MATCH_M = 40.0
FALLBACK_M = 25.0


def _dist(a: dict, b: dict) -> float:
    kx = 111_320.0 * math.cos(math.radians((a["lat"] + b["lat"]) / 2))
    return math.hypot((a["lng"] - b["lng"]) * kx, (a["lat"] - b["lat"]) * 110_574.0)


def attach(result: dict, notes: list[dict]) -> dict:
    """Put each note on its post in `result["posts"]` (fields `note`, `note_key`)."""
    posts = [p for p in result.get("posts", []) if p["officers"] > 0]   # a barricade has nobody to read it
    for p in result.get("posts", []):
        p["note"], p["note_key"] = None, None
    taken: set[str] = set()
    unmatched = []
    for n in notes:
        free = [p for p in posts if p["id"] not in taken]
        target = None
        if n["post_id"].startswith("planner:"):
            target = next((p for p in free if p["id"] == n["post_id"]), None)
        if target is None:
            same = [(d, p) for p in free if p["source"] != "planner" and p["type"] == n["type"]
                    and (d := _dist(n, p)) <= MATCH_M]
            near = same or [(d, p) for p in free if (d := _dist(n, p)) <= FALLBACK_M]
            target = min(near, key=lambda dp: dp[0])[1] if near else None
        if target is None:
            unmatched.append(n)
            continue
        target["note"], target["note_key"] = n["text"], n["key"]
        taken.add(target["id"])
    result["unmatched_notes"] = unmatched
    return result
