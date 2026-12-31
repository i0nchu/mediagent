"""HTTP client abstraction for downloader tools."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from mediagent import __version__

STREAM_CHUNK_BYTES = 64 * 1024
USER_AGENT = f"mediagent/{__version__}"


class DownloadIntegrityError(ValueError):
    """An HTTP response cannot yield a complete file."""


def expected_download_size(
    status: int, headers: dict[str, str], *, resume_from: int = 0,
) -> int | None:
    """Accept a full response or the exact remainder of a staged download."""
    fields = {key.lower(): str(value).strip() for key, value in headers.items()}
    length = fields.get("content-length")
    if length is not None and not re.fullmatch(r"[0-9]{1,20}", length):
        raise DownloadIntegrityError("Invalid Content-Length.")
    size = int(length) if length is not None else None
    if status == 200 and "content-range" not in fields:
        return size  # A server may ignore Range and return the entire file.
    if status != 206 or resume_from <= 0:
        raise DownloadIntegrityError("Expected a complete HTTP response.")
    match = re.fullmatch(
        r"bytes ([0-9]{1,20})-([0-9]{1,20})/([0-9]{1,20})",
        fields.get("content-range", ""), re.IGNORECASE,
    )
    if not match:
        raise DownloadIntegrityError("Missing or invalid Content-Range.")
    start, end, total = map(int, match.groups())
    if start != resume_from or end < start or end + 1 != total:
        raise DownloadIntegrityError("Range does not cover the requested remainder.")
    if size is not None and size != total - start:
        raise DownloadIntegrityError("Content-Length and Content-Range disagree.")
    return total


def validate_download_size(size: int, expected: int | None) -> None:
    if size <= 0 or (expected is not None and size != expected):
        raise DownloadIntegrityError("Empty download or response body size mismatch.")


class StreamSizeLimitExceeded(ValueError):
    """Raised when a streamed download exceeds its configured byte limit."""

    def __init__(self, *, bytes_read: int, max_bytes: int, content_length: int | None = None) -> None:
        super().__init__(f"Streamed download exceeded limit ({bytes_read} > {max_bytes} bytes).")
        self.bytes_read = bytes_read
        self.max_bytes = max_bytes
        self.content_length = content_length


@dataclass(frozen=True)
class HttpResponse:
    status_code: int
    headers: dict[str, str]
    content: bytes
    url: str | None = None

    def text(self) -> str:
        return self.content.decode("utf-8")


@dataclass(frozen=True)
class StreamDownloadResult:
    status_code: int
    headers: dict[str, str]
    url: str | None
    bytes_written: int
    total_bytes: int | None
    sha256: str | None
    resumed: bool = False


class UrllibHttpClient:
    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        request = Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
        return self._open(request, timeout=timeout)

    def get_json(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        request = Request(
            url,
            headers={"User-Agent": USER_AGENT, **(headers or {})},
        )
        return self._open(request, timeout=timeout)

    def head(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        request = Request(
            url,
            method="HEAD",
            headers={"User-Agent": USER_AGENT, **(headers or {})},
        )
        return self._open_no_redirect(request, timeout=timeout, max_bytes=0)

    def get_limited(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        max_bytes: int = 1024 * 1024,
    ) -> HttpResponse:
        request = Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
        return self._open_no_redirect(request, timeout=timeout, max_bytes=max_bytes)

    def stream_to_file(
        self,
        url: str,
        destination: Path,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        max_bytes: int = 1024 * 1024 * 1024,
        resume_from: int = 0,
        chunk_size: int = STREAM_CHUNK_BYTES,
        progress_callback: Callable[[int, int | None], None] | None = None,
    ) -> StreamDownloadResult:
        """Stream a single HTTP hop to disk with bounded size and Range resume."""

        req_headers = {"User-Agent": USER_AGENT, **(headers or {})}
        can_resume = resume_from > 0 and destination.is_file() and destination.stat().st_size == resume_from
        if can_resume:
            req_headers["Range"] = f"bytes={resume_from}-"
        request = Request(url, headers=req_headers)
        opener = build_opener(_NoRedirectHandler)
        try:
            response = opener.open(request, timeout=timeout)
        except HTTPError as exc:
            try:
                return StreamDownloadResult(
                    status_code=exc.code,
                    headers=dict(exc.headers.items()),
                    url=exc.url,
                    bytes_written=0,
                    total_bytes=None,
                    sha256=None,
                    resumed=False,
                )
            finally:
                exc.close()

        with response:
            status = int(response.status)
            resp_headers = dict(response.headers.items())
            if not 200 <= status < 300:
                return StreamDownloadResult(
                    status_code=status,
                    headers=resp_headers,
                    url=response.url,
                    bytes_written=0,
                    total_bytes=None,
                    sha256=None,
                    resumed=False,
                )

            resumed = can_resume and status == 206
            total_bytes = expected_download_size(
                status, resp_headers, resume_from=resume_from if can_resume else 0,
            )
            if total_bytes is not None and total_bytes > max_bytes:
                raise StreamSizeLimitExceeded(
                    bytes_read=resume_from if resumed else 0,
                    max_bytes=max_bytes,
                    content_length=total_bytes,
                )

            destination.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            bytes_written = 0
            if resumed:
                with destination.open("rb") as existing:
                    while True:
                        block = existing.read(chunk_size)
                        if not block:
                            break
                        digest.update(block)
                        bytes_written += len(block)
                mode = "ab"
            else:
                mode = "wb"

            with destination.open(mode) as handle:
                while True:
                    chunk = response.read(max(1, chunk_size))
                    if not chunk:
                        break
                    bytes_written += len(chunk)
                    if bytes_written > max_bytes:
                        raise StreamSizeLimitExceeded(
                            bytes_read=bytes_written,
                            max_bytes=max_bytes,
                            content_length=total_bytes,
                        )
                    handle.write(chunk)
                    digest.update(chunk)
                    if progress_callback is not None:
                        progress_callback(bytes_written, total_bytes)

            validate_download_size(bytes_written, total_bytes)
            return StreamDownloadResult(
                status_code=status,
                headers=resp_headers,
                url=response.url,
                bytes_written=bytes_written,
                total_bytes=total_bytes,
                sha256=digest.hexdigest(),
                resumed=resumed,
            )

    def post_form(
        self,
        url: str,
        data: dict[str, str],
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        encoded = urlencode(data).encode("utf-8")
        request = Request(
            url,
            data=encoded,
            method="POST",
            headers={
                "User-Agent": USER_AGENT,
                "Content-Type": "application/x-www-form-urlencoded",
                **(headers or {}),
            },
        )
        return self._open(request, timeout=timeout)

    def _open(self, request: Request, *, timeout: float) -> HttpResponse:
        try:
            with urlopen(request, timeout=timeout) as response:
                return HttpResponse(
                    status_code=response.status,
                    headers=dict(response.headers.items()),
                    content=response.read(),
                    url=response.url,
                )
        except HTTPError as exc:
            with exc:
                return HttpResponse(
                    status_code=exc.code,
                    headers=dict(exc.headers.items()),
                    content=exc.read(),
                    url=exc.url,
                )

    def _open_no_redirect(
        self,
        request: Request,
        *,
        timeout: float,
        max_bytes: int,
    ) -> HttpResponse:
        opener = build_opener(_NoRedirectHandler)
        try:
            with opener.open(request, timeout=timeout) as response:
                return HttpResponse(
                    status_code=response.status,
                    headers=dict(response.headers.items()),
                    content=response.read(max_bytes) if max_bytes > 0 else b"",
                    url=response.url,
                )
        except HTTPError as exc:
            with exc:
                return HttpResponse(
                    status_code=exc.code,
                    headers=dict(exc.headers.items()),
                    content=exc.read(max_bytes) if max_bytes > 0 else b"",
                    url=exc.url,
                )


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None
