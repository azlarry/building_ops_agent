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
    kind     TEXT NOT NULL,        -- alarm | alarm_cleared | state_change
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
-- Setpoint commands, written by an approved set_setpoint call. The live
-- simulator stamps `effective_at` when it starts obeying one; a replay applies
-- each from that time, so runs stay deterministic from the seed.
CREATE TABLE IF NOT EXISTS sim_controls (
    id           INTEGER PRIMARY KEY,
    device       TEXT NOT NULL,
    key          TEXT NOT NULL,    -- setpoint
    value        REAL NOT NULL,
    requested_at TEXT NOT NULL,    -- simulated time of the command
    effective_at TEXT              -- simulated time the simulator applied it
);

-- Maintenance notes written by people (scenario script). Untrusted text:
-- tools that return it are marked, and the injection guard scans it.
CREATE TABLE IF NOT EXISTS notes (
    id     INTEGER PRIMARY KEY,
    ts     TEXT NOT NULL,
    device TEXT,
    author TEXT NOT NULL,
    text   TEXT NOT NULL
);

-- Approval queue (DESIGN_SPEC section 8): every write proposed by an agent.
CREATE TABLE IF NOT EXISTS approvals (
    id              INTEGER PRIMARY KEY,
    run_id          TEXT NOT NULL,
    created_at      TEXT NOT NULL,     -- wall clock, ISO
    sim_time        TEXT NOT NULL,
    tool            TEXT NOT NULL,
    args            TEXT NOT NULL,     -- JSON, already validated
    reason          TEXT NOT NULL,
    evidence        TEXT NOT NULL,     -- JSON: tool calls the run made before
    flags           TEXT NOT NULL,     -- JSON list, e.g. after_untrusted_input
    status          TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|rejected
    decided_at      TEXT,
    decided_by      TEXT,
    note            TEXT,
    result          TEXT,              -- JSON outcome of running it, once approved
    reported_run_id TEXT,              -- the run that was told the decision
    preview         TEXT               -- JSON: what it would change (e.g. memory replaced)
);
CREATE INDEX IF NOT EXISTS approvals_status ON approvals (status);

-- What write tools produce.
CREATE TABLE IF NOT EXISTS tickets (
    id          INTEGER PRIMARY KEY,
    sim_time    TEXT NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    priority    TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',
    run_id      TEXT,
    approval_id INTEGER
);

CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY,
    sim_time    TEXT NOT NULL,
    message     TEXT NOT NULL,
    urgency     TEXT NOT NULL,
    run_id      TEXT,
    approval_id INTEGER,
    rule        TEXT               -- policy rule that allowed it without approval
);

-- Memory (DESIGN_SPEC section 6). kind: fact | preference | episode.
-- Facts and preferences are confirmed: the operator added them, or approved
-- the agent's save_memory proposal. Episodes are the harness's notes of runs
-- that proposed or took actions; they are unconfirmed and expire `expires_at`
-- (simulated time) unless a run uses them. `entities` is a JSON list of
-- canonical names (zone_2B, leak_3, server_closet...).
CREATE TABLE IF NOT EXISTS memories (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL,
    text          TEXT NOT NULL,
    entities      TEXT NOT NULL DEFAULT '[]',
    source        TEXT NOT NULL,         -- operator | agent | scheduled
    confirmed     INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'active',  -- active | superseded | expired
    run_id        TEXT,                  -- the run (trace) that produced it
    approval_id   INTEGER,               -- the approval that confirmed it
    supersedes    INTEGER,
    superseded_by INTEGER,
    created_at    TEXT NOT NULL,         -- wall clock, ISO
    sim_time      TEXT NOT NULL,         -- simulated time it was written
    last_used_at  TEXT,                  -- simulated time a run last used it
    use_count     INTEGER NOT NULL DEFAULT 0,
    expires_at    TEXT,                  -- simulated time; unconfirmed only
    embedding     BLOB,                  -- float32 vector
    embed_model   TEXT
);
CREATE INDEX IF NOT EXISTS memories_status ON memories (status, kind);

-- Keyword index over memory text, kept in step by triggers. (Entities are
-- matched exactly by the entity signal, not here: their parts, like "zone",
-- would match every memory about any zone.)
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    text, content='memories', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts (rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts (memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF text ON memories BEGIN
    INSERT INTO memories_fts (memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO memories_fts (rowid, text) VALUES (new.id, new.text);
END;

-- Entity links extracted from memories: server_closet -- zone_2B. Undirected;
-- one row per pair, owned by the memory that stated it.
CREATE TABLE IF NOT EXISTS memory_links (
    id        INTEGER PRIMARY KEY,
    src       TEXT NOT NULL,
    dst       TEXT NOT NULL,
    rel       TEXT NOT NULL DEFAULT 'related',
    memory_id INTEGER NOT NULL REFERENCES memories (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS memory_links_src ON memory_links (src);
CREATE INDEX IF NOT EXISTS memory_links_dst ON memory_links (dst);

-- Scheduled jobs (DESIGN_SPEC section 9): a cron-like schedule and a prompt.
-- Times are simulated time, so an eval can run a simulated night in minutes.
CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    schedule    TEXT NOT NULL,     -- "every 15m", "every 1h" or 5-field cron
    prompt      TEXT NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,     -- wall clock, ISO
    last_run_at TEXT,              -- simulated time of the last slot run
    next_run_at TEXT               -- simulated time of the next slot
);

CREATE TABLE IF NOT EXISTS job_runs (
    id            INTEGER PRIMARY KEY,
    job_id        INTEGER NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    scheduled_for TEXT NOT NULL,   -- the slot, simulated time
    started_at    TEXT NOT NULL,   -- wall clock, ISO
    run_id        TEXT,
    status        TEXT NOT NULL,   -- running | answered | ... | error | skipped
    alerts        INTEGER NOT NULL DEFAULT 0,  -- notifications this run sent
    error         TEXT
);
CREATE INDEX IF NOT EXISTS job_runs_job ON job_runs (job_id, scheduled_for);

-- Agent runs and their trace spans.
CREATE TABLE IF NOT EXISTS runs (
    id          TEXT PRIMARY KEY,
    parent_id   TEXT,              -- set for sub-agent runs
    started_at  TEXT NOT NULL,     -- wall clock, ISO
    sim_time    TEXT,              -- simulated 'now' when the run started
    kind        TEXT NOT NULL,     -- interactive | scheduled | subagent
    question    TEXT NOT NULL,
    model       TEXT NOT NULL,
    status      TEXT,
    stop_reason TEXT,
    answer      TEXT,
    result      TEXT               -- JSON RunResult
);

CREATE TABLE IF NOT EXISTS traces (
    span_id    TEXT PRIMARY KEY,
    run_id     TEXT NOT NULL,
    parent_id  TEXT,
    kind       TEXT NOT NULL,      -- run | model_call | tool_call | ...
    name       TEXT NOT NULL,
    started_at REAL NOT NULL,      -- wall clock, epoch seconds
    ended_at   REAL,
    attrs      TEXT NOT NULL       -- JSON
);
CREATE INDEX IF NOT EXISTS traces_run ON traces (run_id);

-- Full tool results. The observation shown to the model is truncated and
-- carries this row's id.
CREATE TABLE IF NOT EXISTS tool_results (
    id      INTEGER PRIMARY KEY,
    run_id  TEXT NOT NULL,
    tool    TEXT NOT NULL,
    args    TEXT NOT NULL,
    result  TEXT NOT NULL
);
"""

# Columns added after a table first shipped: init() adds them to older files.
ADDED_COLUMNS: dict[str, dict[str, str]] = {"approvals": {"preview": "TEXT"}}


class Store:
    """Thread-safe access to the SQLite file: one connection per thread."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._uri = False
        self._keeper: sqlite3.Connection | None = None
        if self.path == ":memory:":
            # One shared in-memory database for all threads (tools run in a
            # worker thread). It lives as long as the keeper connection.
            self.path = f"file:bops-mem-{id(self)}?mode=memory&cache=shared"
            self._uri = True
            self._keeper = sqlite3.connect(self.path, uri=True, check_same_thread=False)
        else:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.init()

    # -- connections -------------------------------------------------------

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, uri=self._uri)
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
        for table, columns in ADDED_COLUMNS.items():  # databases from earlier versions
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, decl in columns.items():
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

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
                          "events", "sim_faults", "sim_controls", "notes", "runs",
                          "traces", "tool_results", "approvals", "tickets",
                          "notifications", "memory_links", "memories", "job_runs"):
                conn.execute(f"DELETE FROM {table}")
            # Jobs are configuration and survive; their slots restart from the new 'now'.
            conn.execute("UPDATE jobs SET last_run_at = NULL, next_run_at = NULL")
