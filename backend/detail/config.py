"""Server settings (environment) and the department's planning defaults.

Environment variables are for deployment and secrets. Planning defaults are the
department's own numbers: they are stored in the database and edited on the
Settings screen, so a chief can change them without a code change.
"""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Env:
    db_path: Path
    frontend_dir: Path
    ui_password: str | None          # when set, the planner screens ask for it (HTTP Basic)
    muster_api_key: str | None       # Muster sends this as "Authorization: Bearer ..."
    muster_webhook_url: str | None   # where approvals are pushed (optional; Muster can also pull)
    muster_webhook_secret: str | None
    public_url: str | None           # https://... where the planner is opened (used in links sent to Muster)
    overpass_url: str
    nominatim_url: str
    contact_email: str | None        # added to the User-Agent sent to OpenStreetMap services
    osm_fixture: Path | None         # tests and offline demos: read map data from this file instead of Overpass
    solver_seconds: float


def get_env() -> Env:
    fixture = os.environ.get("DETAIL_OSM_FIXTURE")
    return Env(
        db_path=Path(os.environ.get("DETAIL_DB_PATH", ROOT / "data" / "detail.db")),
        frontend_dir=Path(os.environ.get("DETAIL_FRONTEND_DIR", ROOT / "frontend")),
        ui_password=os.environ.get("DETAIL_UI_PASSWORD") or None,
        muster_api_key=os.environ.get("DETAIL_MUSTER_API_KEY") or None,
        muster_webhook_url=os.environ.get("DETAIL_MUSTER_WEBHOOK_URL") or None,
        muster_webhook_secret=os.environ.get("DETAIL_MUSTER_WEBHOOK_SECRET") or None,
        public_url=(os.environ.get("DETAIL_PUBLIC_URL") or "").rstrip("/") or None,
        overpass_url=os.environ.get("DETAIL_OVERPASS_URL", "https://overpass-api.de/api/interpreter"),
        nominatim_url=os.environ.get("DETAIL_NOMINATIM_URL", "https://nominatim.openstreetmap.org"),
        contact_email=os.environ.get("DETAIL_CONTACT_EMAIL") or None,
        osm_fixture=Path(fixture) if fixture else None,
        solver_seconds=float(os.environ.get("DETAIL_SOLVER_SECONDS", "8")),
    )


# Starting values. Every one of these is a department decision; the Settings
# screen shows them with a note on where each default came from.
DEFAULT_SETTINGS: dict = {
    "agency_name": "Your Police Department",
    "agency_code": "",                   # must match the agency code in Muster
    "timezone": "America/New_York",

    # Crowd ratio. 1 officer per 500 attendees is the default in CNA's public
    # safety staffing calculator, taken from the Special Events Contingency
    # Planning Job Aids Manual. Detail plans by placement: the ratio caps how many
    # foot posts a large event area gets and is shown for comparison. Turn on
    # crowd_ratio_floor to also use it as a minimum headcount.
    "attendees_per_officer": 500,
    "crowd_ratio_floor": False,

    # Coverage: how far one officer on a foot post is expected to watch and reach.
    "foot_post_radius_m": 80,
    "officers_per_foot_post": 1,         # 2 = pairs
    "coverage_target": 0.95,             # share of the (weighted) ground that must be within reach
    "traffic_post_coverage_share": 1.0,  # an officer at a closed corner also watches the crowd there
    "risk_shrinks_reach": True,          # holidays, alcohol, night, threat: officers stand closer together
    "area_streets_only": True,           # in an event area, cover streets and busy places, not yards and fields
    "street_watch_m": 20,

    # Roads
    "major_crossing_officers": 2,        # trunk / primary / secondary roads
    "minor_crossing_officers": 0,        # 0 = barricade the side street; an officer nearby watches it
    "barricades_must_be_watched": True,  # every barricade within reach of some officer
    "route_end_posts": 2,                # officers at the staging area and again at dispersal
    # What closes each road. After vehicle-ramming attacks on parades (Waukesha, 2021), CISA's Vehicle
    # Ramming Action Guide recommends blocking vehicle access to crowds; many departments park DPW
    # trucks or plows across closed crossings. major | route | all | none. Elevated or high threat
    # raises it one step.
    "block_vehicles_at": "major",
    "barricades_per_closure": 2,
    "road_half_width_m": 6,
    "spectator_depth_m": 5,              # depth of the crowd on each side of a parade route
    "area_usable_share": 0.5,            # share of a drawn area people can stand in (buildings, lots)

    # Places nearby
    "venue_buffer_m": 150,               # places this far outside the area still count
    "cluster_radius_m": 60,
    "hotspot_post_threshold": 6.0,       # a cluster scoring this much gets its own post
    "venue_weights": {
        "bar": 3.0, "alcohol_shop": 1.5, "venue": 2.5, "attraction": 2.0, "transit": 2.0,
        "park": 1.5, "school": 1.5, "market": 1.5, "worship": 1.0, "food": 0.75, "hotel": 0.75,
    },

    # Factors (multiply the crowd demand)
    "event_type_factors": {
        "parade": 1.0, "festival": 1.0, "concert": 1.2, "sporting": 1.1, "fireworks": 1.1,
        "demonstration": 1.3, "market": 0.8, "holiday_crowd": 1.0, "other": 1.0,
    },
    "alcohol_factor": 1.5,
    "bar_factor_per_bar": 0.05,
    "bar_factor_max": 0.3,
    "high_activity_day_factor": 1.25,
    "holiday_factor": 1.1,
    "weekend_night_factor": 1.1,
    "night_factor": 1.15,
    "incident_factors": {"none": 1.0, "minor": 1.1, "serious": 1.3},
    "threat_factors": {"low": 1.0, "elevated": 1.25, "high": 1.5},
    "vip_factor": 1.15,
    "weather_factors": {"normal": 1.0, "cold": 1.0, "rain": 1.0, "hot": 1.1, "severe": 1.2},
    "rain_attendance_share": 0.85,
    "multiplier_cap": 2.5,
    "custom_dates": [],                  # [{"date": "07-04" or "2027-06-12", "name": "...", "factor": 1.3}]

    # Backup: officers on standby at the station answer calls and surges, so the
    # detail carries no response team or reserve when the event is within reach.
    "standby_at_station": True,
    "station_name": "",
    "station_lat": None,
    "station_lng": None,
    "standby_reach_m": 2500,
    "standby_covers_breaks": True,       # standby officers also relieve posts for breaks

    # People
    "supervisor_span": 8,
    "command_threshold": 15,
    "response_team_size": 2,
    "response_team_min_attendance": 1000,
    "break_relief_after_hours": 5,
    "break_relief_ratio": 8,
    "max_shift_hours": 10,
    "pre_event_minutes": 60,
    "dispersal_minutes": 45,
    "foot_post_lead_minutes": 30,

    # Names Muster uses for overtime offers: use the same rank titles as Muster ("Patrol Officer")
    "rank_titles": {"officer": "Officer", "supervisor": "Sergeant", "command": "Lieutenant"},

    # Radio plan (ICS 205): the first channel is command; sectors take the rest in turn.
    # e.g. "Ch 1 Command, Ch 3 Events A, Ch 4 Events B". Blank prints lines to fill in by hand.
    "radio_channels": "",

    # Cost estimate: hourly overtime rate by rank (0 = don't estimate) and the minimum hours paid
    # per person per shift (call-out minimum in many contracts).
    "hourly_rates": {"officer": 0, "supervisor": 0, "command": 0},
    "minimum_billable_hours": 0,
}


def merged_settings(stored: dict | None) -> dict:
    """Defaults with the department's stored values laid over them (nested dicts merged)."""
    out = copy.deepcopy(DEFAULT_SETTINGS)
    for k, v in (stored or {}).items():
        if k not in out:
            continue
        if isinstance(out[k], dict) and isinstance(v, dict):
            out[k].update(v)
        else:
            out[k] = v
    return out
