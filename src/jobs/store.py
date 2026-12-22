"""SQLite-backed store for background jobs, thread leases, and scheduled routines."""

import json
import os
import sqlite3
import time
from pathlib import Path

DB_PATH = Path(os.environ.get("LUMORA_JOBS_DB", "checkpoints/jobs.db"))

LEASE_TTL_SECONDS = 2 * 60 * 60  # a lease older than this is considered abandoned

_initialized = False


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db() -> None:
    global _initialized
    if _initialized:
        return
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                payload TEXT NOT NULL DEFAULT '{}',
                result TEXT,
                error TEXT,
                callback_thread TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                delivered INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT
            );
            -- One holder per agent thread at a time, so the API's turns and the
            -- worker's deliveries never invoke the same checkpointed thread concurrently.
            CREATE TABLE IF NOT EXISTS leases (
                thread_id TEXT PRIMARY KEY,
                holder TEXT NOT NULL,
                acquired_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS routines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                thread_id TEXT NOT NULL,
                instruction TEXT NOT NULL,
                interval_minutes INTEGER NOT NULL,
                next_run_at TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            """
        )
    _initialized = True


def _ensure_init() -> None:
    if not _initialized:
        init_db()


# ---------- jobs ----------

def create_job(kind: str, payload: dict, callback_thread: str) -> int:
    _ensure_init()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO jobs (kind, payload, callback_thread, created_at) VALUES (?, ?, ?, ?)",
            (kind, json.dumps(payload), callback_thread, _now()),
        )
        return cur.lastrowid


def _job_dict(row: sqlite3.Row) -> dict:
    job = dict(row)
    job["payload"] = json.loads(job["payload"] or "{}")
    return job


def get_job(job_id: int) -> dict | None:
    _ensure_init()
    with connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _job_dict(row) if row else None


def list_jobs(limit: int = 50, status: str | None = None) -> list[dict]:
    _ensure_init()
    with connect() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status = ? ORDER BY id DESC LIMIT ?", (status, limit)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [_job_dict(row) for row in rows]


def set_job_running(job_id: int) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET status = 'running', started_at = ? WHERE id = ? AND status = 'queued'",
            (_now(), job_id),
        )


def finish_job(job_id: int, status: str, result: str | None = None, error: str | None = None) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET status = ?, result = ?, error = ?, finished_at = ? WHERE id = ?",
            (status, result, error, _now(), job_id),
        )


def set_job_attempts(job_id: int, attempts: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE jobs SET attempts = ? WHERE id = ?", (attempts, job_id))


def mark_delivered(job_id: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE jobs SET delivered = 1 WHERE id = ?", (job_id,))


def fail_running_jobs(error: str) -> list[int]:
    """Mark jobs a previous consumer left 'running' as failed; returns their ids."""
    _ensure_init()
    with connect() as conn:
        rows = conn.execute("SELECT id FROM jobs WHERE status = 'running'").fetchall()
        conn.execute(
            "UPDATE jobs SET status = 'failed', error = ?, finished_at = ? WHERE status = 'running'",
            (error, _now()),
        )
        return [row["id"] for row in rows]


def undelivered_jobs(interrupted_error: str, max_attempts: int) -> list[int]:
    """Finished jobs the chat still hasn't heard about: video jobs, and any job
    a worker restart cut off. Those already given up on are left alone."""
    _ensure_init()
    with connect() as conn:
        rows = conn.execute(
            "SELECT id FROM jobs WHERE delivered = 0 AND attempts < ? AND status IN ('done', 'failed')"
            " AND (kind = 'video_creator' OR error = ?) ORDER BY id",
            (max_attempts, interrupted_error),
        ).fetchall()
        return [row["id"] for row in rows]


# ---------- the worker ----------

def acquire_worker_lock() -> sqlite3.Connection | None:
    """A lock only one worker can hold, or None if another one has it. Keep the
    returned connection open; the lock goes with it, or with the process."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH.with_name("worker.lock"), timeout=0, isolation_level=None)
    try:
        conn.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError:
        conn.close()
        return None
    return conn


# ---------- leases ----------

def try_acquire_lease(thread_id: str, holder: str) -> bool:
    """Take the thread's lease, unless a live holder has it. Returns True on success.

    One statement, so the API and the worker can't both find the lease free and
    then both try to take it.
    """
    _ensure_init()
    now = time.time()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO leases (thread_id, holder, acquired_at) VALUES (?, ?, ?)"
            " ON CONFLICT(thread_id) DO UPDATE SET holder = excluded.holder, acquired_at = excluded.acquired_at"
            # already ours, or abandoned by a holder that died without releasing it
            " WHERE leases.holder = excluded.holder OR leases.acquired_at <= ?",
            (thread_id, holder, now, now - LEASE_TTL_SECONDS),
        )
        return cur.rowcount == 1


def release_lease(thread_id: str, holder: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM leases WHERE thread_id = ? AND holder = ?", (thread_id, holder))


def release_leases(holder_prefix: str) -> None:
    """Free every lease of one side, at its startup: whoever held them is gone."""
    _ensure_init()
    with connect() as conn:
        conn.execute("DELETE FROM leases WHERE holder LIKE ? || '%'", (holder_prefix,))


def lease_holder(thread_id: str) -> str | None:
    _ensure_init()
    with connect() as conn:
        row = conn.execute("SELECT holder FROM leases WHERE thread_id = ?", (thread_id,)).fetchone()
        return row["holder"] if row else None


# ---------- routines ----------

def create_routine(chat_id: int, thread_id: str, instruction: str, interval_minutes: int, next_run_at: str) -> int:
    _ensure_init()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO routines (chat_id, thread_id, instruction, interval_minutes, next_run_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, thread_id, instruction, interval_minutes, next_run_at, _now()),
        )
        return cur.lastrowid


def _routine_dict(row: sqlite3.Row) -> dict:
    return dict(row)


def get_routine(routine_id: int) -> dict | None:
    _ensure_init()
    with connect() as conn:
        row = conn.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
        return _routine_dict(row) if row else None


def list_routines(chat_id: int) -> list[dict]:
    _ensure_init()
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM routines WHERE chat_id = ? ORDER BY id", (chat_id,)
        ).fetchall()
        return [_routine_dict(row) for row in rows]


def delete_routine(routine_id: int) -> bool:
    _ensure_init()
    with connect() as conn:
        cur = conn.execute("DELETE FROM routines WHERE id = ?", (routine_id,))
        return cur.rowcount > 0


def delete_chat_routines(chat_id: int) -> None:
    _ensure_init()
    with connect() as conn:
        conn.execute("DELETE FROM routines WHERE chat_id = ?", (chat_id,))


def due_routines(now: str) -> list[dict]:
    """Active routines whose next_run_at has passed."""
    _ensure_init()
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM routines WHERE active = 1 AND next_run_at <= ? ORDER BY id", (now,)
        ).fetchall()
        return [_routine_dict(row) for row in rows]


def advance_routine(routine_id: int, next_run_at: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE routines SET next_run_at = ? WHERE id = ?", (next_run_at, routine_id))
