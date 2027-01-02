"""Small, authenticated responses for the same-origin WebUI."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.types import ASGIApp, Message, Receive, Scope, Send


MAX_JSON_BYTES = 1024 * 1024


class RequestLimit:
    """Bound incoming API bodies before the framework buffers or parses JSON."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in {"POST", "PATCH", "PUT"}:
            return await self.app(scope, receive, send)
        size = 0

        async def limited_receive() -> Message:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > MAX_JSON_BYTES:
                raise HTTPException(413, detail={"code": "request_too_large"})
            return message

        await self.app(scope, limited_receive, send)


class LibraryQuery(BaseModel):
    query: str | None = Field(default=None, max_length=512)
    asset_id: str | None = Field(default=None, max_length=256)
    media_type: str | None = Field(default=None, max_length=32)
    platform: str | None = Field(default=None, max_length=128)
    tag: str | None = Field(default=None, max_length=128)
    state: str | None = Field(default=None, max_length=24)
    include_removed: bool = False
    sort: str = Field(default="newest", max_length=24)
    limit: int = Field(default=48, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=2**63 - 1)

    def filters(self) -> dict[str, Any]:
        values = self.model_dump(exclude={"include_removed"})
        values["state"] = self.state or ("all" if self.include_removed else "active")
        return values


class WorkQuery(BaseModel, extra="forbid", strict=True):
    view: str = Field(default="works", max_length=16)
    work_id: str | None = Field(default=None, max_length=128)
    asset_id: str | None = Field(default=None, max_length=256)
    query: str = Field(default="", max_length=512)
    tag: str = Field(default="", max_length=128)
    platform: str = Field(default="", max_length=128)
    media_type: str = Field(default="", max_length=32)
    state: str = Field(default="active", max_length=24)
    sort: str = Field(default="newest", max_length=24)
    cursor: str | None = Field(default=None, max_length=2048)
    anchor_id: str | None = Field(default=None, max_length=128)
    anchor_offset: int = Field(default=0, ge=0, le=2**63 - 1)
    limit: int = Field(default=48, ge=1, le=200)


class MemberRename(BaseModel, extra="forbid", strict=True):
    entry_id: str = Field(min_length=1, max_length=256)
    expected_revision: int = Field(ge=1, le=2**63 - 1)
    name: str = Field(min_length=1, max_length=240)
    dry_run: bool = False
    expected_references: int | None = Field(default=None, ge=1, le=2**63 - 1)


class WorkTarget(BaseModel, extra="forbid", strict=True):
    work_id: str = Field(min_length=1, max_length=128)
    expected_revision: int = Field(ge=1, le=2**63 - 1)
    scope: str = Field(max_length=16)
    member_ids: list[str] = Field(default_factory=list, max_length=100)


class WorkAction(BaseModel, extra="forbid", strict=True):
    operation_id: str = Field(min_length=1, max_length=128)
    action: str = Field(max_length=16)
    targets: list[WorkTarget] = Field(default_factory=list, max_length=100)
    add_tags: list[str] = Field(default_factory=list, max_length=100)
    remove_tags: list[str] = Field(default_factory=list, max_length=100)
    undo_id: str | None = Field(default=None, max_length=128)
    dry_run: bool = False


def accepts_gzip(request: Request) -> bool:
    for item in request.headers.get("accept-encoding", "").lower().split(","):
        coding, _, weight = item.partition(";")
        if coding.strip() == "gzip":
            if not weight:
                return True
            name, _, value = weight.partition("=")
            try:
                return name.strip() == "q" and 0 < float(value) <= 1
            except ValueError:
                return False
    return False


def unchanged(request: Request, etag: str) -> bool:
    tags = request.headers.get("if-none-match", "").split(",")
    return any(t.strip().removeprefix("W/") in {"*", etag.removeprefix("W/")} for t in tags)


def representation(
    request: Request, body: bytes, compressed: bytes, etag: str, *, html: bool = False,
) -> Response:
    headers = {
        "ETag": "W/" + etag,
        "Cache-Control": "private, no-cache" if html else "private, no-store",
        "Vary": "Accept-Encoding" if html else "Accept-Encoding, Authorization, Cookie, X-API-Key",
    }
    if request.method == "GET" and unchanged(request, etag):
        return Response(status_code=304, headers=headers)
    if accepts_gzip(request) and len(compressed) < len(body):
        body = compressed
        headers["Content-Encoding"] = "gzip"
    return Response(body, headers=headers, media_type="text/html" if html else "application/json")


def public_change(data: dict[str, Any]) -> dict[str, Any]:
    """Keep file paths, transfer metadata and internal recovery plans server-side."""
    keys = ("id", "asset_id", "entry_id", "state", "changed", "result", "media_type",
            "operation_id", "tags_added", "tags_removed", "representation_count", "source_count")
    result = {key: data[key] for key in keys if key in data}
    if "metadata" in data:
        result["metadata"] = {"tags": data["metadata"].get("tags", [])}
    for key in ("asset", "entry"):
        if isinstance(data.get(key), dict):
            result[key] = public_change(data[key])
    if isinstance(data.get("entries"), list):
        result["entries"] = [public_change(entry) for entry in data["entries"] if isinstance(entry, dict)]
    return result
