"""Optional API token and revocable single-process WebUI sessions."""

from __future__ import annotations

import hmac
import ipaddress
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from threading import Lock
from urllib.parse import urlparse

from fastapi import Request

API_TOKEN_ENV = "MEDIAGENT_API_TOKEN"
SESSION_COOKIE_NAME = "mediagent_session"
SESSION_MAX_AGE_SECONDS = 12 * 60 * 60
MAX_SESSIONS = 64
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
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
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return True
    try:
        parsed = urlparse(source)
        return parsed.scheme == request.url.scheme and parsed.netloc.lower() == expected_host
    except ValueError:
        return False


@dataclass(frozen=True)
class AuthConfig:
    """One server's API token and bounded, expiring browser sessions."""

    token: str | None = field(repr=False)
    _sessions: dict[str, float] = field(default_factory=dict, repr=False, compare=False, init=False)
    _lock: Lock = field(default_factory=Lock, repr=False, compare=False, init=False)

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
        cookie = secrets.token_urlsafe(32)
        with self._lock:
            now = time.monotonic()
            # Expiration order matches insertion order. Logins never extend
            # earlier sessions, even if a client has copied an old cookie.
            while self._sessions:
                oldest = next(iter(self._sessions))
                if len(self._sessions) < MAX_SESSIONS and self._sessions[oldest] > now:
                    break
                del self._sessions[oldest]
            self._sessions[cookie] = now + SESSION_MAX_AGE_SECONDS
        return cookie

    def verify_token(self, candidate: str | None) -> bool:
        if not self.token or not candidate:
            return False
        return hmac.compare_digest(candidate.strip().encode("utf-8"), self.token.encode("utf-8"))

    def verify_session_cookie(self, candidate: str | None) -> bool:
        if not self.token or not candidate:
            return False
        with self._lock:
            expiry = self._sessions.get(candidate)
            if expiry is None:
                return False
            if expiry > time.monotonic():
                return True
            del self._sessions[candidate]
            return False

    def revoke_session(self, candidate: str | None) -> None:
        if candidate:
            with self._lock:
                self._sessions.pop(candidate, None)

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
