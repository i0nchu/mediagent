"""Small, explicit HTTP representations of durable server state.

Tool output belongs to the process doing the work. Browser polling needs
identifiers, progress and recovery actions, never transport metadata.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mediagent.core import db, intake_jobs, subscriptions
from mediagent.core.intake_policy import classify_failure
from mediagent.core.redaction import redact_text
from mediagent.core.tooling import ToolError

_SUMMARY_FIELDS = (
    "files_downloaded", "files_deduplicated", "files_skipped", "files_failed",
    "downloaded", "discovered", "resolved_items", "failed", "partial", "skipped",
    "suppressed", "skipped_items", "blocked_purged", "cbz_packaged", "cbz_existing",
    "cbz_failed_or_incomplete", "scanned", "imported", "adopted", "repaired",
    "existing", "blocked", "unsupported", "bytes_written", "bytes_copied",
)
_JOB_FIELDS = (
    "id", "input_url", "status", "attempts", "max_attempts", "error_code", "failure_kind",
    "retryable", "next_attempt_at", "created_at", "updated_at", "started_at", "ended_at",
)
_SUBSCRIPTION_FIELDS = (
    "id", "provider", "target_kind", "target_id", "display_name", "source_url",
    "interval_seconds", "enabled", "last_status", "last_error_code", "last_run_at",
    "next_run_at", "created_at", "updated_at",
)
_RUN_FIELDS = (
    "id", "subscription_id", "status", "items_discovered", "items_downloaded",
    "items_skipped", "items_suppressed", "error_code", "started_at", "ended_at",
)
_PROVIDER_FIELDS = (
    "provider_id", "display_name", "description", "capabilities", "enabled",
    "dependencies_available", "missing_modules", "optional_extra", "available",
    "unavailable_reason", "auth_configured", "updated_at",
)
_CONFIG_FIELDS = (
    "key", "label", "env_var", "secret", "description", "configured",
    "env_aliases", "matched_env_var", "required_for_auth",
)
_MESSAGES = {
    "transient_network": "Network request failed. Retry when the source is available.",
    "auth_required": "Check the source account and session on the server.",
    "unsupported_media": "No supported media was found.",
    "policy_limit": "Check the configured media size limits.",
    "validation": "Check the input and source settings.",
    "provider_disabled": "Enable this source before retrying.",
    "worker_busy": "Another job or subscription is running.",
    "subscription_running": "This subscription is already running.",
    "worker_interrupted": "The worker stopped. Retry this job.",
    "asset_not_found": "Media not found. Refresh the library.",
    "invalid_asset_tags": "Check tag length and reserved prefixes.",
    "invalid_options": "Keep credentials out of subscription options.",
    "invalid_interval": "Choose a polling interval of at least 60 seconds.",
    "invalid_target": "Check the subscription URL, account or album ID.",
    "invalid_target_kind": "Choose a supported subscription type.",
    "unsupported_subscription_target": "This source does not support that subscription type.",
    "subscription_exists": "This subscription already exists.",
    "subscription_not_found": "Subscription not found. Refresh the list.",
    "unknown_provider": "Source not found. Refresh the available sources.",
    "secret_setting_not_allowed": "Configure source credentials on the server.",
    "job_not_found": "Job not found. Refresh the queue.",
    "job_running": "Wait for the job to finish or cancel it before retrying.",
    "invalid_url": "Provide a public HTTP(S) URL without credentials or a fragment.",
    "empty_input": "Enter a URL to add media.",
}


def _error_code(value: Any) -> str | None:
    if not value:
        return None
    return value if isinstance(value, str) and re.fullmatch(r"[a-z0-9_]{1,96}", value) else "operation_failed"


def _message(code: str | None, kind: str | None = None) -> str | None:
    if not code:
        return None
    kind = kind or classify_failure(code).kind.value
    return _MESSAGES.get(code) or _MESSAGES.get(kind) or f"Operation failed ({code})."


def error_detail(code: str) -> dict[str, str]:
    """Domain exceptions can include raw input, including rejected credentials."""
    safe = _error_code(code) or "operation_failed"
    return {"code": safe, "message": _message(safe) or "Operation failed."}


def tool_error(error: ToolError) -> dict[str, Any]:
    """Retain stable machine codes, not exception details or remote responses."""
    code = _error_code(error.code) or "operation_failed"
    category = error.category.value
    return {
        "code": code, "message": _message(code, classify_failure(code, category=category).kind.value),
        "category": category, "details": {},
    }


def _url(value: str | None) -> str | None:
    if not value or not intake_jobs.is_safe_http_url(value):
        return None
    # Keep the exact input in SQLite for retries, not in browser responses.
    return redact_text(urlsplit(value)._replace(query="", fragment="").geturl())


def _counts(values: Any) -> dict[str, int]:
    if not isinstance(values, Mapping):
        return {}
    return {
        key: values[key] for key in _SUMMARY_FIELDS
        if type(values.get(key)) is int and 0 <= values[key] <= 2**53 - 1
    }


def job_result(data: Mapping[str, Any]) -> dict[str, Any]:
    """Store only the useful counters for new worker runs."""
    counts = _counts(data.get("summary")) if isinstance(data, Mapping) else {}
    return {"summary": counts} if counts else {}


def asset_ids(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    return [item for item in values if isinstance(item, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", item)]


def job(item: Mapping[str, Any]) -> dict[str, Any]:
    public = {key: item[key] for key in _JOB_FIELDS}
    public["input_url"] = _url(item["input_url"]) or "[private]"
    public["retryable"] = bool(item["retryable"])
    public["error_code"] = _error_code(item["error_code"])
    public["error_message"] = _message(public["error_code"], item["failure_kind"])
    public["result"] = job_result(item["result"])
    public["asset_ids"] = asset_ids(item["asset_ids"])
    return public


# Historical jobs can contain megabytes of arbitrary provider metadata. Extract
# only the named counters in SQLite and never deserialize the full result.
_SUMMARY_KEYS = ", ".join(f"'{name}'" for name in _SUMMARY_FIELDS)
_JOB_SELECT = f"""
    SELECT {", ".join(_JOB_FIELDS)},
           CASE WHEN json_valid(result_json) THEN (
               SELECT json_group_object(key, atom)
               FROM json_each(result_json, '$.summary')
               WHERE type = 'integer' AND key IN ({_SUMMARY_KEYS})
           ) END AS counters,
           asset_ids_json
    FROM intake_jobs
"""


def _read_job(row: sqlite3.Row) -> dict[str, Any]:
    values = dict(row)
    values["result"] = {"summary": json.loads(row["counters"] or "{}")}
    try:
        values["asset_ids"] = json.loads(row["asset_ids_json"] or "[]")
    except (ValueError, RecursionError):
        values["asset_ids"] = []
    return job(values)


def _summary(connection: sqlite3.Connection) -> dict[str, int]:
    counts = dict.fromkeys(("pending", "running", "succeeded", "failed", "cancelled"), 0)
    for status, count in connection.execute("SELECT status, COUNT(*) FROM intake_jobs GROUP BY status"):
        if status in counts:
            counts[status] = count
    return counts


def list_jobs(
    db_path: Path, *, status: str | None = None, limit: int = 50, offset: int = 0,
) -> dict[str, Any]:
    where = "WHERE status = ?" if status else ""
    params = (status.strip().lower(),) if status else ()
    with db.connect(db_path) as connection:
        connection.execute("BEGIN")
        # Pick only row IDs while sorting. A filtered page may discard many jobs.
        rows = connection.execute(
            f"""
            {_JOB_SELECT}
            WHERE rowid IN (
                SELECT rowid FROM intake_jobs {where}
                ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?
            )
            ORDER BY created_at DESC, rowid DESC
            """,
            (*params, max(1, min(200, limit)), max(0, offset)),
        )
        return {"jobs": [_read_job(row) for row in rows], "summary": _summary(connection)}


def get_job(db_path: Path, job_id: str) -> dict[str, Any]:
    with db.connect(db_path) as connection:
        row = connection.execute(_JOB_SELECT + " WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise intake_jobs.IntakeJobError("job_not_found", "Intake job not found.")
    return _read_job(row)


def health_counts(db_path: Path) -> dict[str, Any]:
    """Use one consistent snapshot and no subscription JSON or schema writes."""
    with db.connect(db_path) as connection:
        connection.execute("BEGIN")
        return {
            "jobs": _summary(connection),
            "subscriptions": connection.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0],
            "schema_version": connection.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()[0],
        }


def subscription(item: Mapping[str, Any]) -> dict[str, Any]:
    public = {key: item[key] for key in _SUBSCRIPTION_FIELDS}
    public["enabled"] = bool(item["enabled"])
    public["source_url"] = _url(item["source_url"])
    public["last_error_code"] = _error_code(item["last_error_code"])
    public["last_error_message"] = _message(public["last_error_code"])
    for key in ("display_name", "target_id"):
        label = item[key]
        if label:
            public[key] = "[private]" if "/" in label or "\\" in label else redact_text(label[:256])
    return public


def list_subscriptions(
    db_path: Path, *, provider: str | None = None, enabled_only: bool = False,
) -> dict[str, Any]:
    where = "WHERE provider = ?" if provider else "WHERE 1"
    if enabled_only:
        where += " AND enabled = 1"
    with db.connect(db_path) as connection:
        rows = connection.execute(
            f"SELECT {', '.join(_SUBSCRIPTION_FIELDS)} FROM subscriptions {where} ORDER BY created_at, rowid",
            (provider.strip().lower(),) if provider else (),
        )
        items = [subscription(row) for row in rows]
    return {"subscriptions": items, "count": len(items)}


def _run(item: Mapping[str, Any]) -> dict[str, Any]:
    public = {key: item[key] for key in _RUN_FIELDS}
    public["summary"] = _counts(item.get("summary"))
    public["error_code"] = _error_code(item["error_code"])
    public["error_message"] = _message(public["error_code"])
    return public


def subscription_result(data: Mapping[str, Any]) -> dict[str, Any]:
    runs = [
        {"subscription": subscription(item["subscription"]), "run": _run(item["run"])}
        for item in data.get("runs", ())
    ]
    return {"runs": runs, "count": len(runs), "history_sample": [_run(r) for r in data.get("history_sample", ())]}


def provider(item: Mapping[str, Any]) -> dict[str, Any]:
    """Return capabilities and presence flags, not account values or paths."""
    public = {key: item[key] for key in _PROVIDER_FIELDS if key in item}
    public["settings"] = {
        key: value for key, value in item["settings"].items()
        if key in {"poll_interval_seconds", "max_media_bytes"} and type(value) is int
    }
    public["config_fields"] = [
        {key: field[key] for key in _CONFIG_FIELDS if key in field} for field in item["config_fields"]
    ]
    public["subscription_targets"] = sorted(subscriptions.TARGET_KINDS.get(item["provider_id"], ()))
    return public
