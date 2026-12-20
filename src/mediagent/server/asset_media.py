"""Safe asset preview, thumbnail caching, filtering, and Range streaming."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from mediagent.core import assets, db
from mediagent.core.tag_values import canonicalize_tags, tag_key

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"})
NATIVE_VIDEO_MIME = frozenset({"video/mp4", "video/webm", "video/ogg"})
NATIVE_AUDIO_MIME = frozenset({"audio/mpeg", "audio/mp4", "audio/ogg", "audio/wav", "audio/webm", "audio/flac"})
MAX_INLINE_IMAGE_THUMB_BYTES = 12 * 1024 * 1024
MAX_CBZ_COVER_BYTES = 25 * 1024 * 1024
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


def _asset_entries(
    connection: sqlite3.Connection,
    asset_id: str,
    *,
    entry_id: str | None = None,
    only_active: bool = False,
) -> list[sqlite3.Row]:
    clauses = ["ar.asset_id = ?"]
    params: list[Any] = [asset_id]
    if entry_id:
        clauses.append("le.id = ?")
        params.append(entry_id)
    if only_active:
        clauses.append("ar.active = 1 AND le.state = 'active'")
    where_sql = " AND ".join(clauses)
    return list(
        connection.execute(
            f"""
            SELECT le.id, le.local_path, le.library_relative_path,
                   le.display_name_override, le.state AS entry_state,
                   le.created_at AS entry_created_at,
                   ar.representation_role,
                   COALESCE(mf.mime_type, cb.mime_type) AS mime_type,
                   COALESCE(mf.size_bytes, cb.size_bytes) AS size_bytes
            FROM asset_representations ar
            JOIN library_entries le ON le.id = ar.library_entry_id
            LEFT JOIN content_blobs cb ON cb.id = le.content_blob_id
            LEFT JOIN media_files mf ON mf.library_entry_id = le.id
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
                     le.id ASC
            """,
            params,
        ).fetchall()
    )


def _asset_primary_entry(
    connection: sqlite3.Connection,
    asset_id: str,
    *,
    entry_id: str | None = None,
) -> sqlite3.Row | None:
    rows = _asset_entries(connection, asset_id, entry_id=entry_id)
    return rows[0] if rows else None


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

    for candidate in candidates:
        if candidate.is_symlink():
            raise AssetMediaError("unsafe_symlink", "Refusing symlink asset path.", status_code=403)
        try:
            resolved = candidate.resolve(strict=True)
        except FileNotFoundError:
            continue
        if _is_within_root(resolved, resolved_root) and resolved.is_file():
            return resolved

    # Distinguish path-escape attempts (e.g. local_path pointing outside library_dir with no valid rel fallback)
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
        except FileNotFoundError:
            continue
        if not _is_within_root(resolved, resolved_root):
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
            raise AssetMediaError("asset_not_found", f"Asset not found: {asset_id}", status_code=404)
        asset_row = connection.execute(
            "SELECT id, media_type, state FROM assets WHERE id = ?",
            (canonical_id,),
        ).fetchone()
        if asset_row is None:
            raise AssetMediaError("asset_not_found", f"Asset not found: {asset_id}", status_code=404)
        if require_active and str(asset_row["state"]) != "active":
            raise AssetMediaError("asset_not_active", "Asset is not active.", status_code=404)
        entry = _asset_primary_entry(connection, canonical_id, entry_id=entry_id)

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
    filename = str(entry["display_name_override"] or resolved_file.name)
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
    }


def _atomic_write_bytes(out_path: Path, data: bytes) -> None:
    """Write *data* atomically to *out_path* via a sibling temporary file."""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".tmp", dir=str(out_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_path, out_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _thumbnail_digest(asset_id: str, entry_id: str, mtime_ns: int, size_bytes: int) -> str:
    return hashlib.sha256(f"{asset_id}:{entry_id}:{mtime_ns}:{size_bytes}".encode()).hexdigest()[:16]


_THUMB_FILENAME_RE = re.compile(r"^(?P<asset_id>.+)_(?P<digest>[0-9a-f]{16})\.[a-z0-9]+$")


def cleanup_thumbnail_cache(
    db_path: Path,
    library_dir: Path,
    data_dir: Path,
    *,
    grace_seconds: float = 60.0,
) -> dict[str, int]:
    """Delete orphan or stale cached thumbnails under data_dir/thumbnails."""

    thumb_dir = data_dir / "thumbnails"
    if not thumb_dir.is_dir():
        return {"scanned": 0, "removed": 0, "kept": 0}

    resolved_root = library_dir.resolve()
    valid_stems: set[str] = set()
    with db.connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT a.id AS asset_id, a.media_type, le.id AS entry_id,
                   le.local_path, le.library_relative_path,
                   ar.representation_role,
                   ar.active AS rep_active,
                   le.state AS entry_state,
                   le.created_at AS entry_created_at
            FROM assets a
            JOIN asset_representations ar ON ar.asset_id = a.id
            JOIN library_entries le ON le.id = ar.library_entry_id
            WHERE a.state = 'active' AND le.state = 'active' AND ar.active = 1
            """
        ).fetchall()

    for row in rows:
        try:
            resolved_file = _resolve_entry_candidate(row, resolved_root)
            stat = resolved_file.stat()
        except (AssetMediaError, OSError):
            continue
        digest = _thumbnail_digest(
            str(row["asset_id"]),
            str(row["entry_id"]),
            int(stat.st_mtime_ns),
            int(stat.st_size),
        )
        valid_stems.add(f"{row['asset_id']}_{digest}")

    cutoff = time.time() - max(0.0, grace_seconds)
    scanned = 0
    removed = 0
    kept = 0
    for candidate in thumb_dir.iterdir():
        if not candidate.is_file() or candidate.is_symlink():
            continue
        match = _THUMB_FILENAME_RE.fullmatch(candidate.name)
        if match is None:
            continue
        scanned += 1
        stem = f"{match.group('asset_id')}_{match.group('digest')}"
        if stem in valid_stems:
            kept += 1
            continue
        try:
            if grace_seconds > 0 and candidate.stat().st_mtime > cutoff:
                kept += 1
                continue
            candidate.unlink(missing_ok=True)
            removed += 1
        except OSError:
            kept += 1
    return {"scanned": scanned, "removed": removed, "kept": kept}


def _extract_cbz_cover(cbz_path: Path, target_dir: Path, cache_stem: str) -> tuple[Path, str] | None:
    try:
        with zipfile.ZipFile(cbz_path, "r") as archive:
            image_entries = sorted(
                (
                    info
                    for info in archive.infolist()
                    if not info.is_dir()
                    and not Path(info.filename).name.startswith(".")
                    and Path(info.filename).suffix.lower() in IMAGE_EXTENSIONS
                    and 0 < info.file_size <= MAX_CBZ_COVER_BYTES
                ),
                key=lambda info: info.filename.lower(),
            )
            if not image_entries:
                return None
            cover = image_entries[0]
            ext = Path(cover.filename).suffix.lower()
            out_path = target_dir / f"{cache_stem}{ext}"
            if not out_path.is_file():
                data = archive.read(cover)
                _atomic_write_bytes(out_path, data)
            return out_path, _guess_mime(out_path, None)
    except (zipfile.BadZipFile, OSError):
        return None


def _extract_video_frame(video_path: Path, target_dir: Path, cache_stem: str) -> tuple[Path, str] | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    out_path = target_dir / f"{cache_stem}.jpg"
    if out_path.is_file() and out_path.stat().st_size > 0:
        return out_path, "image/jpeg"
    for seek in ("00:00:01", "00:00:00"):
        fd, tmp_name = tempfile.mkstemp(prefix=f".{cache_stem}.", suffix=".jpg", dir=str(target_dir))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    seek,
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=480:-1",
                    "-y",
                    str(tmp_path),
                ],
                capture_output=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                os.replace(tmp_path, out_path)
                return out_path, "image/jpeg"
            tmp_path.unlink(missing_ok=True)
        except (OSError, subprocess.TimeoutExpired):
            tmp_path.unlink(missing_ok=True)
            return None
    return None


def get_or_create_thumbnail(
    db_path: Path,
    library_dir: Path,
    data_dir: Path,
    asset_id: str,
    *,
    entry_id: str | None = None,
) -> tuple[Path, str]:
    """Return a safe cached thumbnail path and MIME type for supported asset types."""

    info = resolve_safe_asset_file(db_path, library_dir, asset_id, entry_id=entry_id, require_active=True)
    media_type = info["media_type"]
    source_path: Path = info["path"]
    thumb_dir = data_dir / "thumbnails"
    thumb_dir.mkdir(parents=True, exist_ok=True)
    digest = _thumbnail_digest(
        info["asset_id"],
        info["entry_id"],
        info["mtime_ns"],
        info["size_bytes"],
    )
    cache_stem = f"{info['asset_id']}_{digest}"

    if media_type == "image":
        try:
            from PIL import Image  # type: ignore[import-not-found]

            out_path = thumb_dir / f"{cache_stem}.webp"
            if not out_path.is_file():
                fd, tmp_name = tempfile.mkstemp(prefix=f".{cache_stem}.", suffix=".webp", dir=str(thumb_dir))
                os.close(fd)
                tmp_path = Path(tmp_name)
                try:
                    with Image.open(source_path) as img:
                        img.thumbnail((480, 480))
                        img.save(tmp_path, format="WEBP", quality=82)
                    os.replace(tmp_path, out_path)
                except BaseException:
                    tmp_path.unlink(missing_ok=True)
                    raise
            return out_path, "image/webp"
        except Exception:
            if info["size_bytes"] <= MAX_INLINE_IMAGE_THUMB_BYTES:
                return source_path, info["mime_type"]
            raise AssetMediaError("thumbnail_unavailable", "Image exceeds inline thumbnail limit.", status_code=404) from None

    if media_type == "comic":
        cover = _extract_cbz_cover(source_path, thumb_dir, cache_stem)
        if cover is None:
            raise AssetMediaError("thumbnail_unavailable", "No cover image found in comic archive.", status_code=404)
        return cover

    if media_type == "video":
        frame = _extract_video_frame(source_path, thumb_dir, cache_stem)
        if frame is None:
            raise AssetMediaError("thumbnail_unavailable", "Video thumbnail is unavailable.", status_code=404)
        return frame

    raise AssetMediaError("thumbnail_unsupported", f"Thumbnails are not supported for {media_type}.", status_code=404)


def parse_byte_range(range_header: str | None, total_size: int) -> tuple[int, int] | None:
    """Parse a single HTTP byte range header (bytes=start-end)."""

    if not range_header or not range_header.lower().startswith("bytes="):
        return None
    spec = range_header.split("=", 1)[1].split(",", 1)[0].strip()
    if "-" not in spec:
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


_BULK_ASSETS_SQL = """
WITH mf_dedup AS (
    SELECT library_entry_id, MAX(mime_type) AS mime_type, MAX(size_bytes) AS size_bytes
    FROM media_files
    WHERE library_entry_id IS NOT NULL
    GROUP BY library_entry_id
),
entry_rows AS (
    SELECT ar.asset_id,
           le.id AS entry_id,
           le.local_path,
           le.library_relative_path,
           le.display_name_override,
           le.state AS entry_state,
           le.created_at AS entry_created_at,
           ar.active AS rep_active,
           ar.representation_role,
           COALESCE(mf.mime_type, cb.mime_type) AS mime_type,
           COALESCE(mf.size_bytes, cb.size_bytes) AS size_bytes,
           ROW_NUMBER() OVER (
               PARTITION BY ar.asset_id
               ORDER BY CASE WHEN le.state = 'active' THEN 0 ELSE 1 END,
                        ar.active DESC,
                        CASE ar.representation_role
                            WHEN 'comic_archive' THEN 0
                            WHEN 'primary' THEN 1
                            ELSE 2
                        END,
                        le.created_at ASC,
                        le.id ASC
           ) AS comic_rank,
           ROW_NUMBER() OVER (
               PARTITION BY ar.asset_id, le.id
               ORDER BY ar.active DESC,
                        CASE ar.representation_role
                            WHEN 'comic_archive' THEN 0
                            WHEN 'primary' THEN 1
                            ELSE 2
                        END
           ) AS dedup_rank
    FROM asset_representations ar
    JOIN library_entries le ON le.id = ar.library_entry_id
    LEFT JOIN content_blobs cb ON cb.id = le.content_blob_id
    LEFT JOIN mf_dedup mf ON mf.library_entry_id = le.id
),
entry_dedup AS (
    SELECT * FROM entry_rows WHERE dedup_rank = 1
),
entry_counts AS (
    SELECT asset_id, COUNT(*) AS active_removed_count
    FROM entry_dedup
    WHERE entry_state IN ('active', 'removed')
    GROUP BY asset_id
),
first_source AS (
    SELECT s.asset_id,
           mi.platform,
           mi.remote_id,
           mi.source_url,
           mi.author_name,
           mi.metadata_json AS src_metadata_json,
           ROW_NUMBER() OVER (
               PARTITION BY s.asset_id
               ORDER BY s.first_seen_at ASC, s.media_item_id ASC
           ) AS src_rank
    FROM asset_sources s
    JOIN media_items mi ON mi.id = s.media_item_id
),
src_one AS (
    SELECT * FROM first_source WHERE src_rank = 1
)
SELECT a.id AS asset_id,
       a.media_type AS asset_media_type,
       a.state AS asset_state,
       a.metadata_json AS asset_metadata_json,
       a.created_at AS asset_created_at,
       a.updated_at AS asset_updated_at,
       e.entry_id,
       e.local_path,
       e.library_relative_path,
       e.display_name_override,
       e.entry_state,
       e.entry_created_at,
       e.mime_type,
       e.size_bytes,
       COALESCE(ec.active_removed_count, 0) AS active_removed_count,
       so.platform,
       so.remote_id,
       so.source_url,
       so.author_name,
       so.src_metadata_json
FROM assets a
LEFT JOIN entry_dedup e
  ON e.asset_id = a.id
 AND (
      (LOWER(a.media_type) = 'comic' AND e.comic_rank = 1)
      OR (LOWER(a.media_type) != 'comic' AND e.entry_state IN ('active', 'removed'))
     )
LEFT JOIN entry_counts ec ON ec.asset_id = a.id
LEFT JOIN src_one so ON so.asset_id = a.id
WHERE a.state IN ('active', 'removed')
ORDER BY a.created_at DESC, a.id DESC
"""


def query_assets(
    db_path: Path,
    *,
    query: str | None = None,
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

    items: list[dict[str, Any]] = []
    all_platforms: set[str] = set()
    all_types: set[str] = set()

    with db.connect(db_path) as connection:
        rows = connection.execute(_BULK_ASSETS_SQL).fetchall()

    for row in rows:
        asset_id = str(row["asset_id"])
        asset_state = str(row["asset_state"])
        asset_norm_type = _normalize_media_type(str(row["asset_media_type"]))
        entry_id = str(row["entry_id"]) if row["entry_id"] is not None else None
        has_entry = entry_id is not None

        if asset_norm_type == "comic":
            if normalized_state != "all" and asset_state != normalized_state:
                continue
            sibling_count = 1
            entry_lifecycle_state = asset_state
        elif not has_entry:
            if normalized_state != "all" and asset_state != normalized_state:
                continue
            sibling_count = 1
            entry_lifecycle_state = asset_state
        else:
            entry_state = str(row["entry_state"] or asset_state)
            if normalized_state != "all" and entry_state != normalized_state:
                continue
            sibling_count = max(1, int(row["active_removed_count"] or 1))
            entry_lifecycle_state = entry_state

        meta = json.loads(row["asset_metadata_json"] or "{}")
        tags = canonicalize_tags(meta.get("tags")) if isinstance(meta, dict) else []

        item_platform = str(row["platform"]).lower() if row["platform"] else "local"
        all_platforms.add(item_platform)

        source_url = (
            str(row["source_url"])
            if row["source_url"]
            else _extract_source_url(row["src_metadata_json"])
        )
        author_name = str(row["author_name"]) if row["author_name"] else None
        entry_is_active = entry_lifecycle_state == "active"

        raw_path = str(row["local_path"] or row["library_relative_path"] or "") if has_entry else ""
        filename = str((row["display_name_override"] if has_entry else None) or Path(raw_path).name or asset_id)
        size_bytes = int(row["size_bytes"] or 0) if has_entry and row["size_bytes"] is not None else 0
        mime_type = str(row["mime_type"] or "") if has_entry else ""
        if not mime_type and filename:
            mime_type = _guess_mime(Path(filename), None)

        entry_type = _normalize_media_type(mime_type)
        norm_type = (
            "comic"
            if asset_norm_type == "comic"
            else (entry_type if entry_type != "other" else asset_norm_type)
        )
        all_types.add(norm_type)

        if normalized_type and norm_type != normalized_type:
            continue
        if normalized_platform and item_platform != normalized_platform:
            continue
        if normalized_tag and normalized_tag not in {tag_key(t) for t in tags}:
            continue
        if normalized_query:
            haystack = " ".join(
                part
                for part in (
                    filename,
                    asset_id,
                    entry_id or "",
                    item_platform,
                    author_name or "",
                    " ".join(tags),
                    str(row["remote_id"]) if row["remote_id"] else "",
                )
                if part
            ).casefold()
            if normalized_query not in haystack:
                continue

        if norm_type == "image":
            preview_kind = "image"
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
        created_at = str((row["entry_created_at"] if has_entry and row["entry_created_at"] else None) or row["asset_created_at"])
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

    if sort == "oldest":
        items.sort(key=lambda item: (item["created_at"], item["item_key"]))
    elif sort == "largest":
        items.sort(key=lambda item: (-int(item["size_bytes"]), item["item_key"]))
    elif sort == "name":
        items.sort(key=lambda item: (item["filename"].casefold(), item["item_key"]))
    else:
        items.sort(key=lambda item: (item["created_at"], item["item_key"]), reverse=True)

    total = len(items)
    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(200, int(limit)))
    page = items[safe_offset : safe_offset + safe_limit]
    return {
        "assets": page,
        "count": len(page),
        "total": total,
        "offset": safe_offset,
        "limit": safe_limit,
        "has_more": (safe_offset + len(page)) < total,
        "facets": {
            "platforms": sorted(all_platforms),
            "media_types": sorted(all_types),
        },
    }
