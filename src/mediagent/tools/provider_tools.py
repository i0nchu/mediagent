"""Tool operations for modular provider inspection and configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mediagent.core.filesystem import resolve_placeholders
from mediagent.core.providers import ProviderRegistryError, default_provider_registry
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
                name="provider.list",
                description="List all registered platform providers with dependency, auth, and enabled status.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "db_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                output_schema={"type": "object"},
                permissions=(Permission.READ_DB,),
                dry_run_supported=True,
            ),
            handler=provider_list,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="provider.status",
                description="Inspect status, dependencies, and non-secret settings for one provider.",
                input_schema={
                    "type": "object",
                    "required": ["provider_id"],
                    "properties": {
                        "provider_id": {"type": "string"},
                        "db_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                output_schema={"type": "object"},
                permissions=(Permission.READ_DB,),
                dry_run_supported=True,
            ),
            handler=provider_status,
        ),
        ToolDefinition(
            spec=ToolSpec(
                name="provider.configure",
                description="Enable/disable a provider or update its non-secret settings in SQLite.",
                input_schema={
                    "type": "object",
                    "required": ["provider_id"],
                    "properties": {
                        "provider_id": {"type": "string"},
                        "enabled": {"type": "boolean"},
                        "settings": {"type": "object"},
                        "db_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                output_schema={"type": "object"},
                permissions=(Permission.WRITE_DB,),
                dry_run_supported=True,
            ),
            handler=provider_configure,
        ),
    ]


def _resolve_db_path(context: ToolContext, input_data: dict[str, Any]) -> Path | None:
    raw = input_data.get("db_path")
    if raw:
        return Path(resolve_placeholders(str(raw), context.env)).expanduser().resolve()
    return context.db_path


async def provider_list(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    registry = default_provider_registry()
    db_path = _resolve_db_path(context, input_data)
    items = registry.list_providers(db_path=db_path, env=context.env)
    return ToolResult.success({"providers": items, "count": len(items)})


async def provider_status(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    registry = default_provider_registry()
    db_path = _resolve_db_path(context, input_data)
    try:
        item = registry.get_provider_status(str(input_data["provider_id"]), db_path=db_path, env=context.env)
    except ProviderRegistryError as exc:
        return ToolResult.failure(exc.code, str(exc), details=exc.details, category=ErrorCategory.VALIDATION)
    return ToolResult.success({"provider": item})


async def provider_configure(context: ToolContext, input_data: dict[str, Any]) -> ToolResult:
    registry = default_provider_registry()
    db_path = _resolve_db_path(context, input_data)
    if db_path is None:
        return ToolResult.failure(
            "missing_db_path",
            "Provide db_path or set MEDIAGENT_DB_PATH.",
            category=ErrorCategory.VALIDATION,
        )
    provider_id = str(input_data["provider_id"])
    enabled = input_data.get("enabled")
    settings = input_data.get("settings")
    if context.dry_run:
        try:
            current = registry.get_provider_status(provider_id, db_path=db_path, env=context.env)
        except ProviderRegistryError as exc:
            return ToolResult.failure(exc.code, str(exc), details=exc.details, category=ErrorCategory.VALIDATION)
        return ToolResult.success({"provider": current, "dry_run": True})
    try:
        if settings is not None:
            updated = registry.update_settings(
                db_path,
                provider_id,
                settings,
                enabled=enabled,
                env=context.env,
            )
        elif enabled is not None:
            updated = registry.set_enabled(db_path, provider_id, bool(enabled), env=context.env)
        else:
            updated = registry.get_provider_status(provider_id, db_path=db_path, env=context.env)
    except ProviderRegistryError as exc:
        return ToolResult.failure(exc.code, str(exc), details=exc.details, category=ErrorCategory.VALIDATION)
    return ToolResult.success({"provider": updated})
