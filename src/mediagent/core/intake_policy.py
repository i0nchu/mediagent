"""Unified media intake classification, download policy, and failure taxonomy."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse


MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024

MIN_CONFIGURED_MEDIA_BYTES = 1 * MIB
MAX_CONFIGURED_MEDIA_BYTES = 64 * GIB

DEFAULT_MAX_VIDEO_BYTES = 16 * GIB
DEFAULT_MAX_IMAGE_BYTES = 1 * GIB
DEFAULT_MAX_AUDIO_BYTES = 1 * GIB
DEFAULT_MAX_DOCUMENT_BYTES = 2 * GIB
DEFAULT_MAX_MEDIA_BYTES = 1 * GIB

ENV_MAX_VIDEO_BYTES = "MEDIAGENT_MAX_VIDEO_BYTES"
ENV_MAX_IMAGE_BYTES = "MEDIAGENT_MAX_IMAGE_BYTES"
ENV_MAX_AUDIO_BYTES = "MEDIAGENT_MAX_AUDIO_BYTES"
ENV_MAX_DOCUMENT_BYTES = "MEDIAGENT_MAX_DOCUMENT_BYTES"
ENV_MAX_MEDIA_BYTES = "MEDIAGENT_MAX_MEDIA_BYTES"

DECORATIVE_URL_MARKERS = (
    "apple-touch-icon",
    "favicon",
    "/avatar",
    "avatar_",
    "profile_images",
    "/rweb/ssr/default/",
    "sprite",
    "emoji",
)
THUMBNAIL_URL_MARKERS = (
    "/thumbnail",
    "/thumbnails/",
    "thumbnail_",
    "_thumb.",
    "/thumb/",
    "preview_image",
)


class MediaRole(StrEnum):
    PRIMARY = "primary"
    NATIVE_ATTACHMENT = "native_attachment"
    LINK_PREVIEW = "link_preview"
    THUMBNAIL = "thumbnail"
    DECORATIVE = "decorative"


INGESTIBLE_MEDIA_ROLES = frozenset({MediaRole.PRIMARY, MediaRole.NATIVE_ATTACHMENT})


class FailureKind(StrEnum):
    TRANSIENT_NETWORK = "transient_network"
    AUTH_REQUIRED = "auth_required"
    UNSUPPORTED_MEDIA = "unsupported_media"
    POLICY_LIMIT = "policy_limit"
    VALIDATION = "validation"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class FailureClassification:
    kind: FailureKind
    retryable: bool
    user_action_required: bool = False


class DownloadPolicyError(ValueError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


def normalize_media_type(media_type: str | None, *, mime_type: str | None = None) -> str:
    raw = (media_type or "").strip().lower()
    if raw in {"video", "mp4", "webm", "mov"}:
        return "video"
    if raw in {"photo", "image", "img", "gif", "ugoira"}:
        return "image"
    if raw in {"audio", "voice", "music"}:
        return "audio"
    if raw in {"document", "file", "archive", "comic", "pdf"}:
        return "document"
    mime = (mime_type or "").split(";", 1)[0].strip().lower()
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("audio/"):
        return "audio"
    if mime:
        return "document"
    return "default"


def is_ingestible_role(role: MediaRole | str | None) -> bool:
    if role is None:
        return True
    try:
        parsed = role if isinstance(role, MediaRole) else MediaRole(str(role).strip().lower())
    except ValueError:
        return False
    return parsed in INGESTIBLE_MEDIA_ROLES


def classify_media_role(
    url: str | None = None,
    *,
    explicit_role: MediaRole | str | None = None,
    source_hint: str | None = None,
) -> MediaRole:
    """Classify a media candidate into an intake role.

    Explicit roles always take precedence; otherwise URL and source hints are
    inspected to filter out webpage previews, thumbnails, and decorative icons.
    """

    if explicit_role is not None:
        if isinstance(explicit_role, MediaRole):
            return explicit_role
        normalized = str(explicit_role).strip().lower()
        for member in MediaRole:
            if member.value == normalized:
                return member

    hint = (source_hint or "").strip().lower()
    if hint in {"web_preview", "webpage_preview", "link_preview", "message_media_webpage"}:
        return MediaRole.LINK_PREVIEW
    if hint in {"native", "native_attachment", "telegram_native"}:
        return MediaRole.NATIVE_ATTACHMENT
    if hint in {"thumbnail", "poster", "preview"}:
        return MediaRole.THUMBNAIL
    if hint in {"icon", "favicon", "avatar", "decorative"}:
        return MediaRole.DECORATIVE

    if url:
        parsed = urlparse(url)
        lowered = f"{parsed.path}?{parsed.query}".lower()
        if any(marker in lowered for marker in DECORATIVE_URL_MARKERS):
            return MediaRole.DECORATIVE
        if any(marker in lowered for marker in THUMBNAIL_URL_MARKERS):
            return MediaRole.THUMBNAIL

    return MediaRole.PRIMARY


def select_ingestible_candidates(
    candidates: Sequence[Mapping[str, Any]],
    *,
    expected_media_type: str | None = None,
) -> list[dict[str, Any]]:
    """Return only candidates with ingestible roles, annotated with `media_role`.

    Never promotes a link preview, thumbnail, or decorative image to satisfy an
    intended video/media download.
    """

    selected: list[dict[str, Any]] = []
    expected = normalize_media_type(expected_media_type) if expected_media_type else None
    for candidate in candidates:
        url = str(candidate.get("url") or candidate.get("resolved_media_url") or "") or None
        role = classify_media_role(
            url,
            explicit_role=candidate.get("media_role"),
            source_hint=candidate.get("source_hint"),
        )
        if not is_ingestible_role(role):
            continue
        if expected == "video":
            cand_type = normalize_media_type(candidate.get("media_type"), mime_type=candidate.get("mime_type"))
            if cand_type == "image" and role != MediaRole.NATIVE_ATTACHMENT:
                continue
        enriched = dict(candidate)
        enriched["media_role"] = role.value
        selected.append(enriched)
    return selected


def _parse_env_byte_limit(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    text = str(raw).strip()
    if not text.isascii() or not text.isdigit():
        raise DownloadPolicyError(
            "download_policy_limit_invalid",
            f"{key} must be an integer between 1 MiB and 64 GiB.",
            details={"env_key": key, "retryable": False},
        )
    limit = int(text)
    if not MIN_CONFIGURED_MEDIA_BYTES <= limit <= MAX_CONFIGURED_MEDIA_BYTES:
        raise DownloadPolicyError(
            "download_policy_limit_invalid",
            f"{key} must be between {MIN_CONFIGURED_MEDIA_BYTES} and {MAX_CONFIGURED_MEDIA_BYTES} bytes.",
            details={"env_key": key, "limit": limit, "retryable": False},
        )
    return limit


@dataclass(frozen=True)
class DownloadPolicy:
    """Centralized media-type download limits with optional explicit overrides."""

    video_max_bytes: int = DEFAULT_MAX_VIDEO_BYTES
    image_max_bytes: int = DEFAULT_MAX_IMAGE_BYTES
    audio_max_bytes: int = DEFAULT_MAX_AUDIO_BYTES
    document_max_bytes: int = DEFAULT_MAX_DOCUMENT_BYTES
    default_max_bytes: int = DEFAULT_MAX_MEDIA_BYTES
    explicit_max_bytes: int | None = None
    provider_overrides: Mapping[str, Mapping[str, int]] = field(default_factory=dict)

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        explicit_max_media_bytes: int | None = None,
        provider_overrides: Mapping[str, Mapping[str, int]] | None = None,
    ) -> "DownloadPolicy":
        source = env or {}
        explicit = None
        if explicit_max_media_bytes is not None:
            explicit = max(1, int(explicit_max_media_bytes))
        return cls(
            video_max_bytes=_parse_env_byte_limit(source, ENV_MAX_VIDEO_BYTES, DEFAULT_MAX_VIDEO_BYTES),
            image_max_bytes=_parse_env_byte_limit(source, ENV_MAX_IMAGE_BYTES, DEFAULT_MAX_IMAGE_BYTES),
            audio_max_bytes=_parse_env_byte_limit(source, ENV_MAX_AUDIO_BYTES, DEFAULT_MAX_AUDIO_BYTES),
            document_max_bytes=_parse_env_byte_limit(source, ENV_MAX_DOCUMENT_BYTES, DEFAULT_MAX_DOCUMENT_BYTES),
            default_max_bytes=_parse_env_byte_limit(source, ENV_MAX_MEDIA_BYTES, DEFAULT_MAX_MEDIA_BYTES),
            explicit_max_bytes=explicit,
            provider_overrides=dict(provider_overrides or {}),
        )

    def limit_for(
        self,
        media_type: str | None = None,
        *,
        mime_type: str | None = None,
        provider: str | None = None,
    ) -> int:
        if self.explicit_max_bytes is not None:
            return self.explicit_max_bytes
        kind = normalize_media_type(media_type, mime_type=mime_type)
        if provider:
            overrides = self.provider_overrides.get(provider.strip().lower())
            if overrides:
                if kind in overrides:
                    return int(overrides[kind])
                if "default" in overrides:
                    return int(overrides["default"])
        if kind == "video":
            return self.video_max_bytes
        if kind == "image":
            return self.image_max_bytes
        if kind == "audio":
            return self.audio_max_bytes
        if kind == "document":
            return self.document_max_bytes
        return self.default_max_bytes


_AUTH_CODES = frozenset({
    "requires_auth",
    "auth_required",
    "login_required",
    "x_post_requires_auth",
    "instagram_requires_auth",
    "pixiv_requires_auth",
    "unauthorized",
    "forbidden",
})
_POLICY_CODES = frozenset({
    "too_large",
    "pornhub_media_too_large",
    "unsafe_url",
    "unsafe_path",
    "non_ingestible_role",
    "download_policy_limit_invalid",
    "pornhub_size_limit_invalid",
})
_UNSUPPORTED_CODES = frozenset({
    "unsupported_media_type",
    "unsupported_domain",
    "no_media",
    "x_post_unavailable",
    "not_found",
})
_VALIDATION_CODES = frozenset({
    "target_exists",
    "missing_db_path",
    "invalid_url",
    "download_validation_failed",
    "download_transform_failed",
})
_TRANSIENT_CODES = frozenset({
    "download_failed",
    "timeout",
    "rate_limited",
    "network_error",
    "upstream_unavailable",
    "stream_interrupted",
})


def classify_failure(
    code: str | None,
    *,
    category: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> FailureClassification:
    """Classify an intake/download failure consistently across providers."""

    normalized_code = (code or "").strip().lower()
    normalized_cat = (category or "").strip().lower()
    meta = details or {}

    if normalized_code in _AUTH_CODES or normalized_cat == "auth":
        return FailureClassification(FailureKind.AUTH_REQUIRED, retryable=False, user_action_required=True)
    if normalized_code in _POLICY_CODES:
        return FailureClassification(FailureKind.POLICY_LIMIT, retryable=False, user_action_required=True)
    if normalized_code in _UNSUPPORTED_CODES:
        return FailureClassification(FailureKind.UNSUPPORTED_MEDIA, retryable=False, user_action_required=False)
    if normalized_code in _VALIDATION_CODES or normalized_cat == "validation":
        return FailureClassification(FailureKind.VALIDATION, retryable=False, user_action_required=True)
    if normalized_code in _TRANSIENT_CODES or normalized_cat == "network":
        explicit_retry = meta.get("retryable")
        retryable = bool(explicit_retry) if explicit_retry is not None else True
        return FailureClassification(FailureKind.TRANSIENT_NETWORK, retryable=retryable, user_action_required=not retryable)

    explicit_retry = meta.get("retryable")
    if explicit_retry is not None:
        return FailureClassification(
            FailureKind.UNKNOWN,
            retryable=bool(explicit_retry),
            user_action_required=not bool(explicit_retry),
        )
    return FailureClassification(FailureKind.UNKNOWN, retryable=False, user_action_required=True)


def is_retryable_failure(
    code: str | None,
    *,
    category: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> bool:
    return classify_failure(code, category=category, details=details).retryable
