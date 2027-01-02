"""Durable SQLite intake job queue for the single-process background worker."""

from __future__ import annotations

import ipaddress
import json
import sqlite3
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from mediagent.core import db
from mediagent.core.intake_policy import classify_failure
from mediagent.core.redaction import is_sensitive_key, redact_secrets, redact_text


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
    """Screen durable inputs without DNS. Fetchers still validate resolved addresses."""

    if "\\" in value or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.port == 0 or parsed.scheme not in {"http", "https"}:
            return False
    except ValueError:
        return False
    if not host or "%" in host or host == "localhost" or host.endswith(".localhost"):
        return False
    if parsed.username is not None or parsed.password is not None or parsed.fragment:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not address.is_global or address.is_multicast:
            return False
    for key, _ in parse_qsl(parsed.query, keep_blank_values=True):
        name = key.lower().replace("-", "_")
        if is_sensitive_key(name) or name in {"sig", "signature", "auth", "apikey", "code"}:
            return False
        if name.endswith(("_signature", "_key", "_auth", "_session")):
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
    return enqueue_jobs(
        db_path, [input_url], max_attempts=max_attempts, require_http_url=require_http_url, now=now
    )[0]


def enqueue_jobs(
    db_path: Path,
    urls: Iterable[str],
    *,
    max_attempts: int = 3,
    require_http_url: bool = False,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Insert the entire batch or none of it, preserving input order."""

    stamp = (now or datetime.now(UTC)).isoformat()
    jobs = []
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        for value in urls:
            cleaned = value.strip()
            if not cleaned:
                raise IntakeJobError("empty_input", "URL or media input must not be empty.")
            if require_http_url and not is_safe_http_url(cleaned):
                raise IntakeJobError("invalid_url", "Provide a public HTTP(S) URL without credentials or a fragment.")
            job_id = str(uuid.uuid4())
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
            jobs.append(_read_job(connection, job_id))
    return jobs


def _read_job(connection: sqlite3.Connection, job_id: str) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM intake_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise IntakeJobError("job_not_found", f"Intake job not found: {job_id!r}.", details={"job_id": job_id})
    return _row_to_job(row)


def get_job(db_path: Path, job_id: str) -> dict[str, Any]:
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        return _read_job(connection, job_id)


def list_jobs(
    db_path: Path,
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where = "WHERE status = ?" if status else ""
    params = (status.strip().lower(),) if status else ()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        rows = connection.execute(
            f"SELECT * FROM intake_jobs {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
            (*params, max(1, int(limit)), max(0, int(offset))),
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
    """Recover interrupted jobs without bypassing their retry budget."""

    stamp = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        exhausted = connection.execute(
            """
            UPDATE intake_jobs
            SET status = 'failed', next_attempt_at = NULL, retryable = 0,
                error_code = 'worker_interrupted', error_message = 'Worker stopped on the final attempt.',
                ended_at = ?, updated_at = ?
            WHERE status IN ('running', 'pending') AND attempts >= max_attempts
            """,
            (stamp, stamp),
        )
        requeued = connection.execute(
            """
            UPDATE intake_jobs
            SET status = 'pending', started_at = NULL, next_attempt_at = ?, updated_at = ?
            WHERE status = 'running'
            """,
            (stamp, stamp),
        )
        return exhausted.rowcount + requeued.rowcount


def claim_next_due_job(db_path: Path, *, now: datetime | None = None) -> dict[str, Any] | None:
    cutoff = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        # Idle polling must not compete for SQLite's single writer. A positive
        # hint is never a lease: recheck eligibility under the transaction.
        due = """status = 'pending' AND attempts < max_attempts
                 AND (next_attempt_at IS NULL OR next_attempt_at <= ?)"""
        if connection.execute(f"SELECT 1 FROM intake_jobs WHERE {due} LIMIT 1", (cutoff,)).fetchone() is None:
            return None
        # Serialize selection and transition. The monotonic attempt number
        # fences late results after cancellation, recovery or manual retry.
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            f"""
            SELECT id FROM intake_jobs WHERE {due}
            ORDER BY COALESCE(next_attempt_at, created_at), rowid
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
            SET status = 'running', attempts = attempts + 1, started_at = ?, updated_at = ?,
                error_code = NULL, error_message = NULL, failure_kind = NULL,
                retryable = 0, next_attempt_at = NULL, ended_at = NULL
            WHERE id = ?
            """,
            (cutoff, cutoff, job_id),
        )
        return _read_job(connection, job_id)


def complete_job(
    db_path: Path,
    job_id: str,
    *,
    attempt: int,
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
            WHERE id = ? AND status = 'running' AND attempts = ?
            """,
            (
                json.dumps(redact_secrets(db._sanitize_link_resolution_for_storage(result)), sort_keys=True),
                json.dumps(list(asset_ids or [])),
                stamp,
                stamp,
                job_id,
                attempt,
            ),
        )
        return _read_job(connection, job_id)


def fail_job(
    db_path: Path,
    job_id: str,
    *,
    attempt: int,
    error_code: str,
    error_message: str,
    category: str | None = None,
    details: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    classification = classify_failure(error_code, category=category, details=details)
    current_dt = now or datetime.now(UTC)
    stamp = current_dt.isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute("BEGIN IMMEDIATE")
        existing = _read_job(connection, job_id)
        if existing["status"] != "running" or existing["attempts"] != attempt:
            return existing
        can_retry = classification.retryable and attempt < existing["max_attempts"]
        backoff_seconds = min(300, 15 * (2 ** min(5, attempt - 1)))
        next_attempt = (current_dt + timedelta(seconds=backoff_seconds)).isoformat() if can_retry else None
        connection.execute(
            """
            UPDATE intake_jobs
            SET status = ?, error_code = ?, error_message = ?, failure_kind = ?,
                retryable = ?, next_attempt_at = ?, ended_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                "pending" if can_retry else "failed",
                error_code,
                redact_text(error_message),
                classification.kind.value,
                int(can_retry),
                next_attempt,
                None if can_retry else stamp,
                stamp,
                job_id,
            ),
        )
        return _read_job(connection, job_id)


def retry_job(db_path: Path, job_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    stamp = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute(
            """
            UPDATE intake_jobs
            SET status = 'pending', max_attempts = max(max_attempts, attempts + 1),
                error_code = NULL, error_message = NULL, failure_kind = NULL, retryable = 0,
                result_json = '{}', asset_ids_json = '[]', started_at = NULL,
                next_attempt_at = ?, ended_at = NULL, updated_at = ?
            WHERE id = ? AND status != 'running'
            """,
            (stamp, stamp, job_id),
        )
        job = _read_job(connection, job_id)
        if job["status"] == "running":
            raise IntakeJobError("job_running", "Cannot retry a job that is currently running.")
        return job


def cancel_job(db_path: Path, job_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    stamp = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute(
            """
            UPDATE intake_jobs
            SET status = 'cancelled', retryable = 0, next_attempt_at = NULL,
                ended_at = ?, updated_at = ?
            WHERE id = ? AND status IN ('pending', 'running')
            """,
            (stamp, stamp, job_id),
        )
        return _read_job(connection, job_id)
