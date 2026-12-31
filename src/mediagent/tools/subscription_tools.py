"""Tool operations for managing and running target subscriptions."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from mediagent.core.filesystem import ensure_inside, resolve_placeholders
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
    normalize_target,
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
from mediagent.platforms.instagram import auth as instagram_auth
from mediagent.platforms.instagram import client as instagram_client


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
                        "due_only": {"type": "boolean"},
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


def _resolve_db_path(context: ToolContext, input_data: dict[str, Any]) -> Path | ToolResult:
    raw = input_data.get("db_path")
    if raw:
        try:
            path = Path(resolve_placeholders(str(raw), context.env)).expanduser()
            path = (context.cwd / path).resolve()
            ensure_inside(path, context.allowed_write_roots())
            return path
        except (OSError, ValueError):
            return ToolResult.failure("unsafe_db_path", "Invalid subscription database path.", category=ErrorCategory.FILESYSTEM)
    if context.db_path is None:
        return ToolResult.failure("missing_db_path", "Provide db_path or set MEDIAGENT_DB_PATH.", category=ErrorCategory.VALIDATION)
    return context.db_path


async def subscription_add(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    db_path = _resolve_db_path(context, input_data)
    if isinstance(db_path, ToolResult):
        return db_path
    try:
        if context.dry_run:
            normalized = normalize_target(input_data["provider"], input_data["target_kind"], input_data["target"])
            return ToolResult.success({"dry_run": True, "provider": normalized.provider, "target": normalized.target_id})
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
    if isinstance(db_path, ToolResult):
        return db_path
    if input_data.get("due_only"):
        items = list_due_subscriptions(db_path, provider=input_data.get("provider"))
    else:
        items = list_subscriptions(
            db_path,
            provider=input_data.get("provider"),
            enabled_only=bool(input_data.get("enabled_only", False)),
        )
    return ToolResult.success({"subscriptions": items, "count": len(items)})


async def subscription_update(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    db_path = _resolve_db_path(context, input_data)
    if isinstance(db_path, ToolResult):
        return db_path
    if context.dry_run:
        return ToolResult.success({"dry_run": True, "subscription_id": input_data["subscription_id"]})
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
    if isinstance(db_path, ToolResult):
        return db_path
    if context.dry_run:
        return ToolResult.success({"dry_run": True, "subscription_id": input_data["subscription_id"]})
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
        if not result.is_success or result.data.get("budget_exhausted"):
            return SubscriptionExecutionResult(
                succeeded=False,
                error_code=result.error.code if result.error else "comic_sync_failed",
                error_message=result.error.message if result.error else "JMComic work sync failed.",
            )
        summary = dict(result.data.get("summary") or {})
        return SubscriptionExecutionResult(
            succeeded=True,
            items_discovered=int(summary.get("resolved_items") or summary.get("chapters_total") or summary.get("discovered") or 0),
            items_downloaded=int(summary.get("downloaded") or summary.get("chapters_downloaded") or 0),
            items_skipped=int(summary.get("skipped") or 0),
            items_suppressed=int(summary.get("suppressed") or 0),
            next_cursor=summary.get("latest_chapter_id"),
            summary=summary,
        )

    if provider == "instagram" and kind == "favorites":
        # Subscription cursors are independent from the CLI's saved feed.
        request = {"store_cursor": False, "retry_failed": True}
        if sub.get("cursor_value"):
            request["cursor"] = sub["cursor_value"]
        result = await registry.run("instagram.saved.sync", request, context)
        if not result.is_success:
            return SubscriptionExecutionResult(
                succeeded=False,
                error_code=result.error.code if result.error else "instagram_sync_failed",
                error_message=result.error.message if result.error else "Instagram saved sync failed.",
            )
        summary = dict(result.data.get("summary") or {})
        return SubscriptionExecutionResult(
            succeeded=True,
            items_discovered=int(summary.get("collected") or summary.get("discovered") or 0),
            items_downloaded=int(summary.get("downloaded") or 0),
            items_skipped=int(summary.get("skipped") or 0),
            items_suppressed=int(summary.get("suppressed") or 0),
            next_cursor=summary.get("next_cursor") or "",
            summary=summary,
        )

    if provider == "instagram" and kind == "account":
        try:
            discovered_urls, next_cursor = instagram_client.get_account_page(
                sub["target_id"], cursor=sub.get("cursor_value") or None, env=context.env, cwd=context.cwd,
                http_client=context.http_client, allowed_roots=context.allowed_write_roots(),
            )
        except instagram_auth.InstagramPlatformError as exc:
            return SubscriptionExecutionResult(succeeded=False, error_code=exc.code, error_message=str(exc))
        downloaded = 0
        skipped = 0
        suppressed = 0
        for post_url in discovered_urls:
            add_res = await registry.run("media.add", {"input": post_url}, context)
            item_summary = add_res.data.get("summary") or {}
            if (
                not add_res.is_success or add_res.data.get("budget_exhausted")
                or item_summary.get("partial") or item_summary.get("failed")
            ):
                return SubscriptionExecutionResult(
                    succeeded=False,
                    items_discovered=len(discovered_urls),
                    items_downloaded=downloaded,
                    items_skipped=skipped,
                    items_suppressed=suppressed,
                    error_code=add_res.error.code if add_res.error else "media_add_failed",
                    error_message=add_res.error.message if add_res.error else "Failed to ingest target post.",
                )
            downloaded += int(item_summary.get("downloaded") or 0)
            skipped += int(item_summary.get("skipped_items") or item_summary.get("skipped") or 0)
            suppressed += int(item_summary.get("blocked_purged") or item_summary.get("suppressed") or 0)
        return SubscriptionExecutionResult(
            succeeded=True,
            items_discovered=len(discovered_urls),
            items_downloaded=downloaded,
            items_skipped=skipped,
            items_suppressed=suppressed,
            # Empty cursor starts the next scan at the newest post.
            next_cursor=next_cursor or "",
            summary={"posts": len(discovered_urls)},
        )

    return SubscriptionExecutionResult(
        succeeded=False,
        error_code="unsupported_subscription_target",
        error_message=f"No executor registered for {provider}:{kind}.",
    )


async def subscription_run(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    db_path = _resolve_db_path(context, input_data)
    if isinstance(db_path, ToolResult):
        return db_path

    sub_id = input_data.get("subscription_id")
    if sub_id:
        target_ids = [str(sub_id)]
    else:
        due = list_due_subscriptions(db_path, limit=int(input_data.get("limit", 20)))
        target_ids = [item["id"] for item in due]

    if context.dry_run:
        return ToolResult.success({"dry_run": True, "subscription_ids": target_ids, "count": len(target_ids)})

    context = replace(context, db_path=db_path)
    results: list[dict[str, Any]] = []
    for target_id in target_ids:
        try:
            updated_sub, run_record = await execute_subscription(
                db_path,
                target_id,
                due_only=not sub_id or bool(input_data.get("due_only")),
                executor=lambda sub: _default_executor(context, sub),
            )
            results.append({"subscription": updated_sub, "run": run_record})
        except SubscriptionError as exc:
            if exc.code in {"subscription_not_due", "subscription_running", "subscription_not_found"} and not sub_id:
                continue
            return ToolResult.failure(exc.code, str(exc), details=exc.details, category=ErrorCategory.VALIDATION)

    data = {
        "runs": results,
        "count": len(results),
        "history_sample": list_subscription_runs(db_path, target_ids[0], limit=5) if len(target_ids) == 1 else [],
    }
    failed = next((item["run"] for item in results if item["run"]["status"] == "failed"), None)
    if failed:
        return ToolResult.failure(
            failed["error_code"] or "subscription_failed",
            failed["error_message"] or "Subscription execution failed.",
            data=data,
        )
    return ToolResult.success(data)
