"""SQLite storage for plans, settings, the map-data cache and Muster deliveries.

One file, no server: right for a pilot. The functions here are the only place
that touches SQL, so moving to Postgres later changes this file only.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    id    INTEGER PRIMARY KEY CHECK (id = 1),
    data  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plans (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'draft'
                     CHECK (status IN ('draft', 'approved', 'changed', 'cancelled')),
    revision         INTEGER NOT NULL DEFAULT 0,
    data             TEXT NOT NULL,          -- features, event, excluded venues
    result           TEXT,                   -- last calculation
    approved_payload TEXT,                   -- the staffing request as approved (what Muster sees)
    approved_by      TEXT,
    approved_at      TEXT,
    muster_fill      TEXT,                   -- fill status reported back by Muster
    after_action     TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS osm_cache (
    key         TEXT PRIMARY KEY,
    data        TEXT NOT NULL,
    fetched_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS deliveries (
    id           TEXT PRIMARY KEY,
    plan_id      TEXT NOT NULL,
    event        TEXT NOT NULL,
    ok           INTEGER NOT NULL,
    status_code  INTEGER,
    error        TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS deliveries_plan ON deliveries (plan_id, created_at);
-- The department's own places: ones OpenStreetMap is missing, and corrections to ones it has.
-- A row with `replaces` set stands in for that map place (new name, kind or position);
-- category 'closed' hides it everywhere.
CREATE TABLE IF NOT EXISTS places (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    lat         REAL NOT NULL,
    lng         REAL NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    replaces    TEXT UNIQUE,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""

PLAN_JSON = ("data", "result", "approved_payload", "muster_fill", "after_action")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        return c

    # ------------------------------------------------------------ settings
    def get_settings(self) -> dict:
        with self._conn() as c:
            row = c.execute("SELECT data FROM settings WHERE id = 1").fetchone()
        return json.loads(row["data"]) if row else {}

    def put_settings(self, data: dict) -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO settings (id, data) VALUES (1, ?) "
                      "ON CONFLICT (id) DO UPDATE SET data = excluded.data", (json.dumps(data),))

    # ------------------------------------------------------------ plans
    @staticmethod
    def _plan(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        out = dict(row)
        for k in PLAN_JSON:
            out[k] = json.loads(out[k]) if out[k] else None
        return out

    def list_plans(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT id, name, status, revision, data, approved_at, updated_at FROM plans "
                             "ORDER BY updated_at DESC").fetchall()
        out = []
        for r in rows:
            ev = (json.loads(r["data"]) or {}).get("event") or {}
            out.append({"id": r["id"], "name": r["name"], "status": r["status"], "revision": r["revision"],
                        "date": ev.get("date"), "approved_at": r["approved_at"], "updated_at": r["updated_at"]})
        return out

    def get_plan(self, plan_id: str) -> dict | None:
        with self._conn() as c:
            return self._plan(c.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone())

    def create_plan(self, name: str, data: dict, result: dict | None) -> dict:
        pid, ts = uuid.uuid4().hex[:12], now_iso()
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO plans (id, name, data, result, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                      (pid, name, json.dumps(data), json.dumps(result) if result else None, ts, ts))
        return self.get_plan(pid)

    def update_plan(self, plan_id: str, **fields) -> dict | None:
        if not fields:
            return self.get_plan(plan_id)
        sets, vals = [], []
        for k, v in fields.items():
            sets.append(f"{k} = ?")
            vals.append(json.dumps(v) if k in PLAN_JSON and v is not None else v)
        sets.append("updated_at = ?")
        vals.append(now_iso())
        with self._lock, self._conn() as c:
            c.execute(f"UPDATE plans SET {', '.join(sets)} WHERE id = ?", (*vals, plan_id))
        return self.get_plan(plan_id)

    def delete_plan(self, plan_id: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM plans WHERE id = ?", (plan_id,))
            c.execute("DELETE FROM deliveries WHERE plan_id = ?", (plan_id,))

    def approved_plans(self, updated_since: str | None, statuses: tuple[str, ...]) -> list[dict]:
        q = f"SELECT * FROM plans WHERE approved_payload IS NOT NULL AND status IN ({','.join('?' * len(statuses))})"
        args: list = list(statuses)
        if updated_since:
            q += " AND updated_at >= ?"
            args.append(updated_since)
        with self._conn() as c:
            return [self._plan(r) for r in c.execute(q + " ORDER BY updated_at", args).fetchall()]

    def after_actions(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT id, name, after_action FROM plans WHERE after_action IS NOT NULL").fetchall()
        return [{"id": r["id"], "name": r["name"], **json.loads(r["after_action"])} for r in rows]

    # ------------------------------------------------------------ the department's places
    def list_places(self, bbox: tuple[float, float, float, float] | None = None) -> list[dict]:
        q, args = "SELECT * FROM places", []
        if bbox:
            q += " WHERE lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?"
            args = [bbox[0], bbox[2], bbox[1], bbox[3]]
        with self._conn() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY name", args).fetchall()]

    def get_place(self, place_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM places WHERE id = ?", (place_id,)).fetchone()
        return dict(row) if row else None

    def save_place(self, fields: dict, place_id: str | None = None) -> dict:
        ts = now_iso()
        with self._lock, self._conn() as c:
            if place_id is None and fields.get("replaces"):
                row = c.execute("SELECT id FROM places WHERE replaces = ?", (fields["replaces"],)).fetchone()
                place_id = row["id"] if row else None      # one correction per map place
            if place_id is None:
                place_id = uuid.uuid4().hex[:12]
                c.execute("INSERT INTO places (id, name, category, lat, lng, note, replaces, created_at, updated_at) "
                          "VALUES (?,?,?,?,?,?,?,?,?)",
                          (place_id, fields["name"], fields["category"], fields["lat"], fields["lng"],
                           fields.get("note") or "", fields.get("replaces"), ts, ts))
            else:
                c.execute("UPDATE places SET name = ?, category = ?, lat = ?, lng = ?, note = ?, updated_at = ? "
                          "WHERE id = ?", (fields["name"], fields["category"], fields["lat"], fields["lng"],
                                           fields.get("note") or "", ts, place_id))
        return self.get_place(place_id)

    def delete_place(self, place_id: str) -> None:
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM places WHERE id = ?", (place_id,))

    # ------------------------------------------------------------ cache
    def cache_get(self, key: str, max_age: float) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT data, fetched_at FROM osm_cache WHERE key = ?", (key,)).fetchone()
        if row and time.time() - row["fetched_at"] < max_age:
            return json.loads(row["data"])
        return None

    def cache_put(self, key: str, data: dict) -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO osm_cache (key, data, fetched_at) VALUES (?,?,?) ON CONFLICT (key) DO UPDATE "
                      "SET data = excluded.data, fetched_at = excluded.fetched_at", (key, json.dumps(data), time.time()))

    # ------------------------------------------------------------ deliveries
    def add_delivery(self, plan_id: str, event: str, ok: bool, status_code: int | None, error: str | None) -> dict:
        row = {"id": uuid.uuid4().hex[:12], "plan_id": plan_id, "event": event, "ok": int(ok),
               "status_code": status_code, "error": error, "created_at": now_iso()}
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO deliveries (id, plan_id, event, ok, status_code, error, created_at) "
                      "VALUES (:id, :plan_id, :event, :ok, :status_code, :error, :created_at)", row)
        return row

    def deliveries(self, plan_id: str | None = None, limit: int = 20) -> list[dict]:
        with self._conn() as c:
            if plan_id:
                rows = c.execute("SELECT * FROM deliveries WHERE plan_id = ? ORDER BY created_at DESC LIMIT ?",
                                 (plan_id, limit)).fetchall()
            else:
                rows = c.execute("SELECT * FROM deliveries ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
