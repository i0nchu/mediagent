"""Optional API token and stateless session-cookie authentication for the WebUI."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlparse

from fastapi import Request

API_TOKEN_ENV = "MEDIAGENT_API_TOKEN"
SESSION_COOKIE_NAME = "mediagent_session"
_SESSION_MSG = b"mediagent-session-v1"
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; "
        "img-src 'self' data: blob:; "
        "media-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'"
    ),
}


def is_non_loopback_host(host: str) -> bool:
    """Return True if *host* binds outside loopback interfaces."""

    cleaned = host.strip().lower().strip("[]")
    if cleaned in {"", "localhost"}:
        return False
    try:
        return not ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return True


def is_public_path(path: str, method: str) -> bool:
    """Return True for routes that must stay reachable without a session."""

    if path == "/" and method in {"GET", "HEAD"}:
        return True
    if path == "/api/health" and method in {"GET", "HEAD"}:
        return True
    if path == "/api/auth/session" and method in {"POST", "DELETE"}:
        return True
    return False


def is_same_origin_safe(request: Request) -> bool:
    """Guard cookie-authenticated state-changing requests against cross-site CSRF."""

    if request.method.upper() not in _UNSAFE_METHODS:
        return True
    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site == "cross-site":
        return False
    expected_host = (request.headers.get("host") or request.url.netloc or "").strip().lower()
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        parsed_origin = urlparse(origin)
        if not parsed_origin.netloc or parsed_origin.netloc.lower() != expected_host:
            return False
        return True
    referer = (request.headers.get("referer") or "").strip()
    if referer:
        parsed_ref = urlparse(referer)
        if parsed_ref.netloc and parsed_ref.netloc.lower() != expected_host:
            return False
    return True


@dataclass(frozen=True)
class AuthConfig:
    """Immutable auth policy derived from environment."""

    token: str | None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None) -> "AuthConfig":
        raw = str((env or {}).get(API_TOKEN_ENV) or "").strip()
        return cls(token=raw or None)

    @property
    def enabled(self) -> bool:
        return self.token is not None

    def session_cookie_value(self) -> str:
        if not self.token:
            return ""
        return hmac.new(
            self.token.encode("utf-8"),
            _SESSION_MSG,
            hashlib.sha256,
        ).hexdigest()

    def verify_token(self, candidate: str | None) -> bool:
        if not self.token or not candidate:
            return False
        return hmac.compare_digest(candidate.strip().encode("utf-8"), self.token.encode("utf-8"))

    def verify_session_cookie(self, candidate: str | None) -> bool:
        if not self.token or not candidate:
            return False
        expected = self.session_cookie_value()
        return hmac.compare_digest(candidate.strip().encode("utf-8"), expected.encode("utf-8"))

    def authenticate_request(self, request: Request) -> str | None:
        """Return auth mechanism ('bearer' | 'header' | 'cookie') or None."""

        if not self.enabled:
            return "disabled"
        auth_header = (request.headers.get("authorization") or "").strip()
        if auth_header.lower().startswith("bearer "):
            if self.verify_token(auth_header[7:]):
                return "bearer"
            return None
        api_key = request.headers.get("x-api-key")
        if api_key is not None:
            return "header" if self.verify_token(api_key) else None
        cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
        if cookie_val is not None and self.verify_session_cookie(cookie_val):
            return "cookie"
        return None
