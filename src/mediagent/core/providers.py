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

from urllib.parse import urlparse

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


def _is_endpoint_url(value: str) -> bool:
    """Check URL shape only. The adapter applies path, network and DNS policy before use."""
    try:
        parsed = urlparse(value)
        parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme in {"http", "https"} and bool(parsed.hostname)
        and parsed.username is None and parsed.password is None
        and not parsed.query and not parsed.fragment and not parsed.params
    )


@dataclass(frozen=True)
class ProviderConfigField:
    key: str
    label: str
    env_var: str | None = None
    env_aliases: tuple[str, ...] = ()
    secret: bool = False
    required_for_auth: bool = False
    description: str = ""

    def _resolve_env(self, env: Mapping[str, str]) -> tuple[str | None, str | None]:
        candidates = (self.env_var, *self.env_aliases)
        for name in candidates:
            if not name:
                continue
            value = env.get(name)
            if value is not None and str(value).strip():
                return name, str(value).strip()
        return None, None

    def to_status_dict(self, env: Mapping[str, str]) -> dict[str, Any]:
        matched_env, matched_value = self._resolve_env(env)
        payload: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "env_var": self.env_var,
            "secret": self.secret,
            "description": self.description,
            "configured": matched_env is not None,
        }
        if self.env_aliases:
            payload["env_aliases"] = list(self.env_aliases)
        if matched_env and matched_env != self.env_var:
            payload["matched_env_var"] = matched_env
        if self.required_for_auth:
            payload["required_for_auth"] = True
        if not self.secret and matched_value is not None and not _contains_secret(self.key, matched_value):
            payload["value"] = matched_value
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

    def auth_configured(self, env: Mapping[str, str]) -> bool:
        """Check for one complete configuration without opening credentials or verifying a login."""
        present = {field.key for field in self.config_fields if field._resolve_env(env)[0]}
        if self.provider_id == "instagram":
            if "profiles" in present:
                from mediagent.platforms.instagram import auth

                try:
                    aliases = auth._parse_profile_aliases(env[auth.INSTAGRAM_PROFILES_ENV])
                except auth.InstagramPlatformError:
                    return False
                return all(
                    env.get(f"{auth.INSTAGRAM_PROFILE_ENV_PREFIX}{suffix}_SESSION_FILE", "").strip()
                    for _, suffix in aliases
                )
            return "session_path" in present or (
                {"username", "password"} <= present and bool(env.get("MEDIAGENT_DATA_DIR", "").strip())
            )
        if self.provider_id == "jmcomic":
            return bool(present & {"cookie_file", "session_path"}) or {"username", "password"} <= present
        if self.provider_id == "nhentai":
            return bool(present & {"cookie", "session_path"})
        if self.provider_id == "telegram":
            try:
                api_id = int(env.get("TELEGRAM_API_ID", ""))
            except ValueError:
                return False
            session = "session_path" in present or bool(env.get("MEDIAGENT_DATA_DIR", "").strip())
            return api_id > 0 and "api_hash" in present and session
        if self.provider_id == "pixiv":
            return bool(present & {"refresh_token", "session_path"}) or {"access_token", "expires_at"} <= present
        if self.provider_id == "reddit":
            return "user_agent" in present and (
                bool(present & {"access_token", "credentials_file"}) or {"client_id", "refresh_token"} <= present
            )
        if self.provider_id == "x":
            # The current exact-link adapter uses FxEmbed. Legacy OAuth tokens do not select an endpoint.
            mode = env.get("MEDIAGENT_X_ENDPOINT_MODE", "public").strip()
            if mode == "public":
                return "fxembed_base_url" not in present
            return mode == "self_hosted" and _is_endpoint_url(env.get("MEDIAGENT_X_ENDPOINT_URL", "").strip())
        return all(field.key in present for field in self.config_fields if field.secret or field.required_for_auth)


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
        safe_settings = {k: v for k, v in raw_settings.items() if k not in secret_keys and not _contains_secret(k, v)}
        # Adapters consume the environment. Persisted preferences remain visible separately.
        fields = [field.to_status_dict(env) for field in descriptor.config_fields]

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
            "auth_configured": descriptor.auth_configured(env),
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
        return self.update_settings(db_path, provider_id, {}, enabled=enabled, env=env)

    def apply_setup(
        self,
        db_path: Path,
        enabled_providers: list[str] | None,
        settings: Mapping[str, Mapping[str, Any]],
    ) -> None:
        """Commit all source choices and the setup marker together."""
        enabled = None if enabled_providers is None else {
            self.get_descriptor(key).provider_id for key in enabled_providers
        }
        updates = {self.get_descriptor(key).provider_id: value for key, value in settings.items()}
        with db.connect(db_path) as connection:
            ensure_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            for key, descriptor in self._descriptors.items():
                if enabled is not None or key in updates:
                    self._write_settings(
                        connection, descriptor, updates.get(key, {}),
                        None if enabled is None else key in enabled,
                    )
            connection.execute(
                """
                INSERT INTO schema_meta (key, value) VALUES ('phase3_setup_completed', '1')
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """
            )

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
        with db.connect(db_path) as connection:
            ensure_schema(connection)
            connection.execute("BEGIN IMMEDIATE")
            self._write_settings(connection, descriptor, settings, enabled)
        return self.get_provider_status(descriptor.provider_id, db_path=db_path, env=env)

    @staticmethod
    def _write_settings(
        connection: sqlite3.Connection,
        descriptor: ProviderDescriptor,
        settings: Mapping[str, Any],
        enabled: bool | None,
    ) -> None:
        secret_keys = descriptor.secret_keys()
        disallowed = sorted(k for k, v in settings.items() if k in secret_keys or _contains_secret(k, v))
        if disallowed:
            raise ProviderRegistryError(
                "secret_setting_not_allowed",
                "Secret credentials cannot be stored in provider_settings; configure them via environment or session files.",
                details={"provider_id": descriptor.provider_id, "keys": disallowed},
            )
        now = datetime.now(UTC).isoformat()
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



def _contains_secret(key: str, value: Any) -> bool:
    if _looks_like_secret_key(key):
        return True
    if key == "fxembed_base_url" and isinstance(value, str) and value:
        return not _is_endpoint_url(value)
    if isinstance(value, dict):
        return any(_contains_secret(k, v) for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_secret("", v) for v in value)
    return False


def _looks_like_secret_key(key: str) -> bool:
    lowered = key.strip().lower()
    return any(token in lowered for token in ("password", "secret", "token", "cookie", "api_hash", "session_key", "api_key", "authorization"))


BUILTIN_PROVIDERS: tuple[ProviderDescriptor, ...] = (
    ProviderDescriptor(
        provider_id="instagram",
        display_name="Instagram",
        description="Instagram exact links, saved posts, and target account subscriptions.",
        capabilities=("exact_link", "subscription", "favorites"),
        required_modules=("instagrapi",),
        config_fields=(
            ProviderConfigField("username", "Account", env_var="INSTAGRAM_ACCOUNT"),
            ProviderConfigField("session_path", "Session File", env_var="INSTAGRAM_SESSION_FILE"),
            ProviderConfigField("profiles", "Profiles", env_var="MEDIAGENT_INSTAGRAM_PROFILES"),
            ProviderConfigField("password", "Secret", env_var="INSTAGRAM_SECRET", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="jmcomic",
        display_name="JMComic",
        description="JMComic exact album links, favorites sync, and target work subscriptions.",
        capabilities=("exact_link", "subscription", "favorites"),
        required_modules=("PIL", "Crypto"),
        config_fields=(
            ProviderConfigField(
                "username",
                "Username",
                env_var="MEDIAGENT_JMCOMIC_USERNAME",
                env_aliases=("JMCOMIC_USERNAME", "18COMIC_USERNAME", "19COMIC_USERNAME"),
            ),
            ProviderConfigField(
                "session_path",
                "Session File",
                env_var="MEDIAGENT_JMCOMIC_SESSION_FILE",
                env_aliases=("JMCOMIC_SESSION_FILE", "18COMIC_SESSION_FILE", "19COMIC_SESSION_FILE"),
            ),
            ProviderConfigField(
                "cookie_file",
                "Cookie File",
                env_var="MEDIAGENT_JMCOMIC_COOKIE_FILE",
                env_aliases=("JMCOMIC_COOKIE_FILE", "18COMIC_COOKIE_FILE", "19COMIC_COOKIE_FILE"),
            ),
            ProviderConfigField(
                "password",
                "Password",
                env_var="MEDIAGENT_JMCOMIC_PASSWORD",
                env_aliases=("JMCOMIC_PASSWORD", "18COMIC_PASSWORD", "19COMIC_PASSWORD"),
                secret=True,
            ),
        ),
    ),
    ProviderDescriptor(
        provider_id="telegram",
        display_name="Telegram",
        description="Telegram inbox sync and message link resolution.",
        capabilities=("inbox", "exact_link"),
        required_modules=("telethon",),
        config_fields=(
            ProviderConfigField(
                "inbox_chat",
                "Inbox Chat",
                env_var="MEDIAGENT_TELEGRAM_INBOX_CHAT_ID",
                env_aliases=("MEDIAGENT_TELEGRAM_INBOX_CHAT_USERNAME", "MEDIAGENT_TELEGRAM_INBOX_CHAT"),
            ),
            ProviderConfigField("phone_number", "Phone Number", env_var="TELEGRAM_PHONE_NUMBER"),
            ProviderConfigField("session_path", "Session File", env_var="TELEGRAM_SESSION_FILE"),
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
            ProviderConfigField("endpoint_mode", "Endpoint Mode", env_var="MEDIAGENT_X_ENDPOINT_MODE"),
            ProviderConfigField("fxembed_base_url", "Endpoint URL", env_var="MEDIAGENT_X_ENDPOINT_URL"),
            ProviderConfigField("credentials_file", "Credentials File", env_var="X_CREDENTIALS_FILE"),
            ProviderConfigField("auth_token", "Access Token", env_var="X_ACCESS_TOKEN", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="pixiv",
        display_name="Pixiv",
        description="Pixiv exact artwork links and bookmark synchronization.",
        capabilities=("exact_link", "favorites"),
        config_fields=(
            ProviderConfigField("session_path", "Credentials File", env_var="PIXIV_CREDENTIALS_FILE"),
            ProviderConfigField("access_token", "Access Token", env_var="PIXIV_ACCESS_TOKEN", secret=True),
            ProviderConfigField("expires_at", "Token Expiration", env_var="PIXIV_TOKEN_EXPIRES_AT"),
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
            ProviderConfigField("user_agent", "User Agent", env_var="REDDIT_USER_AGENT", required_for_auth=True),
            ProviderConfigField("credentials_file", "Credentials File", env_var="REDDIT_CREDENTIALS_FILE"),
            ProviderConfigField("access_token", "Access Token", env_var="REDDIT_ACCESS_TOKEN", secret=True),
            ProviderConfigField("client_secret", "Client Secret", env_var="REDDIT_CLIENT_SECRET", secret=True),
            ProviderConfigField("refresh_token", "Refresh Token", env_var="REDDIT_REFRESH_TOKEN", secret=True),
        ),
    ),
    ProviderDescriptor(
        provider_id="nhentai",
        display_name="nhentai",
        description="nhentai exact gallery links and CBZ packaging.",
        capabilities=("exact_link", "favorites"),
        config_fields=(
            ProviderConfigField(
                "session_path",
                "Session File",
                env_var="MEDIAGENT_NHENTAI_SESSION_FILE",
                env_aliases=("NHENTAI_SESSION_FILE",),
            ),
            ProviderConfigField(
                "cookie",
                "Cookie File",
                env_var="MEDIAGENT_NHENTAI_COOKIE_FILE",
                env_aliases=("NHENTAI_COOKIE_FILE",),
                secret=True,
            ),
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


def detect_provider_for_url(url: str) -> str | None:
    """Best-effort mapping from an HTTP(S) URL to a registered provider ID."""

    from mediagent.platforms.instagram import links as instagram_links
    from mediagent.platforms.jmcomic import links as jmcomic_links
    from mediagent.platforms.nhentai import links as nhentai_links
    from mediagent.platforms.pixiv import links as pixiv_links
    from mediagent.platforms.pornhub import links as pornhub_links
    from mediagent.platforms.reddit import links as reddit_links
    from mediagent.platforms.x import fxembed

    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return None
    if host in instagram_links.INSTAGRAM_HOSTS:
        return "instagram"
    if host in fxembed.X_HOSTS:
        return "x"
    if host in pixiv_links.PIXIV_HOSTS:
        return "pixiv"
    if host in (
        reddit_links.REDDIT_PAGE_HOSTS
        | reddit_links.REDDIT_DIRECT_IMAGE_HOSTS
        | reddit_links.REDDIT_PREVIEW_IMAGE_HOSTS
        | reddit_links.REDDIT_DIRECT_VIDEO_HOSTS
    ):
        return "reddit"
    if host in jmcomic_links.SITE_HOSTS or host in jmcomic_links.TRUSTED_COVER_HOSTS:
        return "jmcomic"
    if host in nhentai_links.NHENTAI_HOSTS:
        return "nhentai"
    if pornhub_links.is_pornhub_host(host):
        return "pornhub"
    if host in {"t.me", "telegram.me", "www.t.me"}:
        return "telegram"
    return None


def default_provider_registry(
    *,
    module_checker: Callable[[str], bool] | None = None,
) -> ProviderRegistry:
    return ProviderRegistry(BUILTIN_PROVIDERS, module_checker=module_checker)
