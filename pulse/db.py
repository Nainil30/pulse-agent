"""The runtime's own database: threads, runs, events, schedules, audit trail.

LangGraph keeps the *agent's* state (checkpoints) and memory (store) in their own
SQLite files. This file holds everything the *runtime* needs to be always-on:

- threads    : long-lived conversations (one per user, per channel, per topic...)
- runs       : one unit of work on a thread (interactive, background, scheduled)
- events     : every streamed event, persisted -> clients can disconnect & rejoin
- schedules  : cron-like + one-shot timers (created by humans OR by the agent)
- audit      : every model call / tool call / policy decision (observability)
- outbox     : messages the agent actually sent (after human approval)
- goal_metrics : the measurable goal, tracked over time
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY,
    title TEXT,
    user_id TEXT,
    channel TEXT DEFAULT 'web',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    thread_id TEXT,
    kind TEXT,               -- interactive | background | scheduled | webhook | resume
    priority INTEGER,        -- lower number = runs first
    status TEXT,             -- queued | running | awaiting_approval | done | error | cancelled
    input TEXT,              -- json
    user_id TEXT,
    attempts INTEGER DEFAULT 0,
    error TEXT,
    created_at TEXT,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS runs_status ON runs(status, priority, created_at);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT,
    run_id TEXT,
    type TEXT,
    data TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS events_thread ON events(thread_id, id);
CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    name TEXT,
    spec TEXT,               -- every:30m | daily:08:00 | at:<iso-utc>
    prompt TEXT,
    thread_id TEXT,          -- continue this thread (NULL = new thread each time)
    job TEXT DEFAULT 'agent',-- agent | dream
    created_by TEXT,         -- system | user | agent
    user_id TEXT,
    active INTEGER DEFAULT 1,
    next_run_at TEXT,
    last_run_at TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    thread_id TEXT,
    kind TEXT,               -- model_call | tool_call | policy | approval | system
    name TEXT,
    detail TEXT,             -- json
    latency_ms INTEGER,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS audit_run ON audit(run_id, id);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT,
    to_supplier TEXT,
    subject TEXT,
    body TEXT,
    expedite_fee_usd REAL,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS goal_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sim_day INTEGER,
    at_risk_parts INTEGER,
    line_down_parts INTEGER,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class AppDB:
    """Tiny thread-safe SQLite wrapper (one connection, one lock, WAL mode)."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.RLock()
        self._conn.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def q(self, sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | dict = ()) -> dict[str, Any] | None:
        rows = self.q(sql, params)
        return rows[0] if rows else None

    def x(self, sql: str, params: tuple | dict = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            return cur.lastrowid or cur.rowcount

    # ---- helpers used across the runtime ----------------------------------
    def add_event(self, thread_id: str, run_id: str | None, type_: str, data: Any) -> int:
        return self.x(
            "INSERT INTO events(thread_id, run_id, type, data, created_at) VALUES (?,?,?,?,?)",
            (thread_id, run_id, type_, json.dumps(data, default=str), now_iso()),
        )

    def audit(self, run_id: str | None, thread_id: str | None, kind: str, name: str,
              detail: Any = None, latency_ms: int | None = None) -> None:
        self.x(
            "INSERT INTO audit(run_id, thread_id, kind, name, detail, latency_ms, created_at) VALUES (?,?,?,?,?,?,?)",
            (run_id, thread_id, kind, name, json.dumps(detail, default=str), latency_ms, now_iso()),
        )

    def get_kv(self, key: str, default: str | None = None) -> str | None:
        row = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return row["value"] if row else default

    def set_kv(self, key: str, value: str) -> None:
        self.x("INSERT INTO kv(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def model_calls_last_hour(self) -> int:
        cutoff = datetime.fromtimestamp(time.time() - 3600, timezone.utc).isoformat(timespec="seconds")
        row = self.one("SELECT COUNT(*) AS n FROM audit WHERE kind='model_call' AND created_at >= ?", (cutoff,))
        return row["n"] if row else 0
