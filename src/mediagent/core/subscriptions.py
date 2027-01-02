"""Unified target subscription storage, normalization, and execution engine."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

from mediagent.core import db
from mediagent.core.providers import default_provider_registry
from mediagent.core.redaction import is_sensitive_key, redact_secrets, redact_text
from mediagent.platforms.instagram.links import INSTAGRAM_HOSTS, SUPPORTED_POST_KINDS
from mediagent.platforms.jmcomic.links import parse_jmcomic_link


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS subscriptions (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    display_name TEXT,
    source_url TEXT,
    interval_seconds INTEGER NOT NULL DEFAULT 3600,
    enabled INTEGER NOT NULL DEFAULT 1,
    cursor_value TEXT,
    cursor_meta_json TEXT NOT NULL DEFAULT '{}',
    options_json TEXT NOT NULL DEFAULT '{}',
    last_status TEXT NOT NULL DEFAULT 'never',
    last_error_code TEXT,
    last_error_message TEXT,
    last_run_at TEXT,
    next_run_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(provider, target_kind, target_id)
);

CREATE TABLE IF NOT EXISTS subscription_runs (
    id TEXT PRIMARY KEY,
    subscription_id TEXT NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    items_discovered INTEGER NOT NULL DEFAULT 0,
    items_downloaded INTEGER NOT NULL DEFAULT 0,
    items_skipped INTEGER NOT NULL DEFAULT 0,
    items_suppressed INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    error_message TEXT,
    summary_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_subscriptions_due
    ON subscriptions(enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_subscription_runs_sub_started
    ON subscription_runs(subscription_id, started_at DESC);
"""

MIN_INTERVAL_SECONDS = 60
DEFAULT_INTERVAL_SECONDS = 3600
MAX_INTERVAL_SECONDS = 2_147_483_647
TARGET_KINDS = {"instagram": {"account", "favorites"}, "jmcomic": {"work"}}
ALLOWED_TARGET_KINDS = frozenset().union(*TARGET_KINDS.values())
_IG_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")


class SubscriptionError(ValueError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


@dataclass(frozen=True)
class NormalizedTarget:
    provider: str
    target_kind: str
    target_id: str
    display_name: str
    source_url: str | None


@dataclass(frozen=True)
class SubscriptionExecutionResult:
    succeeded: bool
    items_discovered: int = 0
    items_downloaded: int = 0
    items_skipped: int = 0
    items_suppressed: int = 0
    next_cursor: str | None = None
    cursor_meta: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)


def ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA_SQL)


def _check_options(value: Any) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if is_sensitive_key(key) or key.lower() in {
                "download_context", "runtime_headers", "api_hash", "session_key", "sessionid", "apikey",
            }:
                raise SubscriptionError("invalid_options", "Configure credentials outside subscription options.")
            _check_options(item)
    elif isinstance(value, list):
        for item in value:
            _check_options(item)


def _check_interval(seconds: int) -> None:
    if not MIN_INTERVAL_SECONDS <= int(seconds) <= MAX_INTERVAL_SECONDS:
        raise SubscriptionError(
            "invalid_interval",
            f"interval_seconds must be between {MIN_INTERVAL_SECONDS} and {MAX_INTERVAL_SECONDS}.",
            details={"interval_seconds": seconds},
        )


def normalize_target(
    provider: str,
    target_kind: str,
    target: str,
    *,
    display_name: str | None = None,
) -> NormalizedTarget:
    norm_provider = provider.strip().lower()
    norm_kind = target_kind.strip().lower()
    raw = target.strip()

    if norm_kind not in ALLOWED_TARGET_KINDS:
        raise SubscriptionError(
            "invalid_target_kind",
            f"Unsupported target_kind {target_kind!r}; expected one of {sorted(ALLOWED_TARGET_KINDS)}.",
            details={"target_kind": target_kind},
        )
    if norm_kind not in TARGET_KINDS.get(norm_provider, set()):
        raise SubscriptionError("unsupported_subscription_target", "No subscription executor for that provider and target.")
    if norm_kind == "favorites":
        tid = "favorites"
        label = display_name or f"{norm_provider} favorites"
        return NormalizedTarget(norm_provider, norm_kind, tid, label, None)

    if not raw:
        raise SubscriptionError("invalid_target", "Subscription target must not be empty.")

    parsed = None
    if "://" in raw:
        try:
            parsed = urlparse(raw)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.port not in {None, 80, 443}
                or "\\" in raw
                or any(c.isspace() or ord(c) < 32 for c in raw)
            ):
                raise ValueError
        except ValueError:
            raise SubscriptionError("invalid_target", "Invalid subscription URL.") from None

    if norm_provider == "instagram" and norm_kind == "account":
        username = raw
        if parsed is not None:
            segments = [seg for seg in parsed.path.split("/") if seg]
            if parsed.hostname not in INSTAGRAM_HOSTS or len(segments) != 1:
                raise SubscriptionError("invalid_target", "Enter an Instagram profile URL or username.")
            username = segments[0]
        username = username.removeprefix("@").lower()
        if (
            not _IG_USERNAME_RE.fullmatch(username)
            or username.startswith(".") or username.endswith(".") or ".." in username
            or username in SUPPORTED_POST_KINDS
        ):
            raise SubscriptionError("invalid_target", "Invalid Instagram username.")
        return NormalizedTarget(
            provider=norm_provider,
            target_kind=norm_kind,
            target_id=username,
            display_name=display_name or f"@{username}",
            source_url=f"https://www.instagram.com/{username}/",
        )

    album_id = raw
    if parsed is not None:
        try:
            link = parse_jmcomic_link(raw)
            if link.entity_type != "album":
                raise ValueError
            album_id = link.remote_id
        except ValueError:
            raise SubscriptionError("invalid_target", "Enter a JMComic album URL or ID.") from None
    if not re.fullmatch(r"[0-9]{1,20}", album_id) or int(album_id) <= 0:
        raise SubscriptionError("invalid_target", "Invalid JMComic album ID.")
    album_id = str(int(album_id))
    return NormalizedTarget(
        provider=norm_provider,
        target_kind=norm_kind,
        target_id=album_id,
        display_name=display_name or f"JM#{album_id}",
        source_url=f"https://18comic.vip/album/{album_id}/",
    )


def _row_to_subscription(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "provider": str(row["provider"]),
        "target_kind": str(row["target_kind"]),
        "target_id": str(row["target_id"]),
        "display_name": row["display_name"],
        "source_url": row["source_url"],
        "interval_seconds": int(row["interval_seconds"]),
        "enabled": bool(row["enabled"]),
        "cursor_value": row["cursor_value"],
        "cursor_meta": json.loads(row["cursor_meta_json"] or "{}"),
        "options": redact_secrets(json.loads(row["options_json"] or "{}")),
        "last_status": str(row["last_status"]),
        "last_error_code": row["last_error_code"],
        "last_error_message": row["last_error_message"],
        "last_run_at": row["last_run_at"],
        "next_run_at": row["next_run_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_run(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "subscription_id": str(row["subscription_id"]),
        "status": str(row["status"]),
        "items_discovered": int(row["items_discovered"]),
        "items_downloaded": int(row["items_downloaded"]),
        "items_skipped": int(row["items_skipped"]),
        "items_suppressed": int(row["items_suppressed"]),
        "error_code": row["error_code"],
        "error_message": row["error_message"],
        "summary": json.loads(row["summary_json"] or "{}"),
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
    }


def create_subscription(
    db_path: Path,
    *,
    provider: str,
    target_kind: str,
    target: str,
    display_name: str | None = None,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    enabled: bool = True,
    options: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    registry = default_provider_registry()
    norm_provider = provider.strip().lower()
    if norm_provider not in registry.provider_ids():
        raise SubscriptionError(
            "unknown_provider",
            f"Unknown provider: {provider!r}.",
            details={"provider": provider},
        )
    _check_options(options)
    _check_interval(interval_seconds)
    normalized = normalize_target(norm_provider, target_kind, target, display_name=display_name)
    stamp = (now or datetime.now(UTC)).isoformat()
    sub_id = str(uuid.uuid4())
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        try:
            connection.execute(
                """
                INSERT INTO subscriptions (
                    id, provider, target_kind, target_id, display_name, source_url,
                    interval_seconds, enabled, options_json, last_status, next_run_at,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'never', ?, ?, ?)
                """,
                (
                    sub_id,
                    normalized.provider,
                    normalized.target_kind,
                    normalized.target_id,
                    normalized.display_name,
                    normalized.source_url,
                    int(interval_seconds),
                    1 if enabled else 0,
                    json.dumps(dict(options or {}), sort_keys=True),
                    stamp,
                    stamp,
                    stamp,
                ),
            )
        except sqlite3.IntegrityError:
            raise SubscriptionError(
                "subscription_exists",
                f"Subscription already exists for {normalized.provider}:{normalized.target_kind}:{normalized.target_id}.",
                details={
                    "provider": normalized.provider,
                    "target_kind": normalized.target_kind,
                    "target_id": normalized.target_id,
                },
            ) from None
        row = connection.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
    return _row_to_subscription(row)


def get_subscription(db_path: Path, subscription_id: str) -> dict[str, Any]:
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        return _read_subscription(connection, subscription_id)


def _read_subscription(connection: sqlite3.Connection, subscription_id: str) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
    if row is None:
        raise SubscriptionError(
            "subscription_not_found",
            f"Subscription not found: {subscription_id!r}.",
            details={"subscription_id": subscription_id},
        )
    return _row_to_subscription(row)


def list_subscriptions(
    db_path: Path,
    *,
    provider: str | None = None,
    enabled_only: bool = False,
) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    clauses: list[str] = []
    params: list[Any] = []
    if provider:
        clauses.append("provider = ?")
        params.append(provider.strip().lower())
    if enabled_only:
        clauses.append("enabled = 1")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db.connect(db_path) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='subscriptions'").fetchone():
            return []
        rows = connection.execute(
            f"SELECT * FROM subscriptions {where} ORDER BY created_at ASC",
            tuple(params),
        ).fetchall()
    return [_row_to_subscription(row) for row in rows]


def list_due_subscriptions(
    db_path: Path,
    *,
    provider: str | None = None,
    now: datetime | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    cutoff = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='subscriptions'").fetchone():
            return []
        rows = connection.execute(
            """
            SELECT * FROM subscriptions
            WHERE enabled = 1 AND last_status != 'running' AND (next_run_at IS NULL OR next_run_at <= ?)
              AND (? IS NULL OR provider = ?)
            ORDER BY COALESCE(next_run_at, created_at) ASC
            LIMIT ?
            """,
            (cutoff, provider, provider.strip().lower() if provider else None, max(1, int(limit))),
        ).fetchall()
    return [_row_to_subscription(row) for row in rows]


def update_subscription(
    db_path: Path,
    subscription_id: str,
    *,
    display_name: str | None = None,
    interval_seconds: int | None = None,
    enabled: bool | None = None,
    options: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    _check_options(options)
    if interval_seconds is not None:
        _check_interval(interval_seconds)
    stamp = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute("BEGIN IMMEDIATE")
        existing = _read_subscription(connection, subscription_id)
        new_interval = existing["interval_seconds"] if interval_seconds is None else int(interval_seconds)
        new_name = existing["display_name"] if display_name is None else display_name
        new_enabled = existing["enabled"] if enabled is None else bool(enabled)
        new_options = {**existing["options"], **(options or {})}
        connection.execute(
            """
            UPDATE subscriptions
            SET display_name = ?, interval_seconds = ?, enabled = ?, options_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_name, new_interval, 1 if new_enabled else 0, json.dumps(new_options, sort_keys=True), stamp, subscription_id),
        )
        row = connection.execute("SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
    return _row_to_subscription(row)


def delete_subscription(db_path: Path, subscription_id: str) -> dict[str, Any]:
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute("BEGIN IMMEDIATE")
        existing = _read_subscription(connection, subscription_id)
        connection.execute("DELETE FROM subscription_runs WHERE subscription_id = ?", (subscription_id,))
        connection.execute("DELETE FROM subscriptions WHERE id = ?", (subscription_id,))
    return existing


def list_subscription_runs(
    db_path: Path,
    subscription_id: str,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        rows = connection.execute(
            """
            SELECT * FROM subscription_runs
            WHERE subscription_id = ?
            ORDER BY started_at DESC
            LIMIT ?
            """,
            (subscription_id, max(1, int(limit))),
        ).fetchall()
    return [_row_to_run(row) for row in rows]


def recover_interrupted_runs(db_path: Path, *, now: datetime | None = None) -> int:
    """Close interrupted runs on single-process startup, leaving cursors untouched."""

    stamp = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        interrupted = connection.execute(
            """
            UPDATE subscription_runs
            SET status = 'failed', error_code = 'worker_interrupted',
                error_message = 'Subscription execution was interrupted.', ended_at = ?
            WHERE status = 'running'
            """,
            (stamp,),
        )
        connection.execute(
            """
            UPDATE subscriptions
            SET last_status = 'failed', last_error_code = 'worker_interrupted',
                last_error_message = 'Subscription execution was interrupted.',
                last_run_at = ?, next_run_at = ?, updated_at = ?
            WHERE last_status = 'running'
            """,
            (stamp, stamp, stamp),
        )
        return interrupted.rowcount


async def execute_subscription(
    db_path: Path,
    subscription_id: str,
    *,
    executor: Callable[[dict[str, Any]], Awaitable[SubscriptionExecutionResult]],
    due_only: bool = False,
    now: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Atomically claim the subscription, then perform I/O outside the transaction."""

    started_iso = (now or datetime.now(UTC)).isoformat()
    run_id = str(uuid.uuid4())
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute("BEGIN IMMEDIATE")
        sub = _read_subscription(connection, subscription_id)
        if sub["last_status"] == "running":
            raise SubscriptionError("subscription_running", "This subscription is already running.")
        if due_only and (not sub["enabled"] or (sub["next_run_at"] or "") > started_iso):
            raise SubscriptionError("subscription_not_due", "This subscription is no longer due.")
        connection.execute(
            """
            INSERT INTO subscription_runs (id, subscription_id, status, started_at)
            VALUES (?, ?, 'running', ?)
            """,
            (run_id, subscription_id, started_iso),
        )
        connection.execute(
            "UPDATE subscriptions SET last_status = 'running', updated_at = ? WHERE id = ?",
            (started_iso, subscription_id),
        )

    cancelled = None
    try:
        if not default_provider_registry().is_enabled(sub["provider"], db_path=db_path):
            outcome = SubscriptionExecutionResult(
                succeeded=False, error_code="provider_disabled",
                error_message=f"Provider {sub['provider']!r} is disabled.",
            )
        else:
            outcome = await executor(sub)
    except asyncio.CancelledError as exc:
        cancelled = exc
        outcome = SubscriptionExecutionResult(
            succeeded=False,
            error_code="subscription_interrupted",
            error_message="Subscription execution was interrupted.",
        )
    except Exception:
        outcome = SubscriptionExecutionResult(
            succeeded=False,
            error_code="subscription_executor_error",
            error_message="Subscription execution failed.",
        )

    ended = now or datetime.now(UTC)
    ended_iso = ended.isoformat()
    final_status = "succeeded" if outcome.succeeded else "failed"
    if outcome.error_code == "provider_disabled":
        final_status = "skipped"
    message = redact_text(outcome.error_message) if outcome.error_message else None
    with db.connect(db_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = _read_subscription(connection, subscription_id)
        # A worker from before recovery cannot overwrite a newer run's cursor.
        updated = connection.execute(
            """
            UPDATE subscription_runs
            SET status = ?, items_discovered = ?, items_downloaded = ?,
                items_skipped = ?, items_suppressed = ?, error_code = ?,
                error_message = ?, summary_json = ?, ended_at = ?
            WHERE id = ? AND subscription_id = ? AND status = 'running'
            """,
            (
                final_status, int(outcome.items_discovered), int(outcome.items_downloaded),
                int(outcome.items_skipped), int(outcome.items_suppressed), outcome.error_code,
                message, json.dumps(redact_secrets(outcome.summary), sort_keys=True),
                ended_iso, run_id, subscription_id,
            ),
        )
        if updated.rowcount != 1 or current["last_status"] != "running":
            raise SubscriptionError("subscription_run_lost", "This run is no longer current.")
        next_run = ended + timedelta(seconds=min(MAX_INTERVAL_SECONDS, current["interval_seconds"]))
        cursor = outcome.next_cursor if outcome.succeeded else None
        meta = outcome.cursor_meta if outcome.succeeded else None
        connection.execute(
            """
            UPDATE subscriptions
            SET cursor_value = COALESCE(?, cursor_value),
                cursor_meta_json = COALESCE(?, cursor_meta_json), last_status = ?,
                last_error_code = ?, last_error_message = ?, last_run_at = ?,
                next_run_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                cursor, json.dumps(meta, sort_keys=True) if meta is not None else None,
                final_status, outcome.error_code, message, ended_iso,
                next_run.isoformat(), ended_iso, subscription_id,
            ),
        )
        run_row = connection.execute("SELECT * FROM subscription_runs WHERE id = ?", (run_id,)).fetchone()
        result = _read_subscription(connection, subscription_id), _row_to_run(run_row)
    if cancelled is not None:
        raise cancelled
    return result
