"""Tool operations for managing and running target subscriptions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mediagent.core.filesystem import resolve_placeholders
from mediagent.core.subscriptions import (
    DEFAULT_INTERVAL_SECONDS,
    SubscriptionError,
    SubscriptionExecutionResult,
    create_subscription,
    delete_subscription,
    execute_subscription,
    list_due_subscriptions,
    list_subscription_runs,
    list_subscriptions,
    update_subscription,
)
from mediagent.core.tooling import (
    ErrorCategory,
    Permission,
    ToolContext,
    ToolDefinition,
    ToolResult,
    ToolSpec,
)


def definitions() -> list[ToolDefinition]:
    return [
        ToolDefinition(
            spec=ToolSpec(
                name="subscription.add",
                description="Create a target subscription for an account, work, or favorites source.",
                input_schema={
                    "type": "object",
                    "required": ["provider", "target_kind", "target"],
                    "properties": {
                        "provider": {"type": "string"},
                        "target_kind": {"type": "string", "enum": ["account", "work", "favorites"]},
                        "target": {"type": "string"},
                        "display_name": {"type": "string"},
                        "interval_seconds": {"type": "integer"},
                        "enabled": {"type": "boolean"},
                        "options": {"type": "object"},
                        "db_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                output_schema={"type": "object"},
                permissions=(Permission.WRITE_DB,),
                dry_run_supported=True,
            ),
            handler=subscription_add,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="subscription.list",
                description="List configured subscriptions and their schedule/cursor status.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "provider": {"type": "string"},
                        "enabled_only": {"type": "boolean"},
                        "due_only": {"type": "boolean"},
                        "db_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                output_schema={"type": "object"},
                permissions=(Permission.READ_DB,),
                dry_run_supported=True,
            ),
            handler=subscription_list,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="subscription.update",
                description="Update interval, enabled state, display name, or options for a subscription.",
                input_schema={
                    "type": "object",
                    "required": ["subscription_id"],
                    "properties": {
                        "subscription_id": {"type": "string"},
                        "display_name": {"type": "string"},
                        "interval_seconds": {"type": "integer"},
                        "enabled": {"type": "boolean"},
                        "options": {"type": "object"},
                        "db_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                output_schema={"type": "object"},
                permissions=(Permission.WRITE_DB,),
                dry_run_supported=True,
            ),
            handler=subscription_update,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="subscription.remove",
                description="Delete a subscription without deleting any downloaded media assets.",
                input_schema={
                    "type": "object",
                    "required": ["subscription_id"],
                    "properties": {
                        "subscription_id": {"type": "string"},
                        "db_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                output_schema={"type": "object"},
                permissions=(Permission.WRITE_DB,),
                dry_run_supported=True,
            ),
            handler=subscription_remove,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="subscription.run",
                description="Execute one subscription (or all due subscriptions) with durable cursor handoff.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "subscription_id": {"type": "string"},
                        "limit": {"type": "integer"},
                        "db_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                output_schema={"type": "object"},
                permissions=(Permission.READ_DB, Permission.WRITE_DB, Permission.NETWORK, Permission.WRITE_FILES),
                dry_run_supported=True,
            ),
            handler=subscription_run,
        ),
    ]


def _resolve_db_path(context: ToolContext, input_data: dict[str, Any]) -> Path | None:
    raw = input_data.get("db_path")
    if raw:
        return Path(resolve_placeholders(str(raw), context.env)).expanduser().resolve()
    return context.db_path


async def subscription_add(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    db_path = _resolve_db_path(context, input_data)
    if db_path is None:
        return ToolResult.failure("missing_db_path", "Provide db_path or set MEDIAGENT_DB_PATH.", category=ErrorCategory.VALIDATION)
    if context.dry_run:
        return ToolResult.success({"dry_run": True, "provider": input_data["provider"], "target": input_data["target"]})
    try:
        sub = create_subscription(
            db_path,
            provider=str(input_data["provider"]),
            target_kind=str(input_data["target_kind"]),
            target=str(input_data["target"]),
            display_name=input_data.get("display_name"),
            interval_seconds=int(input_data.get("interval_seconds", DEFAULT_INTERVAL_SECONDS)),
            enabled=bool(input_data.get("enabled", True)),
            options=input_data.get("options"),
        )
    except SubscriptionError as exc:
        return ToolResult.failure(exc.code, str(exc), details=exc.details, category=ErrorCategory.VALIDATION)
    return ToolResult.success({"subscription": sub})


async def subscription_list(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    db_path = _resolve_db_path(context, input_data)
    if db_path is None:
        return ToolResult.failure("missing_db_path", "Provide db_path or set MEDIAGENT_DB_PATH.", category=ErrorCategory.VALIDATION)
    if input_data.get("due_only"):
        items = list_due_subscriptions(db_path)
    else:
        items = list_subscriptions(
            db_path,
            provider=input_data.get("provider"),
            enabled_only=bool(input_data.get("enabled_only", False)),
        )
    return ToolResult.success({"subscriptions": items, "count": len(items)})


async def subscription_update(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    db_path = _resolve_db_path(context, input_data)
    if db_path is None:
        return ToolResult.failure("missing_db_path", "Provide db_path or set MEDIAGENT_DB_PATH.", category=ErrorCategory.VALIDATION)
    try:
        sub = update_subscription(
            db_path,
            str(input_data["subscription_id"]),
            display_name=input_data.get("display_name"),
            interval_seconds=input_data.get("interval_seconds"),
            enabled=input_data.get("enabled"),
            options=input_data.get("options"),
        )
    except SubscriptionError as exc:
        return ToolResult.failure(exc.code, str(exc), details=exc.details, category=ErrorCategory.VALIDATION)
    return ToolResult.success({"subscription": sub})


async def subscription_remove(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    db_path = _resolve_db_path(context, input_data)
    if db_path is None:
        return ToolResult.failure("missing_db_path", "Provide db_path or set MEDIAGENT_DB_PATH.", category=ErrorCategory.VALIDATION)
    try:
        removed = delete_subscription(db_path, str(input_data["subscription_id"]))
    except SubscriptionError as exc:
        return ToolResult.failure(exc.code, str(exc), details=exc.details, category=ErrorCategory.VALIDATION)
    return ToolResult.success({"removed": removed})


async def _default_executor(context: ToolContext, sub: dict[str, Any]) -> SubscriptionExecutionResult:
    from mediagent.tools.defaults import create_default_registry

    registry = create_default_registry()
    provider = sub["provider"]
    kind = sub["target_kind"]

    if provider == "jmcomic" and kind == "work" and sub.get("source_url"):
        result = await registry.run("comic.link.sync", {"url": sub["source_url"]}, context)
        if not result.is_success:
            return SubscriptionExecutionResult(
                succeeded=False,
                error_code=result.error.code if result.error else "comic_sync_failed",
                error_message=result.error.message if result.error else "JMComic work sync failed.",
            )
        summary = dict(result.data.get("summary") or {})
        return SubscriptionExecutionResult(
            succeeded=True,
            items_discovered=int(summary.get("chapters_total") or summary.get("discovered") or 0),
            items_downloaded=int(summary.get("downloaded") or summary.get("chapters_downloaded") or 0),
            items_skipped=int(summary.get("skipped") or 0),
            items_suppressed=int(summary.get("suppressed") or 0),
            next_cursor=str(summary.get("latest_chapter_id") or sub.get("cursor_value") or ""),
            summary=summary,
        )

    if provider == "instagram" and kind == "favorites":
        result = await registry.run("instagram.saved.sync", {}, context)
        if not result.is_success:
            return SubscriptionExecutionResult(
                succeeded=False,
                error_code=result.error.code if result.error else "instagram_sync_failed",
                error_message=result.error.message if result.error else "Instagram saved sync failed.",
            )
        summary = dict(result.data.get("summary") or {})
        return SubscriptionExecutionResult(
            succeeded=True,
            items_discovered=int(summary.get("discovered") or 0),
            items_downloaded=int(summary.get("downloaded") or 0),
            items_skipped=int(summary.get("skipped") or 0),
            items_suppressed=int(summary.get("suppressed") or 0),
            summary=summary,
        )

    if provider == "instagram" and kind == "account":
        client = context.http_client
        fetcher = getattr(client, "fetch_instagram_account_urls", None)
        if fetcher is None:
            return SubscriptionExecutionResult(
                succeeded=False,
                error_code="instagram_account_adapter_unavailable",
                error_message="Instagram target-account feed adapter requires an authenticated Instagram session.",
            )
        discovered_urls, next_cursor = fetcher(sub["target_id"], cursor=sub.get("cursor_value"))
        downloaded = 0
        skipped = 0
        suppressed = 0
        for post_url in discovered_urls:
            add_res = await registry.run("media.add", {"input": post_url}, context)
            if not add_res.is_success:
                return SubscriptionExecutionResult(
                    succeeded=False,
                    items_discovered=len(discovered_urls),
                    items_downloaded=downloaded,
                    items_skipped=skipped,
                    items_suppressed=suppressed,
                    error_code=add_res.error.code if add_res.error else "media_add_failed",
                    error_message=add_res.error.message if add_res.error else "Failed to ingest target post.",
                )
            item_summary = add_res.data.get("summary") or {}
            downloaded += int(item_summary.get("downloaded") or 0)
            skipped += int(item_summary.get("skipped") or 0)
            suppressed += int(item_summary.get("suppressed") or 0)
        return SubscriptionExecutionResult(
            succeeded=True,
            items_discovered=len(discovered_urls),
            items_downloaded=downloaded,
            items_skipped=skipped,
            items_suppressed=suppressed,
            next_cursor=next_cursor,
            summary={"urls": list(discovered_urls)},
        )

    return SubscriptionExecutionResult(
        succeeded=False,
        error_code="unsupported_subscription_target",
        error_message=f"No executor registered for {provider}:{kind}.",
    )


async def subscription_run(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    db_path = _resolve_db_path(context, input_data)
    if db_path is None:
        return ToolResult.failure("missing_db_path", "Provide db_path or set MEDIAGENT_DB_PATH.", category=ErrorCategory.VALIDATION)

    sub_id = input_data.get("subscription_id")
    if sub_id:
        target_ids = [str(sub_id)]
    else:
        due = list_due_subscriptions(db_path, limit=int(input_data.get("limit", 20)))
        target_ids = [item["id"] for item in due]

    if context.dry_run:
        return ToolResult.success({"dry_run": True, "subscription_ids": target_ids, "count": len(target_ids)})

    results: list[dict[str, Any]] = []
    for target_id in target_ids:
        try:
            updated_sub, run_record = await execute_subscription(
                db_path,
                target_id,
                executor=lambda sub: _default_executor(context, sub),
            )
            results.append({"subscription": updated_sub, "run": run_record})
        except SubscriptionError as exc:
            return ToolResult.failure(exc.code, str(exc), details=exc.details, category=ErrorCategory.VALIDATION)

    return ToolResult.success(
        {
            "runs": results,
            "count": len(results),
            "history_sample": list_subscription_runs(db_path, target_ids[0], limit=5) if len(target_ids) == 1 else [],
        }
    )
