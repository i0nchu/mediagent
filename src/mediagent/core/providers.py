"""Modular provider registry, dependency checks, and SQLite settings persistence."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from mediagent.core import db


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS provider_settings (
    provider_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    settings_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);
"""


class ProviderRegistryError(ValueError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


@dataclass(frozen=True)
class ProviderConfigField:
    key: str
    label: str
    env_var: str | None = None
    secret: bool = False
    description: str = ""

    def to_status_dict(self, env: Mapping[str, str], settings: Mapping[str, Any]) -> dict[str, Any]:
        env_present = bool(self.env_var and str(env.get(self.env_var, "")).strip())
        setting_present = self.key in settings and settings[self.key] not in (None, "")
        payload: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "env_var": self.env_var,
            "secret": self.secret,
            "description": self.description,
            "configured": env_present or setting_present,
        }
        if not self.secret:
            if setting_present:
                payload["value"] = settings[self.key]
            elif env_present and self.env_var:
                payload["value"] = env[self.env_var]
        return payload


@dataclass(frozen=True)
class ProviderDescriptor:
    provider_id: str
    display_name: str
    description: str
    capabilities: tuple[str, ...]
    required_modules: tuple[str, ...] = ()
    optional_extra: str | None = None
    config_fields: tuple[ProviderConfigField, ...] = ()
    default_enabled: bool = True

    def secret_keys(self) -> frozenset[str]:
        return frozenset(field.key for field in self.config_fields if field.secret)


def ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA_SQL)


def _default_module_checker(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


class ProviderRegistry:
    def __init__(
        self,
        descriptors: tuple[ProviderDescriptor, ...] | list[ProviderDescriptor],
        *,
        module_checker: Callable[[str], bool] | None = None,
    ) -> None:
        self._descriptors = {item.provider_id: item for item in descriptors}
        self._order = tuple(item.provider_id for item in descriptors)
        self._module_checker = module_checker or _default_module_checker

    def provider_ids(self) -> tuple[str, ...]:
        return self._order

    def get_descriptor(self, provider_id: str) -> ProviderDescriptor:
        key = provider_id.strip().lower()
        descriptor = self._descriptors.get(key)
        if descriptor is None:
            raise ProviderRegistryError(
                "unknown_provider",
                f"Unknown provider: {provider_id!r}.",
                details={"provider_id": provider_id},
            )
        return descriptor

    def _read_persisted(self, db_path: Path | None) -> dict[str, dict[str, Any]]:
        if db_path is None or not db_path.is_file():
            return {}
        with db.connect(db_path) as connection:
            ensure_schema(connection)
            rows = connection.execute(
                "SELECT provider_id, enabled, settings_json, updated_at FROM provider_settings"
            ).fetchall()
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                settings = json.loads(row["settings_json"] or "{}")
                if not isinstance(settings, dict):
                    settings = {}
            except json.JSONDecodeError:
                settings = {}
            result[str(row["provider_id"])] = {
                "enabled": bool(row["enabled"]),
                "settings": settings,
                "updated_at": row["updated_at"],
            }
        return result

    def _build_status(
        self,
        descriptor: ProviderDescriptor,
        *,
        env: Mapping[str, str],
        persisted: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        missing_modules = [
            mod for mod in descriptor.required_modules if not self._module_checker(mod)
        ]
        dependencies_available = not missing_modules
        enabled = bool(persisted["enabled"]) if persisted is not None else descriptor.default_enabled
        raw_settings = dict(persisted["settings"]) if persisted is not None else {}
        secret_keys = descriptor.secret_keys()
        safe_settings = {k: v for k, v in raw_settings.items() if k not in secret_keys}
        fields = [field.to_status_dict(env, safe_settings) for field in descriptor.config_fields]
        secret_fields = [field for field in fields if field["secret"]]
        auth_configured = all(field["configured"] for field in secret_fields) if secret_fields else True

        unavailable_reason: str | None = None
        if not enabled:
            unavailable_reason = "disabled"
        elif not dependencies_available:
            if descriptor.optional_extra:
                unavailable_reason = f"missing_extra:{descriptor.optional_extra}"
            else:
                unavailable_reason = "missing_dependency"

        return {
            "provider_id": descriptor.provider_id,
            "display_name": descriptor.display_name,
            "description": descriptor.description,
            "capabilities": list(descriptor.capabilities),
            "enabled": enabled,
            "dependencies_available": dependencies_available,
            "missing_modules": missing_modules,
            "optional_extra": descriptor.optional_extra,
            "available": enabled and dependencies_available,
            "unavailable_reason": unavailable_reason,
            "auth_configured": auth_configured,
            "settings": safe_settings,
            "config_fields": fields,
            "updated_at": persisted["updated_at"] if persisted is not None else None,
        }

    def list_providers(
        self,
        *,
        db_path: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        persisted = self._read_persisted(db_path)
        active_env = env or {}
        return [
            self._build_status(
                self._descriptors[provider_id],
                env=active_env,
                persisted=persisted.get(provider_id),
            )
            for provider_id in self._order
        ]

    def get_provider_status(
        self,
        provider_id: str,
        *,
        db_path: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        descriptor = self.get_descriptor(provider_id)
        persisted = self._read_persisted(db_path).get(descriptor.provider_id)
        return self._build_status(descriptor, env=env or {}, persisted=persisted)

    def is_enabled(self, provider_id: str, *, db_path: Path | None = None) -> bool:
        descriptor = self.get_descriptor(provider_id)
        persisted = self._read_persisted(db_path).get(descriptor.provider_id)
        return bool(persisted["enabled"]) if persisted is not None else descriptor.default_enabled

    def set_enabled(
        self,
        db_path: Path,
        provider_id: str,
        enabled: bool,
        *,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        descriptor = self.get_descriptor(provider_id)
        now = datetime.now(UTC).isoformat()
        with db.connect(db_path) as connection:
            ensure_schema(connection)
            existing = connection.execute(
                "SELECT settings_json FROM provider_settings WHERE provider_id = ?",
                (descriptor.provider_id,),
            ).fetchone()
            settings_json = existing["settings_json"] if existing else "{}"
            connection.execute(
                """
                INSERT INTO provider_settings (provider_id, enabled, settings_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(provider_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (descriptor.provider_id, 1 if enabled else 0, settings_json, now),
            )
        return self.get_provider_status(descriptor.provider_id, db_path=db_path, env=env)

    def update_settings(
        self,
        db_path: Path,
        provider_id: str,
        settings: Mapping[str, Any],
        *,
        enabled: bool | None = None,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        descriptor = self.get_descriptor(provider_id)
        secret_keys = descriptor.secret_keys()
        disallowed = sorted(k for k in settings if k in secret_keys or _looks_like_secret_key(k))
        if disallowed:
            raise ProviderRegistryError(
                "secret_setting_not_allowed",
                "Secret credentials cannot be stored in provider_settings; configure them via environment or session files.",
                details={"provider_id": descriptor.provider_id, "keys": disallowed},
            )
        now = datetime.now(UTC).isoformat()
        with db.connect(db_path) as connection:
            ensure_schema(connection)
            existing = connection.execute(
                "SELECT enabled, settings_json FROM provider_settings WHERE provider_id = ?",
                (descriptor.provider_id,),
            ).fetchone()
            current_enabled = bool(existing["enabled"]) if existing else descriptor.default_enabled
            try:
                current_settings = json.loads(existing["settings_json"] or "{}") if existing else {}
                if not isinstance(current_settings, dict):
                    current_settings = {}
            except json.JSONDecodeError:
                current_settings = {}
            for key, value in settings.items():
                if value is None:
                    current_settings.pop(key, None)
                else:
                    current_settings[key] = value
            final_enabled = current_enabled if enabled is None else bool(enabled)
            connection.execute(
                """
                INSERT INTO provider_settings (provider_id, enabled, settings_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(provider_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    settings_json = excluded.settings_json,
                    updated_at = excluded.updated_at
                """,
                (
                    descriptor.provider_id,
                    1 if final_enabled else 0,
                    json.dumps(current_settings, sort_keys=True),
                    now,
                ),
            )
        return self.get_provider_status(descriptor.provider_id, db_path=db_path, env=env)


def _looks_like_secret_key(key: str) -> bool:
    lowered = key.strip().lower()
    return any(token in lowered for token in ("password", "secret", "token", "cookie", "api_hash", "session_key"))


BUILTIN_PROVIDERS: tuple[ProviderDescriptor, ...] = (
    ProviderDescriptor(
        provider_id="instagram",
        display_name="Instagram",
        description="Instagram exact links, saved posts, and target account subscriptions.",
        capabilities=("exact_link", "subscription", "favorites"),
        required_modules=("instagrapi",),
        config_fields=(
            ProviderConfigField("username", "Username", env_var="INSTAGRAM_USERNAME"),
            ProviderConfigField("session_path", "Session Path", env_var="INSTAGRAM_SESSION_PATH"),
            ProviderConfigField("password", "Password", env_var="INSTAGRAM_PASSWORD", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="jmcomic",
        display_name="JMComic",
        description="JMComic exact album links, favorites sync, and target work subscriptions.",
        capabilities=("exact_link", "subscription", "favorites"),
        required_modules=("PIL", "Crypto"),
        config_fields=(
            ProviderConfigField("username", "Username", env_var="JMCOMIC_USERNAME"),
            ProviderConfigField("session_path", "Session Path", env_var="JMCOMIC_SESSION_PATH"),
            ProviderConfigField("password", "Password", env_var="JMCOMIC_PASSWORD", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="telegram",
        display_name="Telegram",
        description="Telegram inbox sync and message link resolution.",
        capabilities=("inbox", "exact_link"),
        required_modules=("telethon",),
        config_fields=(
            ProviderConfigField("inbox_chat", "Inbox Chat", env_var="MEDIAGENT_TELEGRAM_INBOX_CHAT"),
            ProviderConfigField("session_path", "Session Path", env_var="TELEGRAM_SESSION_PATH"),
            ProviderConfigField("api_id", "API ID", env_var="TELEGRAM_API_ID", secret=True),
            ProviderConfigField("api_hash", "API Hash", env_var="TELEGRAM_API_HASH", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="x",
        display_name="X (Twitter)",
        description="Exact X/Twitter post resolution via public or self-hosted FxEmbed v2.",
        capabilities=("exact_link",),
        config_fields=(
            ProviderConfigField("fxembed_base_url", "FxEmbed Base URL", env_var="MEDIAGENT_X_FXEMBED_BASE_URL"),
            ProviderConfigField("auth_token", "Session Auth Token", env_var="MEDIAGENT_X_AUTH_TOKEN", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="pixiv",
        display_name="Pixiv",
        description="Pixiv exact artwork links and bookmark synchronization.",
        capabilities=("exact_link", "favorites"),
        config_fields=(
            ProviderConfigField("session_path", "Session Path", env_var="PIXIV_SESSION_PATH"),
            ProviderConfigField("refresh_token", "Refresh Token", env_var="PIXIV_REFRESH_TOKEN", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="reddit",
        display_name="Reddit",
        description="Reddit exact post and direct media links.",
        capabilities=("exact_link",),
        config_fields=(
            ProviderConfigField("client_id", "Client ID", env_var="REDDIT_CLIENT_ID"),
            ProviderConfigField("client_secret", "Client Secret", env_var="REDDIT_CLIENT_SECRET", secret=True),
            ProviderConfigField("refresh_token", "Refresh Token", env_var="REDDIT_REFRESH_TOKEN", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="nhentai",
        display_name="nhentai",
        description="nhentai exact gallery links and CBZ packaging.",
        capabilities=("exact_link",),
        config_fields=(
            ProviderConfigField("session_path", "Session Path", env_var="NHENTAI_SESSION_PATH"),
            ProviderConfigField("cookie", "Cookie", env_var="NHENTAI_COOKIE", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="pornhub",
        display_name="Pornhub",
        description="Pornhub exact video downloads via optional yt-dlp backend.",
        capabilities=("exact_link",),
        required_modules=("yt_dlp",),
        optional_extra="video",
        config_fields=(
            ProviderConfigField("max_media_bytes", "Max Video Bytes", env_var="MEDIAGENT_PORNHUB_MAX_MEDIA_BYTES"),
        ),
    ),
)


def default_provider_registry(
    *,
    module_checker: Callable[[str], bool] | None = None,
) -> ProviderRegistry:
    return ProviderRegistry(BUILTIN_PROVIDERS, module_checker=module_checker)
