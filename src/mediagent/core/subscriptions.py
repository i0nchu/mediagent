"""Unified target subscription storage, normalization, and execution engine."""

from __future__ import annotations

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
ALLOWED_TARGET_KINDS = frozenset({"account", "work", "favorites"})
_JMCOMIC_ALBUM_RE = re.compile(r"(?:/(?:album|photo)/|^)(\d+)(?:/|$)")
_IG_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,64}$")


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
    if norm_kind == "favorites":
        tid = "favorites"
        label = display_name or f"{norm_provider} favorites"
        return NormalizedTarget(norm_provider, norm_kind, tid, label, None)

    if not raw:
        raise SubscriptionError("invalid_target", "Subscription target must not be empty.")

    if norm_provider == "instagram" and norm_kind == "account":
        username = raw
        if raw.startswith(("http://", "https://")):
            parsed = urlparse(raw)
            segments = [seg for seg in parsed.path.split("/") if seg]
            if not segments:
                raise SubscriptionError("invalid_target", "Instagram account URL must include a username.")
            username = segments[0]
        username = username.lstrip("@").strip().lower()
        if not _IG_USERNAME_RE.fullmatch(username):
            raise SubscriptionError(
                "invalid_target",
                f"Invalid Instagram username: {target!r}.",
                details={"target": target},
            )
        return NormalizedTarget(
            provider=norm_provider,
            target_kind=norm_kind,
            target_id=username,
            display_name=display_name or f"@{username}",
            source_url=f"https://www.instagram.com/{username}/",
        )

    if norm_provider == "jmcomic" and norm_kind == "work":
        match = _JMCOMIC_ALBUM_RE.search(raw)
        if not match:
            raise SubscriptionError(
                "invalid_target",
                f"Invalid JMComic album ID or URL: {target!r}.",
                details={"target": target},
            )
        album_id = match.group(1)
        return NormalizedTarget(
            provider=norm_provider,
            target_kind=norm_kind,
            target_id=album_id,
            display_name=display_name or f"JM#{album_id}",
            source_url=f"https://18comic.vip/album/{album_id}/",
        )

    # Generic fallback for other providers / author targets.
    source_url = raw if raw.startswith(("http://", "https://")) else None
    return NormalizedTarget(
        provider=norm_provider,
        target_kind=norm_kind,
        target_id=raw,
        display_name=display_name or raw,
        source_url=source_url,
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
        "options": json.loads(row["options_json"] or "{}"),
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
    if int(interval_seconds) < MIN_INTERVAL_SECONDS:
        raise SubscriptionError(
            "invalid_interval",
            f"interval_seconds must be at least {MIN_INTERVAL_SECONDS}.",
            details={"interval_seconds": interval_seconds},
        )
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
    clauses: list[str] = []
    params: list[Any] = []
    if provider:
        clauses.append("provider = ?")
        params.append(provider.strip().lower())
    if enabled_only:
        clauses.append("enabled = 1")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        rows = connection.execute(
            f"SELECT * FROM subscriptions {where} ORDER BY created_at ASC",
            tuple(params),
        ).fetchall()
    return [_row_to_subscription(row) for row in rows]


def list_due_subscriptions(
    db_path: Path,
    *,
    now: datetime | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    cutoff = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        rows = connection.execute(
            """
            SELECT * FROM subscriptions
            WHERE enabled = 1 AND (next_run_at IS NULL OR next_run_at <= ?)
            ORDER BY COALESCE(next_run_at, created_at) ASC
            LIMIT ?
            """,
            (cutoff, max(1, int(limit))),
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
    existing = get_subscription(db_path, subscription_id)
    new_interval = existing["interval_seconds"] if interval_seconds is None else int(interval_seconds)
    if new_interval < MIN_INTERVAL_SECONDS:
        raise SubscriptionError(
            "invalid_interval",
            f"interval_seconds must be at least {MIN_INTERVAL_SECONDS}.",
            details={"interval_seconds": new_interval},
        )
    new_name = existing["display_name"] if display_name is None else display_name
    new_enabled = existing["enabled"] if enabled is None else bool(enabled)
    new_options = dict(existing["options"])
    if options is not None:
        new_options.update(options)
    stamp = (now or datetime.now(UTC)).isoformat()
    with db.connect(db_path) as connection:
        ensure_schema(connection)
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
    existing = get_subscription(db_path, subscription_id)
    with db.connect(db_path) as connection:
        ensure_schema(connection)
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


async def execute_subscription(
    db_path: Path,
    subscription_id: str,
    *,
    executor: Callable[[dict[str, Any]], Awaitable[SubscriptionExecutionResult]],
    now: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one subscription with durable audit logging and safe cursor handoff."""

    sub = get_subscription(db_path, subscription_id)
    started_dt = now or datetime.now(UTC)
    started_iso = started_dt.isoformat()
    run_id = str(uuid.uuid4())
    next_run_iso = (started_dt + timedelta(seconds=int(sub["interval_seconds"]))).isoformat()

    registry = default_provider_registry()
    if not registry.is_enabled(sub["provider"], db_path=db_path):
        ended_iso = datetime.now(UTC).isoformat()
        with db.connect(db_path) as connection:
            ensure_schema(connection)
            connection.execute(
                """
                INSERT INTO subscription_runs (
                    id, subscription_id, status, error_code, error_message,
                    summary_json, started_at, ended_at
                )
                VALUES (?, ?, 'skipped', 'provider_disabled', ?, '{}', ?, ?)
                """,
                (run_id, subscription_id, f"Provider {sub['provider']!r} is disabled.", started_iso, ended_iso),
            )
            connection.execute(
                """
                UPDATE subscriptions
                SET last_status = 'skipped', last_error_code = 'provider_disabled',
                    last_error_message = ?, last_run_at = ?, next_run_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (f"Provider {sub['provider']!r} is disabled.", ended_iso, next_run_iso, ended_iso, subscription_id),
            )
            run_row = connection.execute("SELECT * FROM subscription_runs WHERE id = ?", (run_id,)).fetchone()
            sub_row = connection.execute("SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
        return _row_to_subscription(sub_row), _row_to_run(run_row)

    with db.connect(db_path) as connection:
        ensure_schema(connection)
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

    try:
        outcome = await executor(sub)
    except Exception as exc:
        outcome = SubscriptionExecutionResult(
            succeeded=False,
            error_code="subscription_executor_error",
            error_message=f"{type(exc).__name__}: {exc}",
        )

    ended_iso = datetime.now(UTC).isoformat()
    final_status = "succeeded" if outcome.succeeded else "failed"
    # SAFETY: only advance cursor_value when the run completed cleanly.
    new_cursor = outcome.next_cursor if (outcome.succeeded and outcome.next_cursor is not None) else sub["cursor_value"]
    new_cursor_meta = (
        outcome.cursor_meta
        if (outcome.succeeded and outcome.cursor_meta is not None)
        else sub["cursor_meta"]
    )
    with db.connect(db_path) as connection:
        ensure_schema(connection)
        connection.execute(
            """
            UPDATE subscription_runs
            SET status = ?, items_discovered = ?, items_downloaded = ?,
                items_skipped = ?, items_suppressed = ?, error_code = ?,
                error_message = ?, summary_json = ?, ended_at = ?
            WHERE id = ?
            """,
            (
                final_status,
                int(outcome.items_discovered),
                int(outcome.items_downloaded),
                int(outcome.items_skipped),
                int(outcome.items_suppressed),
                outcome.error_code,
                outcome.error_message,
                json.dumps(outcome.summary, sort_keys=True),
                ended_iso,
                run_id,
            ),
        )
        connection.execute(
            """
            UPDATE subscriptions
            SET cursor_value = ?, cursor_meta_json = ?, last_status = ?,
                last_error_code = ?, last_error_message = ?, last_run_at = ?,
                next_run_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_cursor,
                json.dumps(new_cursor_meta, sort_keys=True),
                final_status,
                outcome.error_code,
                outcome.error_message,
                ended_iso,
                next_run_iso,
                ended_iso,
                subscription_id,
            ),
        )
        run_row = connection.execute("SELECT * FROM subscription_runs WHERE id = ?", (run_id,)).fetchone()
        sub_row = connection.execute("SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
    return _row_to_subscription(sub_row), _row_to_run(run_row)
