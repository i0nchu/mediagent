"""Safe asset preview, thumbnail caching, filtering, and Range streaming."""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
import mimetypes
import os
import re
import sqlite3
import stat
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any

from mediagent.core import assets, db, intake_jobs, thumbnails
from mediagent.core.filesystem import PathSafetyError, lexical_path, require_safe_path
from mediagent.core.tag_values import canonicalize_tags, tag_key

if TYPE_CHECKING:
    from starlette.responses import Response

NATIVE_VIDEO_MIME = frozenset({"video/mp4", "video/webm", "video/ogg"})
NATIVE_AUDIO_MIME = frozenset({"audio/mpeg", "audio/mp4", "audio/ogg", "audio/wav", "audio/webm", "audio/flac"})
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp", "image/avif"})
INLINE_TYPES = IMAGE_TYPES | NATIVE_VIDEO_MIME | NATIVE_AUDIO_MIME
STREAM_CHUNK_SIZE = 256 * 1024


class AssetMediaError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _is_within_root(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def _normalize_media_type(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    if value in {"photo", "image"} or value.startswith("image/"):
        return "image"
    if value == "video" or value.startswith("video/"):
        return "video"
    if value == "comic":
        return "comic"
    if value == "audio" or value.startswith("audio/"):
        return "audio"
    return "other"


def _guess_mime(path: Path, recorded: str | None) -> str:
    if recorded and "/" in recorded:
        return recorded
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _extract_source_url(metadata_json: str | None) -> str | None:
    if not metadata_json:
        return None
    try:
        data = json.loads(metadata_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    for key in ("source_url", "canonical_url", "post_url", "url"):
        val = data.get(key)
        if isinstance(val, str) and val.startswith(("http://", "https://")):
            return val
    return None


def _original_name(metadata_json: str | None) -> str | None:
    """Expose a local filename only, never an original directory or a path."""

    try:
        metadata = json.loads(metadata_json or "{}")
    except (TypeError, ValueError):
        return None
    local = metadata.get("local") if isinstance(metadata, dict) else None
    name = local.get("original_name") if isinstance(local, dict) else None
    if not isinstance(name, str) or name.strip() in {"", ".", ".."}:
        return None
    if any(char in "/\\:" or ord(char) < 32 or ord(char) == 127 for char in name):
        return None
    return name


def _asset_primary_entry(
    connection: sqlite3.Connection,
    asset_id: str,
    *,
    entry_id: str | None = None,
    only_active: bool = False,
) -> sqlite3.Row | None:
    clauses = ["ar.asset_id = ?"]
    params: list[Any] = [asset_id]
    if entry_id:
        clauses.append("le.id = ?")
        params.append(entry_id)
    if only_active:
        clauses.append("ar.active = 1 AND le.state = 'active'")
    where_sql = " AND ".join(clauses)
    connection.create_function("original_name", 1, _original_name, deterministic=True)
    return connection.execute(
        f"""
        SELECT le.id, le.local_path, le.library_relative_path,
               le.display_name_override, le.state AS entry_state,
               le.created_at AS entry_created_at,
               ar.representation_role,
               MIN(CASE WHEN mi.platform = 'local' THEN original_name(mi.metadata_json) END) AS original_name,
               COALESCE(mf.mime_type, cb.mime_type) AS mime_type,
               COALESCE(mf.size_bytes, cb.size_bytes) AS size_bytes
        FROM asset_representations ar
        JOIN library_entries le ON le.id = ar.library_entry_id
        LEFT JOIN content_blobs cb ON cb.id = le.content_blob_id
        LEFT JOIN media_files mf ON mf.library_entry_id = le.id
        LEFT JOIN media_items mi ON mi.id = mf.media_item_id
        WHERE {where_sql}
        GROUP BY le.id
        ORDER BY CASE WHEN le.state = 'active' THEN 0 ELSE 1 END,
                 ar.active DESC,
                 CASE ar.representation_role
                     WHEN 'comic_archive' THEN 0
                     WHEN 'primary' THEN 1
                     ELSE 2
                 END,
                 le.created_at ASC,
                 le.id ASC LIMIT 1
        """,
        params,
    ).fetchone()


def _resolve_entry_candidate(entry: sqlite3.Row, resolved_root: Path) -> Path:
    raw_local = entry["local_path"]
    raw_rel = entry["library_relative_path"]
    candidates: list[Path] = []
    if raw_local:
        candidates.append(Path(str(raw_local)))
    if raw_rel:
        rel_candidate = resolved_root / str(raw_rel)
        if rel_candidate not in candidates:
            candidates.append(rel_candidate)

    escaped = False
    for candidate in candidates:
        # Reject absolute paths outside the library before touching the filesystem.
        # A moved library may still have a valid relative path.
        candidate = lexical_path(candidate)
        if not _is_within_root(candidate, resolved_root):
            escaped = True
            continue
        try:
            require_safe_path(candidate, resolved_root, allow_missing=True)
            resolved = candidate.resolve(strict=True)
        except FileNotFoundError:
            continue
        except PathSafetyError:
            raise AssetMediaError("unsafe_path", "Invalid asset path.", status_code=403) from None
        if _is_within_root(resolved, resolved_root) and resolved.is_file():
            return resolved

    if escaped:
        raise AssetMediaError("unsafe_path", "Asset file lies outside configured library root.", status_code=403)
    raise AssetMediaError("asset_file_missing", "Managed file does not exist on disk.", status_code=404)


def resolve_safe_asset_file(
    db_path: Path,
    library_dir: Path,
    asset_id: str,
    *,
    entry_id: str | None = None,
    require_active: bool = True,
) -> dict[str, Any]:
    """Resolve an asset's file strictly inside library_dir without symlink escape."""

    resolved_root = library_dir.resolve()
    with db.connect(db_path) as connection:
        canonical_id = assets.resolve_asset_id(connection, asset_id)
        if canonical_id is None:
            raise AssetMediaError("asset_not_found", "Asset not found.", status_code=404)
        asset_row = connection.execute(
            "SELECT id, media_type, state FROM assets WHERE id = ?",
            (canonical_id,),
        ).fetchone()
        if asset_row is None:
            raise AssetMediaError("asset_not_found", "Asset not found.", status_code=404)
        if require_active and str(asset_row["state"]) != "active":
            raise AssetMediaError("asset_not_active", "Asset is not active.", status_code=404)
        entry = _asset_primary_entry(connection, canonical_id, entry_id=entry_id, only_active=require_active)

    if entry is None:
        raise AssetMediaError("asset_file_missing", "No library file recorded for asset.", status_code=404)
    if require_active and str(entry["entry_state"] or "") != "active":
        raise AssetMediaError("asset_not_active", "Asset entry is not active.", status_code=404)

    resolved_file = _resolve_entry_candidate(entry, resolved_root)

    stat = resolved_file.stat()
    mime_type = _guess_mime(resolved_file, entry["mime_type"])
    asset_norm_type = _normalize_media_type(str(asset_row["media_type"]))
    media_type = (
        "comic"
        if asset_norm_type == "comic"
        else (_normalize_media_type(mime_type) if _normalize_media_type(mime_type) != "other" else asset_norm_type)
    )
    filename = str(entry["display_name_override"] or entry["original_name"] or resolved_file.name)
    return {
        "asset_id": canonical_id,
        "entry_id": str(entry["id"]),
        "media_type": media_type,
        "state": str(asset_row["state"]),
        "path": resolved_file,
        "filename": filename,
        "mime_type": mime_type,
        "size_bytes": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "ctime_ns": int(stat.st_ctime_ns),
        "inode": int(stat.st_ino),
    }


def _atomic_write_bytes(out_path: Path, data: bytes) -> None:
    """Write *data* atomically to *out_path* via a sibling temporary file."""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".preview-", suffix=".tmp", dir=str(out_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_path, out_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


_CACHE_NAME = re.compile(
    r"(?P<asset>asset_[A-Za-z0-9_-]+?)(?:_v2_(?P<slot>[a-f0-9]{16}))?"
    r"_[a-f0-9]{16}\.(?:webp|png|jpe?g|gif|bmp|avif)$"
)
_MAX_CACHE_AGE = 14 * 24 * 3600
_MAX_PENDING = 128


def _slot(entry_id: str) -> str:
    return hashlib.sha256(entry_id.encode()).hexdigest()[:16]


def _cache_name(info: dict[str, Any]) -> str:
    asset = info["asset_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", asset):
        raise AssetMediaError("invalid_asset_id", "Invalid cache key.", status_code=400)
    identity = tuple(info[key] for key in ("media_type", "mtime_ns", "ctime_ns", "inode", "size_bytes"))
    version = hashlib.sha256(repr(identity).encode()).hexdigest()[:16]
    return f"{asset}_v2_{_slot(info['entry_id'])}_{version}.webp"


class _ThumbnailBudget:
    """One startup census, then constant-space admission shared by decoder threads."""

    def __init__(self, cache_mib: int):
        self.limit = max(0, cache_mib) * 1024 * 1024
        self._remaining = 0
        self._lock = threading.Lock()

    def set_usage(self, used: int | None) -> None:
        with self._lock:
            self._remaining = 0 if used is None else max(0, self.limit - used)

    def store(self, path: Path, data: bytes) -> None:
        # Never delay responses on the census, or admit a write on a partial count.
        with self._lock:
            if len(data) > self._remaining:
                return
            self._remaining -= len(data)
        try:
            _atomic_write_bytes(path, data)
        except OSError:
            # A full or read-only cache must not take the gallery offline.
            with self._lock:
                self._remaining += len(data)


def cleanup_thumbnail_cache(
    db_path: Path,
    library_dir: Path,
    data_dir: Path,
    *,
    grace_seconds: float = 60.0,
    stop: threading.Event | None = None,
    _budget: _ThumbnailBudget | None = None,
) -> dict[str, int]:
    """Sweep only existing cache entries, without opening or statting media."""
    stats = {"scanned": 0, "removed": 0, "kept": 0}
    directory = data_dir / "thumbnails"
    try:
        require_safe_path(directory, data_dir, allow_missing=True)
        if not stat.S_ISDIR(directory.lstat().st_mode):
            return stats
    except FileNotFoundError:
        if _budget is not None:
            _budget.set_usage(0)
        return stats
    except PathSafetyError:
        return stats
    now = time.time()
    used = 0
    complete = True
    with os.scandir(directory) as files, db.connect(db_path) as connection:
        for batch in itertools.batched(files, 128):
            if stop is not None and stop.is_set():
                complete = False
                break
            pending = []
            for file in batch:
                match = _CACHE_NAME.fullmatch(file.name)
                if not match:
                    continue
                path = Path(file.path)
                try:
                    metadata = path.lstat()
                except FileNotFoundError:
                    continue
                except OSError:
                    complete = False
                    continue
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                    continue
                stats["scanned"] += 1
                age = now - metadata.st_mtime
                if age >= grace_seconds:
                    pending.append((path, match["asset"], match["slot"], age, metadata))
                else:
                    used += metadata.st_size
            if not pending:
                continue
            ids = {asset for _, asset, _, _, _ in pending}
            active = {
                (row["asset_id"], _slot(row["library_entry_id"]))
                for row in connection.execute(
                    f"""
                    SELECT ar.asset_id, ar.library_entry_id
                    FROM asset_representations ar
                    JOIN assets a ON a.id = ar.asset_id
                    JOIN library_entries le ON le.id = ar.library_entry_id
                    WHERE ar.asset_id IN ({','.join('?' for _ in ids)})
                      AND a.state = 'active' AND ar.active = 1 AND le.state = 'active'
                    """,
                    tuple(ids),
                )
            }
            for path, asset, slot, age, metadata in pending:
                used += metadata.st_size
                over_limit = _budget is not None and used > _budget.limit
                if not over_limit and (asset, slot) in active and age < _MAX_CACHE_AGE:
                    continue
                try:
                    require_safe_path(path, data_dir, allow_missing=False)
                    current = path.lstat()
                    if (
                        not os.path.samestat(metadata, current)
                        or current.st_nlink != 1
                        or current.st_mtime_ns != metadata.st_mtime_ns
                        or current.st_size != metadata.st_size
                    ):
                        complete = False
                        continue
                    path.unlink()
                    stats["removed"] += 1
                    used -= metadata.st_size
                except (OSError, PathSafetyError):
                    continue
    if _budget is not None and complete:
        _budget.set_usage(used)
    stats["kept"] = stats["scanned"] - stats["removed"]
    return stats


def _read_cached(path: Path, data_dir: Path) -> bytes | None:
    try:
        require_safe_path(path, data_dir, allow_missing=True)
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise PathSafetyError("Unsafe cache file.")
        if metadata.st_size > thumbnails.MAX_THUMBNAIL_BYTES:
            return None
        with path.open("rb") as stream:
            if not os.path.samestat(metadata, os.fstat(stream.fileno())):
                raise PathSafetyError("Cache file changed.")
            data = stream.read(thumbnails.MAX_THUMBNAIL_BYTES + 1)
        return data if thumbnails.valid(data) else None
    except FileNotFoundError:
        return None
    except PathSafetyError:
        raise AssetMediaError("unsafe_cache", "Invalid thumbnail path.", status_code=403) from None


def _lookup_thumbnail(
    db_path: Path, library_dir: Path, data_dir: Path, asset_id: str, entry_id: str | None,
) -> tuple[dict[str, Any], Path, bytes | None]:
    info = resolve_safe_asset_file(db_path, library_dir, asset_id, entry_id=entry_id)
    if info["media_type"] not in {"image", "video", "comic"}:
        raise AssetMediaError("thumbnail_unsupported", "Unsupported thumbnail type.", status_code=404)
    path = data_dir / "thumbnails" / _cache_name(info)
    return info, path, _read_cached(path, data_dir)


def _render_thumbnail(
    db_path: Path, library_dir: Path, data_dir: Path, info: dict[str, Any], path: Path,
    budget: _ThumbnailBudget | None = None,
) -> bytes:
    try:
        # The decoder may have been queued while the file was moved.
        require_safe_path(info["path"], library_dir.resolve(), allow_missing=False)
        data = thumbnails.render(info["path"], info["media_type"], info["size_bytes"])
    except (PathSafetyError, thumbnails.ThumbnailUnavailable):
        raise AssetMediaError("thumbnail_unavailable", "No thumbnail available.", status_code=404) from None
    # A remove, purge or replacement can race a long video decode.
    current = resolve_safe_asset_file(db_path, library_dir, info["asset_id"], entry_id=info["entry_id"])
    if _cache_name(current) != path.name:
        raise AssetMediaError("asset_changed", "Media changed during rendering.", status_code=409)
    try:
        require_safe_path(path, data_dir, allow_missing=True)
    except PathSafetyError:
        raise AssetMediaError("unsafe_cache", "Invalid thumbnail path.", status_code=403) from None
    if budget is None:
        _atomic_write_bytes(path, data)
    else:
        budget.store(path, data)
    return data


def get_or_create_thumbnail(
    db_path: Path,
    library_dir: Path,
    data_dir: Path,
    asset_id: str,
    *,
    entry_id: str | None = None,
) -> tuple[Path, str]:
    """Synchronous equivalent for callers outside the HTTP service."""
    info, path, cached = _lookup_thumbnail(db_path, library_dir, data_dir, asset_id, entry_id)
    if cached is None:
        _render_thumbnail(db_path, library_dir, data_dir, info, path)
    return path, "image/webp"


def thumbnail_limits(env: Mapping[str, str]) -> tuple[bool | None, int]:
    """Validate before opening a database or starting a worker."""
    profile = env.get("MEDIAGENT_RESOURCE_MODE", "auto").strip().lower()
    modes = {"auto": None, "low": True, "standard": False}
    if profile not in modes:
        raise ValueError("MEDIAGENT_RESOURCE_MODE must be auto, low or standard.")
    size = env.get("MEDIAGENT_THUMBNAIL_CACHE_MIB", "256").strip()
    if not size.isascii() or not size.isdecimal() or len(size) > 10:
        raise ValueError("MEDIAGENT_THUMBNAIL_CACHE_MIB must be a nonnegative integer of up to ten digits.")
    return modes[profile], int(size)


class ThumbnailService:
    """One in-flight task per thumbnail. Cached requests never wait for ffmpeg."""

    def __init__(
        self, db_path: Path, library_dir: Path, data_dir: Path, *,
        low_power: bool | None = None, cache_mib: int = 256,
    ):
        self._roots = (db_path, library_dir, data_dir)
        if low_power is None:
            low_power = (os.cpu_count() or 1) <= 2
        self._lookups = asyncio.Semaphore(6)
        self._videos = asyncio.Semaphore(1)
        self._images = self._videos if low_power else asyncio.Semaphore(2)
        self._budget = _ThumbnailBudget(cache_mib)
        self._pending: dict[tuple[str, str | None], asyncio.Task[bytes]] = {}
        self._cleanup: asyncio.Task | None = None
        self._closing = threading.Event()

    def start(self) -> None:
        if self._cleanup is not None and not self._closing.is_set():
            return
        self._closing.clear()
        self._budget.set_usage(None)
        self._cleanup = asyncio.create_task(self._sweep())

    async def _sweep(self) -> None:
        try:
            await asyncio.to_thread(cleanup_thumbnail_cache, *self._roots, stop=self._closing, _budget=self._budget)
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).warning("Thumbnail cleanup unavailable.")

    async def close(self) -> None:
        self._closing.set()
        if self._cleanup:
            await self._cleanup
        if self._pending:
            await asyncio.gather(*self._pending.values(), return_exceptions=True)

    def _require_running(self) -> None:
        if self._closing.is_set():
            raise AssetMediaError("thumbnail_busy", "Thumbnail service stopping.", status_code=503)

    async def _load(self, asset_id: str, entry_id: str | None) -> bytes:
        try:
            async with self._lookups:
                self._require_running()
                info, path, cached = await asyncio.to_thread(_lookup_thumbnail, *self._roots, asset_id, entry_id)
            if cached is not None:
                return cached
            limiter = self._videos if info["media_type"] == "video" else self._images
            async with limiter:
                self._require_running()
                return await asyncio.to_thread(_render_thumbnail, *self._roots, info, path, self._budget)
        except OSError:
            raise AssetMediaError("thumbnail_unavailable", "Thumbnail unavailable.", status_code=404) from None
        finally:
            self._pending.pop((asset_id, entry_id), None)

    async def response(
        self, asset_id: str, *, entry_id: str | None = None, if_none_match: str | None = None,
    ) -> Response:
        from starlette.responses import Response

        self._require_running()
        if self._cleanup is None:
            self.start()
        key = (asset_id, entry_id)
        task = self._pending.get(key)
        if task is None:
            if len(self._pending) >= _MAX_PENDING:
                raise AssetMediaError("thumbnail_busy", "Thumbnail queue full.", status_code=503)
            task = self._pending[key] = asyncio.create_task(self._load(*key))
            # Retrieve failures even when all clients disconnect midway.
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        # A browser abort must not cancel another request for the same frame.
        data = await asyncio.shield(task)
        etag = f'"{hashlib.sha256(data).hexdigest()}"'
        headers = {
            "ETag": etag,
            "Cache-Control": "private, no-cache",
            "Vary": "Authorization, Cookie, X-API-Key",
        }
        if any(tag.strip().removeprefix("W/") in {"*", etag} for tag in (if_none_match or "").split(",")):
            return Response(status_code=304, headers=headers)
        return Response(data, media_type="image/webp", headers=headers)


def parse_byte_range(range_header: str | None, total_size: int) -> tuple[int, int] | None:
    """Parse a single HTTP byte range header (bytes=start-end)."""

    if not range_header or not range_header.lower().startswith("bytes="):
        return None
    spec = range_header.split("=", 1)[1].strip()
    if not re.fullmatch(r"[0-9]*-[0-9]*", spec):
        raise AssetMediaError("invalid_range", "Malformed Range header.", status_code=416)
    start_str, end_str = spec.split("-", 1)
    try:
        if start_str == "":
            suffix = int(end_str)
            if suffix <= 0:
                raise AssetMediaError("invalid_range", "Invalid suffix range.", status_code=416)
            start = max(0, total_size - suffix)
            end = total_size - 1
        else:
            start = int(start_str)
            end = int(end_str) if end_str else total_size - 1
    except ValueError:
        raise AssetMediaError("invalid_range", "Malformed Range header.", status_code=416) from None
    if start < 0 or end < start or start >= total_size:
        raise AssetMediaError("range_not_satisfiable", "Requested range not satisfiable.", status_code=416)
    return start, min(end, total_size - 1)


def iter_file_range(path: Path, start: int, end: int, chunk_size: int = STREAM_CHUNK_SIZE) -> Iterator[bytes]:
    with path.open("rb") as handle:
        handle.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = handle.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


# Local imports of identical bytes may add a source without another file.
# A source-only alias is unambiguous only for an asset with one representation.
# Preserve the legacy API's explicit-rename behavior and never search raw paths.
_ORIGINAL_NAME_MATCH = """
    OR EXISTS (
        SELECT 1 FROM asset_sources s JOIN media_items mi ON mi.id = s.media_item_id
        WHERE v.entry_id IS NOT NULL AND s.asset_id = v.asset_id AND mi.platform = 'local'
          AND instr(casefold(original_name(mi.metadata_json)), :query)
          AND (EXISTS (SELECT 1 FROM media_files f WHERE f.media_item_id = mi.id
                       AND f.library_entry_id = v.entry_id)
               OR NOT EXISTS (SELECT 1 FROM asset_representations r
                              WHERE r.asset_id = v.asset_id AND r.library_entry_id != v.entry_id))
          AND NOT EXISTS (SELECT 1 FROM library_operations op WHERE op.library_entry_id = v.entry_id
                          AND op.operation_type = 'rename' AND op.state = 'completed')
    )
"""


_BULK_ASSETS_SQL = """
WITH mf_dedup AS (
    SELECT mf.library_entry_id, MAX(mf.mime_type) AS mime_type, MAX(mf.size_bytes) AS size_bytes,
           MIN(CASE WHEN mi.platform = 'local' THEN original_name(mi.metadata_json) END) AS original_name
    FROM media_files mf
    LEFT JOIN media_items mi ON mi.id = mf.media_item_id
    WHERE mf.library_entry_id IS NOT NULL
      {file_scope}
    GROUP BY mf.library_entry_id
),
library AS (
    SELECT a.id AS asset_id, a.media_type AS asset_media_type,
           a.id || COALESCE(':' || le.id, '') AS item_key,
           COALESCE(le.created_at, a.created_at) AS created_at,
           CASE WHEN LOWER(a.media_type) = 'comic' THEN a.state
                ELSE COALESCE(le.state, a.state) END AS lifecycle,
           COALESCE(NULLIF(le.display_name_override, ''), mf.original_name,
                    basename(le.local_path, le.library_relative_path), a.id) AS filename,
           le.id AS entry_id,
           COALESCE(mf.mime_type, cb.mime_type) AS mime_type,
           COALESCE(mf.size_bytes, cb.size_bytes) AS size_bytes
    FROM assets a
    -- A representation is unique per file. For a comic, pick the cover
    -- once per asset instead of re-ranking it for every page of the book.
    LEFT JOIN asset_representations ar ON ar.asset_id = a.id AND LOWER(a.media_type) != 'comic'
    LEFT JOIN library_entries le ON le.id =
        CASE WHEN LOWER(a.media_type) = 'comic' THEN (
            SELECT e.id FROM asset_representations r
            JOIN library_entries e ON e.id = r.library_entry_id
            WHERE r.asset_id = a.id
            ORDER BY (e.state = 'active') DESC, (e.state = 'removed') DESC, r.active DESC,
                     CASE r.representation_role WHEN 'comic_archive' THEN 0 WHEN 'primary' THEN 1 ELSE 2 END,
                     e.created_at, e.id LIMIT 1
        ) ELSE ar.library_entry_id END
    LEFT JOIN content_blobs cb ON cb.id = le.content_blob_id
    LEFT JOIN mf_dedup mf ON mf.library_entry_id = le.id
    WHERE a.state IN ('active', 'removed') AND (le.id IS NULL OR le.state IN ('active', 'removed'))
      {asset_scope}
),
visible AS MATERIALIZED (
    SELECT *, media_kind(asset_media_type, mime_type, filename) AS kind,
           CASE WHEN :platform != '' OR :query != '' THEN (
               SELECT s.media_item_id FROM asset_sources s
               JOIN media_items m ON m.id = s.media_item_id
               WHERE s.asset_id = library.asset_id
               ORDER BY (LOWER(COALESCE(NULLIF(m.platform, ''), 'local')) = :platform) DESC,
                        CASE WHEN :query != '' THEN search(:query, NULL,
                             LOWER(COALESCE(NULLIF(m.platform, ''), 'local')), m.author_name, m.remote_id) END DESC,
                        s.first_seen_at, s.media_item_id LIMIT 1
           ) END AS source_id
    FROM library WHERE :state = 'all' OR lifecycle = :state
),
filtered AS MATERIALIZED (
    SELECT v.* FROM visible v
    LEFT JOIN media_items m ON m.id = v.source_id
    LEFT JOIN assets a ON (:tag != '' OR :query != '') AND a.id = v.asset_id
    WHERE (:kind = '' OR v.kind = :kind)
      AND (:platform = '' OR LOWER(COALESCE(NULLIF(m.platform, ''), 'local')) = :platform)
      AND (:tag = '' OR has_tag(a.metadata_json, :tag))
      AND (:query = '' OR search(:query, a.metadata_json, filename, asset_id, entry_id,
                                 LOWER(COALESCE(NULLIF(m.platform, ''), 'local')), m.author_name, m.remote_id)
           {original_name_match})
),
totals AS (
    SELECT (SELECT COUNT(*) FROM {matches}) AS total,
           (SELECT json_group_array(DISTINCT LOWER(COALESCE(NULLIF(m.platform, ''), 'local')))
            FROM (SELECT DISTINCT asset_id FROM visible) v
            LEFT JOIN asset_sources s ON s.asset_id = v.asset_id
            LEFT JOIN media_items m ON m.id = s.media_item_id) AS platforms,
           json_group_array(DISTINCT kind) AS kinds
    FROM visible
),
page AS (
    SELECT * FROM {matches} ORDER BY {order} LIMIT :limit OFFSET :offset
)
-- Defer metadata, sibling counts and default source selection to the actual page.
SELECT totals.*, page.*, a.asset_metadata_json, a.asset_updated_at, m.source_url,
       m.metadata_json AS src_metadata_json, m.author_name,
       LOWER(COALESCE(NULLIF(m.platform, ''), 'local')) AS origin,
       (SELECT COUNT(*) FROM asset_representations r
        JOIN library_entries e ON e.id = r.library_entry_id
        WHERE r.asset_id = page.asset_id AND e.state IN ('active', 'removed')) AS active_removed_count
FROM totals LEFT JOIN page ON 1
LEFT JOIN (SELECT id, metadata_json AS asset_metadata_json, updated_at AS asset_updated_at FROM assets) a
    ON a.id = page.asset_id
LEFT JOIN (SELECT id, source_url, author_name, platform, metadata_json FROM media_items) m
    ON m.id = COALESCE(page.source_id, (
        SELECT s.media_item_id FROM asset_sources s JOIN media_items mi ON mi.id = s.media_item_id
        WHERE s.asset_id = page.asset_id ORDER BY s.first_seen_at, s.media_item_id LIMIT 1
    ))
ORDER BY {order}
"""

_ORDER_BY = {
    "newest": "created_at DESC, item_key DESC",
    "oldest": "created_at, item_key",
    "largest": "COALESCE(size_bytes, 0) DESC, item_key",
    "name": "casefold(filename), item_key",
}


def _tags(metadata: str | None) -> list[str]:
    try:
        meta = json.loads(metadata or "{}")
    except (TypeError, ValueError):
        return []
    return canonicalize_tags(meta.get("tags")) if isinstance(meta, dict) else []


def _kind(raw: str, mime: str | None, filename: str) -> str:
    parent = _normalize_media_type(raw)
    if parent == "comic":
        return parent
    entry = _normalize_media_type(mime or _guess_mime(Path(filename), None))
    return parent if entry == "other" else entry


def _search(query: str, metadata: str | None, *fields: str | None) -> bool:
    values = [str(part) for part in fields if part]
    text = " ".join(values).casefold()
    if query in text:
        return True
    if metadata:
        return query in (text + " " + " ".join(_tags(metadata)).casefold())
    return False


def _basename(local: str | None, relative: str | None) -> str | None:
    # The paths can come from either OS. Avoid making a Path per visible file.
    raw = local or relative or ""
    name = raw.rpartition("/")[2].rpartition("\\")[2]
    if not name or name == "." or ":" in name or raw.startswith(("//", "\\\\")):
        return PureWindowsPath(raw).name or None
    return name


def _register_filters(connection: sqlite3.Connection) -> None:
    connection.create_function("casefold", 1, lambda name: (name or "").casefold(), deterministic=True)
    connection.create_function("original_name", 1, _original_name, deterministic=True)
    connection.create_function("basename", 2, _basename, deterministic=True)
    connection.create_function("media_kind", 3, _kind, deterministic=True)
    connection.create_function("search", -1, _search, deterministic=True)
    connection.create_function(
        "has_tag", 2, lambda m, key: any(tag_key(t) == key for t in _tags(m)), deterministic=True,
    )


def query_assets(
    db_path: Path,
    *,
    query: str | None = None,
    asset_id: str | None = None,
    media_type: str | None = None,
    platform: str | None = None,
    tag: str | None = None,
    state: str = "active",
    sort: str = "newest",
    limit: int = 48,
    offset: int = 0,
) -> dict[str, Any]:
    """Return filtered, enriched assets with facets and pagination metadata (read-only)."""

    normalized_query = (query or "").strip().casefold()
    normalized_type = (media_type or "").strip().lower()
    normalized_platform = (platform or "").strip().lower()
    normalized_tag = tag_key(tag) if tag and tag.strip() else ""
    normalized_state = (state or "active").strip().lower()
    if normalized_state not in {"active", "removed", "all"}:
        normalized_state = "active"

    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(200, int(limit)))
    params = {
        "asset_id": asset_id or "", "state": normalized_state,
        "kind": normalized_type, "platform": normalized_platform,
        "query": normalized_query, "tag": normalized_tag,
        "limit": safe_limit, "offset": safe_offset,
    }
    # Fixed clauses let SQLite seek a single asset by index and skip the
    # filtered projection entirely when browsing. All user values stay bound.
    sql = _BULK_ASSETS_SQL.format(
        order=_ORDER_BY.get(sort, _ORDER_BY["newest"]),
        original_name_match=_ORIGINAL_NAME_MATCH if normalized_query and normalized_platform in {"", "local"} else "",
        matches="filtered" if normalized_type or normalized_platform or normalized_tag or normalized_query else "visible",
        asset_scope="AND a.id = :asset_id" if asset_id else "",
        file_scope=(
            "AND mf.library_entry_id IN (SELECT library_entry_id FROM asset_representations WHERE asset_id = :asset_id)"
            if asset_id else ""
        ),
    )
    connection = sqlite3.connect(db_path.absolute().as_uri() + "?mode=ro", uri=True)
    try:
        connection.row_factory = sqlite3.Row
        _register_filters(connection)
        if asset_id:
            # Alias resolution and page selection must see the same snapshot.
            connection.execute("BEGIN")
            params["asset_id"] = assets.resolve_asset_id(connection, asset_id) or asset_id
        rows = connection.execute(sql, params).fetchall()
    finally:
        connection.close()

    total = rows[0]["total"]
    items: list[dict[str, Any]] = []
    for row in rows:
        if row["asset_id"] is None:
            break  # Summary row for an empty or out-of-range page.
        asset_id = str(row["asset_id"])
        asset_norm_type = _normalize_media_type(row["asset_media_type"])
        entry_id = row["entry_id"]
        entry_lifecycle_state = row["lifecycle"]
        entry_is_active = entry_lifecycle_state == "active"
        sibling_count = 1 if asset_norm_type == "comic" else max(1, row["active_removed_count"])
        filename = row["filename"]
        norm_type = row["kind"]
        size_bytes = int(row["size_bytes"] or 0)
        mime_type = row["mime_type"] or _guess_mime(Path(filename), None)
        tags = _tags(row["asset_metadata_json"])
        item_platform = row["origin"]
        author_name = row["author_name"]
        source_url = row["source_url"] or _extract_source_url(row["src_metadata_json"])
        if source_url and not intake_jobs.is_safe_http_url(source_url):
            source_url = None

        if norm_type == "image":
            preview_kind = "image" if mime_type in IMAGE_TYPES else "download"
        elif norm_type == "video":
            preview_kind = "video" if mime_type in NATIVE_VIDEO_MIME else "download"
        elif norm_type == "audio":
            preview_kind = "audio" if mime_type in NATIVE_AUDIO_MIME else "download"
        elif norm_type == "comic":
            preview_kind = "comic"
        else:
            preview_kind = "download"

        entry_qs = f"?entry_id={entry_id}" if entry_id and asset_norm_type != "comic" else ""
        has_thumbnail = entry_is_active and norm_type in {"image", "comic", "video"}
        created_at = row["created_at"]
        items.append(
            {
                "item_key": f"{asset_id}:{entry_id}" if entry_id else asset_id,
                "asset_id": asset_id,
                "entry_id": entry_id,
                "sibling_count": sibling_count,
                "media_type": norm_type,
                "lifecycle_state": entry_lifecycle_state,
                "filename": filename,
                "size_bytes": size_bytes,
                "mime_type": mime_type,
                "tags": tags,
                "platform": item_platform,
                "author_name": author_name,
                "source_url": source_url,
                "created_at": created_at,
                "updated_at": str(row["asset_updated_at"]),
                "preview_kind": preview_kind,
                "has_thumbnail": has_thumbnail,
                "thumbnail_url": f"/api/assets/{asset_id}/thumbnail{entry_qs}" if has_thumbnail else None,
                "media_url": f"/api/assets/{asset_id}/media{entry_qs}" if entry_is_active else None,
            }
        )

    return {
        "assets": items,
        "count": len(items),
        "total": total,
        "offset": safe_offset,
        "limit": safe_limit,
        "has_more": (safe_offset + len(items)) < total,
        "facets": {
            "platforms": sorted(json.loads(rows[0]["platforms"])),
            "media_types": sorted(json.loads(rows[0]["kinds"])),
        },
    }
