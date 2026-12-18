"""The single SQLite file that holds all state (decision D2).

One connection per thread, WAL mode, short transactions. Tables are added here
as milestones need them; every statement is idempotent so `init()` can run on
every start.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Building catalog: one row per device; `series` is a JSON list of the
-- sensor series the device produces.
CREATE TABLE IF NOT EXISTS devices (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    floor       INTEGER NOT NULL,
    zone        TEXT,
    unit        TEXT,
    description TEXT NOT NULL,
    series      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sensor_readings (
    sensor TEXT NOT NULL,
    ts     TEXT NOT NULL,          -- 'YYYY-MM-DD HH:MM', building local time
    value  REAL NOT NULL,
    PRIMARY KEY (sensor, ts)
) WITHOUT ROWID;

-- Current device state (setpoints, damper position, leak status...).
CREATE TABLE IF NOT EXISTS device_state (
    device     TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (device, key)
);

CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY,
    ts       TEXT NOT NULL,
    kind     TEXT NOT NULL,        -- alarm | alarm_cleared | state_change | note
    code     TEXT NOT NULL,        -- leak_detected, temp_high, ...
    device   TEXT,
    severity TEXT NOT NULL,        -- info | warning | critical
    message  TEXT NOT NULL,
    source   TEXT NOT NULL DEFAULT 'simulator'
);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);

-- Faults active in the simulation: from the scenario or injected live.
-- Kept so a run can be replayed deterministically from the seed.
CREATE TABLE IF NOT EXISTS sim_faults (
    id     INTEGER PRIMARY KEY,
    spec   TEXT NOT NULL,          -- JSON, see bops.sim.scenarios.Fault
    origin TEXT NOT NULL           -- scenario | injected
);
"""


class Store:
    """Thread-safe access to the SQLite file: one connection per thread."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.init()

    # -- connections -------------------------------------------------------

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """A short write transaction."""
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    def init(self) -> None:
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    # -- helpers -----------------------------------------------------------

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.query_one("SELECT value FROM meta WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_meta(self, **values: Any) -> None:
        with self.tx() as conn:
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(k, v if isinstance(v, str) else json.dumps(v)) for k, v in values.items()],
            )

    def reset(self) -> None:
        """Drop all simulation and run data (keeps the schema)."""
        with self.tx() as conn:
            for table in ("meta", "devices", "sensor_readings", "device_state",
                          "events", "sim_faults"):
                conn.execute(f"DELETE FROM {table}")
