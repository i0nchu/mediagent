"""Durable SQLite intake job queue for the single-process background worker."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mediagent.core import db
from mediagent.core.intake_policy import classify_failure


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS intake_jobs (
    id TEXT PRIMARY KEY,
    input_url TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    error_code TEXT,
    error_message TEXT,
    failure_kind TEXT,
    retryable INTEGER NOT NULL DEFAULT 0,
    result_json TEXT NOT NULL DEFAULT '{}',
    asset_ids_json TEXT NOT NULL DEFAULT '[]',
    next_attempt_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_intake_jobs_status_next
    ON intake_jobs(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_intake_jobs_created
    ON intake_jobs(created_at DESC);
"""

TERMINAL_JOB_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


class IntakeJobError(ValueError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


def ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA_SQL)


def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "input_url": str(row["input_url"]),
        "status": str(row["status"]),
        "attempts": int(row["attempts"]),
        "max_attempts": int(row["max_attempts"]),
        "error_code": row["error_code"],
        "error_message": row["error_message"],
        "failure_kind": row["failure_kind"],
        "retryable": bool(row["retryable"]),
        "result": json.loads(row["result_json"] or "{}"),
        "asset_ids": json.loads(row["asset_ids_json"] or "[]"),
        "next_attempt_at": row["next_attempt_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
    }


def is_safe_http_url(value: str) -> bool:
    """Return True if *value* is a plain http(s) URL without userinfo or control chars."""

    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    parsed = urlparse(value)
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    if not parsed.netloc or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    return True


def enqueue_job(
    db_path: Path,
    input_url: str,
    *,
    max_attempts: int = 3,
    require_http_url: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    cleaned = input_url.strip()
    if not cleaned:
        raise IntakeJobError("empty_input", "URL or media input must not be empty.")
    if require_http_url and not is_safe_http_url(cleaned):
        raise IntakeJobError(
            "invalid_url",
            "Only http:// or https:// URLs without embedded credentials are accepted.",
        )
    stamp = (now or datetime.now(UTC)).isoformat()
    job_id = str(uuid.uuid4())
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute(
            """
            INSERT INTO intake_jobs (
                id, input_url, status, attempts, max_attempts,
                next_attempt_at, created_at, updated_at
            )
            VALUES (?, ?, 'pending', 0, ?, ?, ?, ?)
            """,
            (job_id, cleaned, max(1, int(max_attempts)), stamp, stamp, stamp),
        )
        row = connection.execute("SELECT * FROM intake_jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(row)


def get_job(db_path: Path, job_id: str) -> dict[str, Any]:
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        row = connection.execute("SELECT * FROM intake_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise IntakeJobError("job_not_found", f"Intake job not found: {job_id!r}.", details={"job_id": job_id})
    return _row_to_job(row)


def list_jobs(
    db_path: Path,
    *,
    status: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        if status:
            rows = connection.execute(
                "SELECT * FROM intake_jobs WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status.strip().lower(), max(1, int(limit))),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM intake_jobs ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
    return [_row_to_job(row) for row in rows]


def summary(db_path: Path) -> dict[str, int]:
    counts = {"pending": 0, "running": 0, "succeeded": 0, "failed": 0, "cancelled": 0}
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        rows = connection.execute(
            "SELECT status, COUNT(*) AS total FROM intake_jobs GROUP BY status"
        ).fetchall()
    for row in rows:
        key = str(row["status"])
        if key in counts:
            counts[key] = int(row["total"])
    return counts


def reclaim_stale_running_jobs(db_path: Path, *, now: datetime | None = None) -> int:
    """Re-queue jobs left in `running` state after an unclean worker restart."""

    stamp = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        cursor = connection.execute(
            """
            UPDATE intake_jobs
            SET status = 'pending', next_attempt_at = ?, updated_at = ?
            WHERE status = 'running'
            """,
            (stamp, stamp),
        )
        return int(cursor.rowcount)


def claim_next_due_job(db_path: Path, *, now: datetime | None = None) -> dict[str, Any] | None:
    cutoff = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        row = connection.execute(
            """
            SELECT * FROM intake_jobs
            WHERE status = 'pending' AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
            ORDER BY COALESCE(next_attempt_at, created_at) ASC
            LIMIT 1
            """,
            (cutoff,),
        ).fetchone()
        if row is None:
            return None
        job_id = str(row["id"])
        connection.execute(
            """
            UPDATE intake_jobs
            SET status = 'running', attempts = attempts + 1, started_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (cutoff, cutoff, job_id),
        )
        claimed = connection.execute("SELECT * FROM intake_jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(claimed)


def complete_job(
    db_path: Path,
    job_id: str,
    *,
    result: dict[str, Any],
    asset_ids: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    stamp = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute(
            """
            UPDATE intake_jobs
            SET status = 'succeeded', error_code = NULL, error_message = NULL,
                failure_kind = NULL, retryable = 0, result_json = ?,
                asset_ids_json = ?, ended_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(result, sort_keys=True),
                json.dumps(list(asset_ids or [])),
                stamp,
                stamp,
                job_id,
            ),
        )
        row = connection.execute("SELECT * FROM intake_jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(row)


def fail_job(
    db_path: Path,
    job_id: str,
    *,
    error_code: str,
    error_message: str,
    category: str | None = None,
    details: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    existing = get_job(db_path, job_id)
    classification = classify_failure(error_code, category=category, details=details)
    current_dt = now or datetime.now(UTC)
    stamp = current_dt.isoformat()
    can_retry = classification.retryable and existing["attempts"] < existing["max_attempts"]
    next_status = "pending" if can_retry else "failed"
    backoff_seconds = min(300, 15 * (2 ** max(0, existing["attempts"] - 1)))
    next_attempt = (current_dt + timedelta(seconds=backoff_seconds)).isoformat() if can_retry else None
    ended = None if can_retry else stamp
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute(
            """
            UPDATE intake_jobs
            SET status = ?, error_code = ?, error_message = ?, failure_kind = ?,
                retryable = ?, next_attempt_at = ?, ended_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                next_status,
                error_code,
                error_message,
                classification.kind.value,
                1 if classification.retryable else 0,
                next_attempt,
                ended,
                stamp,
                job_id,
            ),
        )
        row = connection.execute("SELECT * FROM intake_jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(row)


def retry_job(db_path: Path, job_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    existing = get_job(db_path, job_id)
    if existing["status"] == "running":
        raise IntakeJobError("job_running", "Cannot retry a job that is currently running.")
    stamp = (now or datetime.now(UTC)).isoformat()
    new_max = max(int(existing["max_attempts"]), int(existing["attempts"]) + 1)
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute(
            """
            UPDATE intake_jobs
            SET status = 'pending', max_attempts = ?, error_code = NULL,
                error_message = NULL, next_attempt_at = ?, ended_at = NULL, updated_at = ?
            WHERE id = ?
            """,
            (new_max, stamp, stamp, job_id),
        )
        row = connection.execute("SELECT * FROM intake_jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(row)


def cancel_job(db_path: Path, job_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    existing = get_job(db_path, job_id)
    if existing["status"] in TERMINAL_JOB_STATUSES:
        return existing
    stamp = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute(
            """
            UPDATE intake_jobs
            SET status = 'cancelled', ended_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (stamp, stamp, job_id),
        )
        row = connection.execute("SELECT * FROM intake_jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(row)
