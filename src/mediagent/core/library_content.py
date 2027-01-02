"""Global content identity and library projection helpers."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile, ZipInfo

from mediagent.core import db
from mediagent.core.filesystem import lexical_path as _lexical_path, require_safe_path as _require_safe_path


GENERAL_PRESENTATION_KEY = "media"
MANAGED_TRASH_DIRECTORY = Path(".trash") / "mediagent"
MANAGED_TRASH_MODE = 0o750


def managed_trash_path(library_root: Path) -> Path:
    """Return the only trash namespace written by Mediagent."""

    return library_root.expanduser().resolve() / MANAGED_TRASH_DIRECTORY


def managed_trash_status(library_root: Path) -> dict[str, Any]:
    """Describe whether the current process can safely use managed trash."""

    root = library_root.expanduser().resolve()
    namespace = managed_trash_path(root)
    trash_root = namespace.parent
    root_status = _directory_status(root)
    trash_status = _directory_status(trash_root)
    namespace_status = _directory_status(namespace)
    namespace_safe = False
    if namespace_status["is_directory"] and not namespace_status["is_symlink"] and not trash_status["is_symlink"]:
        try:
            namespace.resolve().relative_to(root)
            namespace_safe = True
        except ValueError:
            namespace_safe = False
    operational = bool(
        namespace_safe
        and namespace_status["writable"]
        and namespace_status["searchable"]
    )
    return {
        "library_root": str(root),
        "trash_root": str(trash_root),
        "managed_path": str(namespace),
        "operational": operational,
        "library": root_status,
        "trash": trash_status,
        "managed": {**namespace_status, "safe": namespace_safe},
        "retention": {
            "automatic_purge": False,
            "policy": "retained_until_explicit_mediagent_purge",
        },
    }


def prepare_managed_trash(library_root: Path) -> dict[str, Any]:
    """Create the Mediagent namespace without changing an existing trash root."""

    root = library_root.expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Library root does not exist: {root}")
    namespace = managed_trash_path(root)
    trash_root = namespace.parent
    for path, label in ((trash_root, "trash root"), (namespace, "managed trash namespace")):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Refusing to use a symbolic link as the {label}: {path}")
        if path.exists() and not path.is_dir():
            raise ValueError(f"The {label} is not a directory: {path}")
    try:
        trash_root.mkdir(mode=MANAGED_TRASH_MODE, exist_ok=True)
        namespace.mkdir(mode=MANAGED_TRASH_MODE, exist_ok=True)
    except PermissionError as exc:
        raise PermissionError(
            "Mediagent cannot create its managed trash namespace. "
            f"Pre-create {namespace} for the service account."
        ) from exc
    status = managed_trash_status(root)
    if not status["operational"]:
        raise PermissionError(
            "Mediagent managed trash exists but is not writable by the current process: "
            f"{namespace}"
        )
    return status


def sha256_checksum(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size_bytes = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            size_bytes += len(chunk)
    return f"sha256:{digest.hexdigest()}", size_bytes


def ensure_target_write_safe(db_path: Path, target_path: Path) -> None:
    """Refuse in-place replacement of a path shared by multiple source rows."""

    if not db_path.exists():
        return
    resolved = str(target_path.resolve())
    with db.connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT le.id, le.state, COUNT(mf.id) AS source_count
            FROM library_entries le
            LEFT JOIN media_files mf ON mf.library_entry_id = le.id
            WHERE le.local_path = ?
            GROUP BY le.id
            """,
            (resolved,),
        ).fetchone()
    if row is not None and row["state"] in {"removed", "purged"}:
        raise ValueError("Refusing to overwrite an explicitly removed library entry.")
    if row is not None and target_path.exists() and int(row["source_count"]) > 1:
        raise ValueError(
            "Refusing to overwrite globally shared content in place; "
            "the source references must be separated before replacement."
        )


def presentation_key(
    *,
    platform: str,
    remote_id: str,
    file_key: str,
    library_relative_path: str | None,
    mime_type: str | None,
) -> str:
    parts = {part.lower() for part in Path(library_relative_path or "").parts}
    mime = str(mime_type or "").split(";", 1)[0].lower()
    if "comic-pages" in parts:
        return f"comic-source:{platform}:{remote_id}:{file_key}"
    if "comic" in parts or mime == "application/vnd.comicbook+zip":
        return f"comic:{platform}:{remote_id}:{file_key}"
    return GENERAL_PRESENTATION_KEY


def adopt_media_file(db_path: Path, *, file_id: int) -> dict[str, Any]:
    """Attach a downloaded media-file row to global blob and presentation state.

    General photo/video/audio files with identical SHA-256 content share one
    library entry and therefore one scanner-visible path. Contextual comic
    files keep separate entries, but use hard links when the filesystem allows
    physical deduplication.
    """

    row = _media_file_row(db_path, file_id)
    if row is None:
        raise ValueError(f"Unknown media file: {file_id}")
    checksum = _normalized_checksum(row.get("checksum"))
    if row.get("status") != "downloaded" or not checksum:
        return {"adopted": False, "reason": "not_downloaded_or_missing_checksum", **row}

    current_path = _lexical_path(Path(str(row["local_path"]))) if row.get("local_path") else None
    if current_path is not None:
        _require_safe_path(current_path, Path(current_path.anchor), allow_missing=True)
    relative_path = str(row.get("library_relative_path") or "") or None
    key = presentation_key(
        platform=str(row["platform"]),
        remote_id=str(row["remote_id"]),
        file_key=str(row["file_key"]),
        library_relative_path=relative_path,
        mime_type=row.get("mime_type"),
    )
    now = datetime.now(UTC).isoformat()
    blob_id = f"blob_{checksum.removeprefix('sha256:')}"
    entry: dict[str, Any] | None = None
    entry_content_changed = False
    inactive_asset_id: str | None = None

    from mediagent.core import auto_naming, works

    with db.connect(db_path) as connection:
        blocked = works.suppressed(connection, row["media_item_id"], row["file_key"])
        if blocked:
            source = connection.execute(
                "SELECT asset_id FROM asset_sources WHERE media_item_id=?", (row["media_item_id"],)
            ).fetchone()
            if not source:
                raise ValueError("Suppressed work has no matching source.")
            # Do not unlink a path which may still serve another work, or bind a
            # new attachment to a deliberately removed work during resync.
            if row["library_entry_id"]:
                # upsert_media_file may have recorded a fresh download for this
                # exact slot before adoption. Preserve its original Entry edge
                # and bytes, even when another Work keeps the Entry active.
                connection.execute("BEGIN IMMEDIATE")
                if works.suppressed(connection, row["media_item_id"], row["file_key"]) != blocked:
                    raise ValueError("Scope changed while suppressing a download.")
                saved = connection.execute(
                    """SELECT e.*,b.checksum,b.size_bytes,b.mime_type FROM library_entries e
                       JOIN content_blobs b ON b.id=e.content_blob_id JOIN media_files f ON f.library_entry_id=e.id
                       WHERE e.id=? AND f.id=? AND f.checksum=? AND f.local_path IS ?""",
                    (row["library_entry_id"], file_id, row["checksum"], row["local_path"]),
                ).fetchone()
                if not saved:
                    raise ValueError("Source slot changed while suppressing a download.")
                target = saved["local_path"] if saved["state"] == "active" else saved["trash_path"]
                if current_path and current_path.is_file() and not connection.execute(
                    """SELECT 1 FROM library_entries WHERE trash_path=? COLLATE NOCASE
                       OR (state='active' AND local_path=? COLLATE NOCASE)
                       UNION ALL SELECT 1 FROM media_files WHERE id!=? AND local_path=? COLLATE NOCASE LIMIT 1""",
                    (str(current_path), str(current_path), file_id, str(current_path)),
                ).fetchone():
                    # Discard only a verified re-download in the same managed
                    # directory tree. Never remove a reused presentation path.
                    relative = Path(saved["library_relative_path"] or "")
                    original = Path(saved["local_path"] or "")
                    if (relative.parts and not relative.is_absolute() and ".." not in relative.parts
                            and len(original.parents) >= len(relative.parts)):
                        root = original.parents[len(relative.parts) - 1]
                        if original == root / relative and current_path.is_relative_to(root):
                            _require_adoption_path(current_path, library_relative_path=relative_path or "",
                                                   checksum=checksum)
                            current_path.unlink()
                connection.execute(
                    """UPDATE media_files SET local_path=?, library_relative_path=?, checksum=?, size_bytes=?,
                       mime_type=?, status=?, file_health=?, updated_at=? WHERE id=?""",
                    (target, saved["library_relative_path"], saved["checksum"], saved["size_bytes"],
                     saved["mime_type"], "skipped" if saved["state"] == "purged" else "downloaded",
                     "unknown" if saved["state"] == "active" else saved["state"], now, file_id),
                )
                return {"adopted": False, "suppressed": True, "state": blocked,
                        "asset_id": source[0], "entry_id": saved["id"],
                        "reason": f"{blocked}_content_tombstone"}
            if not current_path or connection.execute(
                "SELECT 1 FROM library_entries WHERE local_path=? OR trash_path=?",
                (str(current_path), str(current_path)),
            ).fetchone():
                return {"adopted": False, "suppressed": True, "state": blocked,
                        "asset_id": source[0], "entry_id": row["library_entry_id"],
                        "reason": f"{blocked}_content_tombstone"}
            return _suppress_inactive_media_file(
                db_path, row=row, file_id=file_id, blob_id=blob_id, checksum=checksum,
                current_path=current_path, inactive_asset_id=str(source[0]),
                inactive_state=blocked, inactive_path=None, updated_at=now,
            )
        existing_blob = connection.execute(
            "SELECT id, size_bytes FROM content_blobs WHERE checksum = ?",
            (checksum,),
        ).fetchone()
        size_bytes = int(row.get("size_bytes") or 0)
        if existing_blob and int(existing_blob["size_bytes"]) not in (0, size_bytes) and size_bytes:
            raise ValueError("Checksum identity has conflicting file sizes.")
        connection.execute(
            """
            INSERT INTO content_blobs (id, checksum, size_bytes, mime_type, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(checksum) DO UPDATE SET
                size_bytes = CASE WHEN excluded.size_bytes > 0 THEN excluded.size_bytes ELSE content_blobs.size_bytes END,
                mime_type = COALESCE(content_blobs.mime_type, excluded.mime_type),
                updated_at = excluded.updated_at
            """,
            (blob_id, checksum, size_bytes, row.get("mime_type"), now, now),
        )
        blob = connection.execute(
            "SELECT id FROM content_blobs WHERE checksum = ?",
            (checksum,),
        ).fetchone()
        blob_id = str(blob["id"])
        inactive = connection.execute(
            """
            SELECT ar.asset_id, a.state AS asset_state, le.state,
                   le.id AS entry_id, le.trash_path
            FROM asset_representations ar
            JOIN assets a ON a.id = ar.asset_id
            JOIN library_entries le ON le.id = ar.library_entry_id
            WHERE le.content_blob_id = ?
              AND le.state IN ('removed', 'purged')
              AND (le.presentation_key = ? OR NOT EXISTS (
                  SELECT 1 FROM library_entries active
                  WHERE active.content_blob_id = le.content_blob_id
                    AND active.state = 'active'
              ))
            ORDER BY CASE WHEN le.id = ? THEN 0 WHEN le.state = 'purged' THEN 1 ELSE 2 END, ar.asset_id
            LIMIT 1
            """,
            (blob_id, key, row.get("library_entry_id")),
        ).fetchone()
        if inactive is not None:
            if row.get("library_entry_id") == inactive["entry_id"] and (
                current_path is None or str(current_path) == inactive["trash_path"]
            ):
                return {
                    "adopted": False, "suppressed": True,
                    "reason": f"{inactive['state']}_content_tombstone",
                    "state": inactive["state"], "asset_id": inactive["asset_id"],
                    "entry_id": inactive["entry_id"], "target_path": inactive["trash_path"],
                }
            if current_path and connection.execute(
                """
                SELECT 1 FROM library_entries
                WHERE trash_path = ? OR (local_path = ? AND state = 'active')
                """,
                (str(current_path), str(current_path)),
            ).fetchone():
                raise ValueError("Tombstone suppression cannot discard another managed entry.")
            inactive_asset_id = str(inactive["asset_id"])
            connection.commit()
            return _suppress_inactive_media_file(
                db_path,
                row=row,
                file_id=file_id,
                blob_id=blob_id,
                checksum=checksum,
                current_path=current_path,
                inactive_asset_id=inactive_asset_id,
                inactive_state=str(inactive["state"]),
                inactive_path=(str(inactive["trash_path"]) if inactive["trash_path"] else None),
                updated_at=now,
            )
        existing_entry = None
        if row.get("library_entry_id"):
            existing_entry = connection.execute(
                """
                SELECT id, content_blob_id, state, local_path,
                       library_relative_path, trash_path, display_name_override
                FROM library_entries
                WHERE id = ?
                """,
                (row["library_entry_id"],),
            ).fetchone()
            if existing_entry and str(existing_entry["content_blob_id"]) != blob_id:
                if current_path is None or not current_path.is_file():
                    return {"adopted": False, "reason": "missing_revised_local_file", **row}
                canonical_path = _lexical_path(Path(str(existing_entry["local_path"])))
                _require_safe_path(canonical_path, Path(canonical_path.anchor), allow_missing=True)
                _require_checksum(current_path, checksum)
                reference_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM media_files WHERE library_entry_id = ?",
                        (existing_entry["id"],),
                    ).fetchone()[0]
                )
                if str(existing_entry["state"]) in {"removed", "purged"}:
                    raise ValueError("Inactive library entry received different content and remains suppressed.")
                if reference_count > 1:
                    raise ValueError("Shared library content changed in place; refusing to alter other source references.")
                connection.execute(
                    """
                    UPDATE library_entries
                    SET content_blob_id = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (blob_id, now, existing_entry["id"]),
                )
                entry_content_changed = True
                existing_entry = connection.execute(
                    """
                    SELECT id, content_blob_id, state, local_path,
                           library_relative_path, trash_path, display_name_override
                    FROM library_entries
                    WHERE id = ?
                    """,
                    (row["library_entry_id"],),
                ).fetchone()
        if existing_entry is None:
            existing_entry = connection.execute(
                """
                SELECT id, content_blob_id, state, local_path,
                       library_relative_path, trash_path, display_name_override
                FROM library_entries
                WHERE content_blob_id = ? AND presentation_key = ?
                """,
                (blob_id, key),
            ).fetchone()
        if existing_entry:
            entry = dict(existing_entry)

    deduplicated = False
    hardlinked = False
    bytes_reclaimed = 0
    if entry is None:
        if current_path is None or not current_path.is_file():
            return {"adopted": False, "reason": "missing_local_file", **row}
        source = _active_blob_path(db_path, blob_id=blob_id, checksum=checksum, exclude=current_path)
        if source is not None:
            _require_checksum(current_path, checksum)
            hardlinked = _replace_with_hardlink(source=source, target=current_path)
            if hardlinked:
                bytes_reclaimed = int(row.get("size_bytes") or 0)
        entry_id = f"entry_{uuid.uuid4().hex}"
        with db.connect(db_path) as connection:
            created = connection.execute(
                """
                INSERT OR IGNORE INTO library_entries (
                    id, content_blob_id, presentation_key, state, local_path,
                    library_relative_path, created_at, updated_at
                )
                VALUES (?, ?, ?, 'active', ?, ?, ?, ?)
                """,
                (entry_id, blob_id, key, str(current_path), relative_path, now, now),
            )
            if created.rowcount == 1:
                auto_naming.name_new_entry(
                    connection, entry_id, file_id, key, current_path, row.get("mime_type"),
                )
            selected = connection.execute(
                """
                SELECT id, state, local_path, library_relative_path, trash_path,
                       display_name_override
                FROM library_entries
                WHERE content_blob_id = ? AND presentation_key = ?
                """,
                (blob_id, key),
            ).fetchone()
        if selected is None:
            raise ValueError("Unable to create or resolve the global library entry.")
        entry = dict(selected)
        if str(entry["id"]) == entry_id:
            stored_path = str(current_path)
            stored_relative = relative_path
            with db.connect(db_path) as connection:
                connection.execute(
                    """
                    UPDATE media_files
                    SET library_entry_id = ?, local_path = ?, library_relative_path = ?,
                        checksum = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (entry_id, stored_path, stored_relative, checksum, now, file_id),
                )
            return _asset_adoption_result(db_path, file_id=file_id, result={
                "adopted": True,
                "file_id": file_id,
                "blob_id": blob_id,
                "entry_id": entry_id,
                "presentation_key": key,
                "state": "active",
                "target_path": stored_path,
                "library_relative_path": stored_relative,
                "deduplicated": False,
                "hardlinked": hardlinked,
                "bytes_reclaimed": bytes_reclaimed,
            })

    if entry is not None:
        canonical_path = _lexical_path(Path(str(entry["local_path"])))
        _require_safe_path(canonical_path, Path(canonical_path.anchor), allow_missing=True)
        if entry["state"] != "active":
            raise ValueError("Inactive library content cannot be adopted as active.")
        if entry_content_changed:
            if current_path is None or not current_path.is_file():
                return {"adopted": False, "reason": "missing_revised_local_file", **row}
            _require_checksum(current_path, checksum)
            if not _same_file(current_path, canonical_path):
                _move_file(current_path, canonical_path)
            current_path = canonical_path
        else:
            if canonical_path.is_file():
                if current_path is not None and current_path.is_file() and current_path != canonical_path:
                    if _same_file(current_path, canonical_path):
                        current_path.unlink()
                        deduplicated = True
                    else:
                        _require_checksum(current_path, checksum)
                        _require_checksum(canonical_path, checksum)
                        current_path.unlink()
                        deduplicated = True
                        bytes_reclaimed = int(row.get("size_bytes") or 0)
                current_path = canonical_path
            elif current_path is not None and current_path.is_file():
                _require_checksum(current_path, checksum)
                _move_file(current_path, canonical_path)
                current_path = canonical_path
            else:
                return {"adopted": False, "reason": "missing_local_file", **row}

    stored_path = str(current_path) if current_path is not None else None
    stored_relative = entry.get("library_relative_path")
    with db.connect(db_path) as connection:
        connection.execute(
            """
            UPDATE media_files
            SET library_entry_id = ?, local_path = ?, library_relative_path = ?,
                checksum = ?, updated_at = ?
            WHERE id = ?
            """,
            (entry["id"], stored_path, stored_relative, checksum, now, file_id),
        )
    return _asset_adoption_result(db_path, file_id=file_id, result={
        "adopted": True,
        "file_id": file_id,
        "blob_id": blob_id,
        "entry_id": entry["id"],
        "presentation_key": key,
        "state": entry["state"],
        "target_path": stored_path,
        "library_relative_path": stored_relative,
        "deduplicated": deduplicated,
        "hardlinked": hardlinked,
        "bytes_reclaimed": bytes_reclaimed,
    })


def _asset_adoption_result(
    db_path: Path,
    *,
    file_id: int,
    result: dict[str, Any],
) -> dict[str, Any]:
    from mediagent.core import assets

    asset = assets.attach_media_file(db_path, file_id=file_id)
    return {**result, "asset_id": asset["id"]}


def scan_plan(db_path: Path) -> dict[str, Any]:
    rows = _downloaded_rows(db_path)
    files: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    trash_files_skipped = 0
    hash_cache: dict[tuple[int, int, int, int], tuple[str, int]] = {}
    for row in rows:
        raw_path = row.get("local_path")
        if not raw_path:
            missing.append({"file_id": row["id"], "reason": "missing_local_path"})
            continue
        path = _lexical_path(Path(str(raw_path)))
        _require_safe_path(path, Path(path.anchor), allow_missing=True)
        if _in_trash(path):
            trash_files_skipped += 1
            continue
        if not path.is_file():
            missing.append({"file_id": row["id"], "path": str(path), "reason": "missing_file"})
            continue
        stat = path.stat()
        physical_identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        checksum_and_size = hash_cache.get(physical_identity)
        if checksum_and_size is None:
            checksum_and_size = sha256_checksum(path)
            hash_cache[physical_identity] = checksum_and_size
        checksum, size_bytes = checksum_and_size
        if row.get("library_entry_id") and _normalized_checksum(row.get("checksum")) not in (None, checksum):
            raise ValueError(f"Content checksum changed for tracked library file: {path}")
        files.append(
            {
                **row,
                "path": str(path),
                "actual_checksum": checksum,
                "actual_size_bytes": size_bytes,
                "_physical_identity": physical_identity,
                "presentation_key": presentation_key(
                    platform=str(row["platform"]),
                    remote_id=str(row["remote_id"]),
                    file_key=str(row["file_key"]),
                    library_relative_path=row.get("library_relative_path"),
                    mime_type=row.get("mime_type"),
                ),
            }
        )

    canonical_by_group: dict[tuple[str, str], dict[str, Any]] = {}
    canonical_by_blob: dict[str, dict[str, Any]] = {}
    actions: list[dict[str, Any]] = []
    duplicate_paths: set[str] = set()
    hardlink_paths: set[str] = set()
    bytes_reclaimable = 0
    for item in sorted(files, key=lambda value: int(value["id"])):
        checksum = str(item["actual_checksum"])
        group = (checksum, str(item["presentation_key"]))
        canonical = canonical_by_group.setdefault(group, item)
        blob_canonical = canonical_by_blob.setdefault(checksum, item)
        action = "register"
        target = str(item["path"])
        canonical_path = str(canonical["path"])
        if target != canonical_path:
            action = "collapse"
            if target not in duplicate_paths:
                duplicate_paths.add(target)
                if not _same_file(Path(target), Path(canonical_path)):
                    bytes_reclaimable += int(item["actual_size_bytes"])
        elif str(item["presentation_key"]) != str(blob_canonical["presentation_key"]) and target != str(blob_canonical["path"]):
            blob_canonical_path = str(blob_canonical["path"])
            action = "hardlink_existing" if _same_file(Path(target), Path(blob_canonical_path)) else "hardlink"
            if action == "hardlink" and target not in hardlink_paths:
                hardlink_paths.add(target)
                bytes_reclaimable += int(item["actual_size_bytes"])
        actions.append(
            {
                "file_id": item["id"],
                "platform": item["platform"],
                "remote_id": item["remote_id"],
                "path": target,
                "checksum": checksum,
                "presentation_key": item["presentation_key"],
                "action": action,
                "canonical_path": canonical_path,
                "recorded_checksum": item.get("checksum"),
            }
        )

    checksum_groups = {item["actual_checksum"] for item in files}
    checksum_updates_required = sum(
        _normalized_checksum(item.get("checksum")) != item["actual_checksum"]
        for item in files
    )
    return {
        "summary": {
            "tracked_rows": len(rows),
            "files_hashed": len(files),
            "physical_files_hashed": len(hash_cache),
            "missing_files": len(missing),
            "trash_files_skipped": trash_files_skipped,
            "content_blobs": len(checksum_groups),
            "checksum_updates_required": checksum_updates_required,
            "duplicate_paths": len(duplicate_paths),
            "hardlink_candidates": len(hardlink_paths),
            "bytes_reclaimable": bytes_reclaimable,
        },
        "missing": missing,
        "actions": actions,
        "_files": files,
    }


def _suppress_inactive_media_file(
    db_path: Path,
    *,
    row: dict[str, Any],
    file_id: int,
    blob_id: str,
    checksum: str,
    current_path: Path | None,
    inactive_asset_id: str,
    inactive_state: str,
    inactive_path: str | None,
    updated_at: str,
) -> dict[str, Any]:
    if current_path is not None:
        try:
            current_path.lstat()
        except FileNotFoundError:
            pass
        else:
            _require_adoption_path(
                current_path,
                library_relative_path=str(row.get("library_relative_path") or ""),
                checksum=checksum,
            )
            current_path.unlink()
    with db.connect(db_path) as connection:
        connection.execute(
            """
            UPDATE media_files
            SET library_entry_id = NULL, local_path = NULL, status = 'skipped',
                file_health = ?, checksum = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                inactive_state,
                checksum,
                updated_at,
                file_id,
            ),
        )
    from mediagent.core import assets

    asset = assets.attach_media_item_to_inactive_asset(
        db_path,
        media_item_id=int(row["media_item_id"]),
        asset_id=inactive_asset_id,
    )
    return {
        "adopted": False,
        "suppressed": True,
        "reason": f"{inactive_state}_content_tombstone",
        "file_id": file_id,
        "blob_id": blob_id,
        "asset_id": asset["id"],
        "state": inactive_state,
        "entry_id": None,
        # A removed representation still has recoverable bytes, but the new
        # skipped source file must not claim ownership of that library entry.
        "target_path": inactive_path if inactive_state == "removed" else None,
        "library_relative_path": None,
        "deduplicated": True,
        "hardlinked": False,
        "bytes_reclaimed": int(row.get("size_bytes") or 0),
    }


def apply_scan_plan(db_path: Path, plan: dict[str, Any]) -> dict[str, Any]:
    for item in plan.get("_files", []):
        path = _lexical_path(Path(item["path"]))
        _require_safe_path(path, Path(path.anchor), allow_missing=False)
        info = path.stat()
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != item["_physical_identity"]:
            raise ValueError("Library content changed after planning. Repeat the scan.")
    db.initialize_database(db_path)
    adopted = 0
    collapsed = 0
    hardlinked = 0
    bytes_reclaimed = 0
    now = datetime.now(UTC).isoformat()
    for item in plan.get("_files", []):
        with db.connect(db_path) as connection:
            changed = connection.execute(
                """
                UPDATE media_files
                SET checksum = ?, size_bytes = ?, file_health = 'valid',
                    verified_at = ?, updated_at = ?
                WHERE id = ? AND status = 'downloaded' AND local_path = ?
                  AND checksum IS ? AND library_entry_id IS ?
                """,
                (
                    item["actual_checksum"],
                    item["actual_size_bytes"],
                    now,
                    now,
                    item["id"],
                    item["local_path"],
                    item["checksum"],
                    item["library_entry_id"],
                ),
            )
            if changed.rowcount != 1:
                raise ValueError("Library entry changed after planning. Repeat the scan.")
        result = adopt_media_file(db_path, file_id=int(item["id"]))
        if result.get("adopted"):
            adopted += 1
        if result.get("deduplicated"):
            collapsed += 1
        if result.get("hardlinked"):
            hardlinked += 1
        bytes_reclaimed += int(result.get("bytes_reclaimed") or 0)
    return {
        **{key: value for key, value in plan.items() if key != "_files"},
        "applied": {
            "rows_adopted": adopted,
            "paths_collapsed": collapsed,
            "paths_hardlinked": hardlinked,
            "bytes_reclaimed": bytes_reclaimed,
        },
    }


def legacy_trash_plan(db_path: Path, *, library_root: Path) -> dict[str, Any]:
    """Plan adoption of pre-v10 trash files as explicit removed entries.

    Older cleanup jobs moved scanner-visible files below ``.trash`` without
    updating SQLite.  This planner matches only downloaded rows whose recorded
    path is now missing, requires a valid recorded SHA-256 checksum, and hashes
    every path/size candidate before considering it safe to import.  Managed
    v10 trash and JMComic reconciliation backups are deliberately excluded.
    """

    root = library_root.resolve()
    trash_root = _lexical_path(root / ".trash")
    _require_safe_path(trash_root, root, allow_missing=True)
    rows = _downloaded_rows(db_path)
    missing: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    missing_rows_seen = 0
    for row in rows:
        raw_path = row.get("local_path")
        if not raw_path:
            missing_rows_seen += 1
            blocked.append({"file_id": row["id"], "reason": "missing_local_path"})
            continue
        path = Path(str(raw_path)).resolve()
        try:
            path_is_file = path.is_file()
        except OSError as exc:
            blocked.append(
                {
                    "file_id": row["id"],
                    "path": str(path),
                    "reason": "path_unreadable",
                    "error_type": type(exc).__name__,
                }
            )
            continue
        if path_is_file or _in_trash(path):
            continue
        missing_rows_seen += 1
        try:
            relative = path.relative_to(root)
        except ValueError:
            blocked.append(
                {
                    "file_id": row["id"],
                    "path": str(path),
                    "reason": "outside_library_root",
                }
            )
            continue
        checksum = _normalized_checksum(row.get("checksum"))
        size_bytes = int(row.get("size_bytes") or 0)
        if checksum is None or size_bytes <= 0:
            blocked.append(
                {
                    "file_id": row["id"],
                    "path": str(path),
                    "reason": "missing_content_identity",
                }
            )
            continue
        key = presentation_key(
            platform=str(row["platform"]),
            remote_id=str(row["remote_id"]),
            file_key=str(row["file_key"]),
            library_relative_path=row.get("library_relative_path") or relative.as_posix(),
            mime_type=row.get("mime_type"),
        )
        missing.append(
            {
                **row,
                "expected_path": str(path),
                "expected_relative": relative.as_posix(),
                "checksum": checksum,
                "size_bytes": size_bytes,
                "presentation_key": key,
                "candidates": [],
            }
        )

    candidate_summary = _index_legacy_trash_candidates(trash_root=trash_root, missing=missing)
    hash_cache: dict[tuple[int, int, int, int], tuple[str, int]] = {}
    ready: list[dict[str, Any]] = []
    for item in missing:
        valid_candidates: list[dict[str, Any]] = []
        rejected_candidates: list[str] = []
        for candidate in item["candidates"]:
            candidate_path = Path(str(candidate["path"]))
            physical_identity = (
                int(candidate["device"]),
                int(candidate["inode"]),
                int(candidate["size_bytes"]),
                int(candidate["mtime_ns"]),
            )
            checksum_and_size = hash_cache.get(physical_identity)
            if checksum_and_size is None:
                checksum_and_size = sha256_checksum(candidate_path)
                hash_cache[physical_identity] = checksum_and_size
            actual_checksum, actual_size = checksum_and_size
            if actual_checksum == item["checksum"] and actual_size == item["size_bytes"]:
                valid_candidates.append(candidate)
            else:
                rejected_candidates.append(str(candidate_path))
        if not valid_candidates:
            blocked.append(
                {
                    "file_id": item["id"],
                    "path": item["expected_path"],
                    "reason": "trash_candidate_not_found" if not item["candidates"] else "trash_checksum_mismatch",
                    "rejected_candidates": rejected_candidates,
                }
            )
            continue
        selected = max(valid_candidates, key=lambda value: (int(value["mtime_ns"]), str(value["path"])))
        ready.append(
            {
                **item,
                "selected_trash_path": str(selected["path"]),
                "valid_candidate_paths": sorted(str(value["path"]) for value in valid_candidates),
                "rejected_candidate_paths": sorted(rejected_candidates),
            }
        )

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in ready:
        grouped[(str(item["checksum"]), str(item["presentation_key"]))].append(item)

    actions: list[dict[str, Any]] = []
    with db.connect(db_path) as connection:
        for (checksum, key), group in sorted(grouped.items()):
            canonical = min(group, key=lambda value: int(value["id"]))
            existing = connection.execute(
                """
                SELECT le.id, le.state, le.local_path, le.library_relative_path, le.trash_path
                FROM library_entries le
                JOIN content_blobs cb ON cb.id = le.content_blob_id
                WHERE cb.checksum = ? AND le.presentation_key = ?
                """,
                (checksum, key),
            ).fetchone()
            reserved = connection.execute(
                "SELECT id, state FROM library_entries WHERE local_path = ?",
                (canonical["expected_path"],),
            ).fetchone()
            if existing is not None and str(existing["state"]) != "removed":
                blocked.extend(
                    {
                        "file_id": item["id"],
                        "path": item["expected_path"],
                        "reason": "active_identity_conflict",
                        "library_entry_id": existing["id"],
                    }
                    for item in group
                )
                continue
            if reserved is not None and (existing is None or str(reserved["id"]) != str(existing["id"])):
                blocked.extend(
                    {
                        "file_id": item["id"],
                        "path": item["expected_path"],
                        "reason": "original_path_reserved",
                        "library_entry_id": reserved["id"],
                    }
                    for item in group
                )
                continue

            selected_paths = {
                str(item["selected_trash_path"])
                for item in group
            }
            all_valid_paths = {
                candidate
                for item in group
                for candidate in item["valid_candidate_paths"]
            }
            existing_trash_path = (
                Path(str(existing["trash_path"])).resolve()
                if existing is not None and existing["trash_path"]
                else None
            )
            selected_trash_path = max(
                selected_paths,
                key=lambda value: (Path(value).stat().st_mtime_ns, value),
            )
            if existing_trash_path is not None and existing_trash_path.is_file():
                existing_checksum, existing_size = sha256_checksum(existing_trash_path)
                if existing_checksum != checksum or existing_size != int(canonical["size_bytes"]):
                    blocked.extend(
                        {
                            "file_id": item["id"],
                            "path": item["expected_path"],
                            "reason": "existing_removed_content_conflict",
                            "library_entry_id": existing["id"],
                        }
                        for item in group
                    )
                    continue
                selected_trash_path = str(existing_trash_path)
            identity_digest = hashlib.sha256(f"{checksum}\0{key}".encode("utf-8")).hexdigest()[:32]
            actions.append(
                {
                    "action": "attach_removed" if existing is not None else "import_removed",
                    "entry_id": str(existing["id"]) if existing is not None else f"entry_legacy_{identity_digest}",
                    "removal_id": f"rmv_legacy_{identity_digest}",
                    "checksum": checksum,
                    "size_bytes": int(canonical["size_bytes"]),
                    "mime_type": canonical.get("mime_type"),
                    "presentation_key": key,
                    "original_path": (
                        str(existing["local_path"])
                        if existing is not None
                        else str(canonical["expected_path"])
                    ),
                    "library_relative_path": (
                        existing["library_relative_path"]
                        if existing is not None
                        else canonical.get("library_relative_path") or canonical["expected_relative"]
                    ),
                    "trash_path": selected_trash_path,
                    "source_file_ids": sorted(int(item["id"]) for item in group),
                    "source_original_paths": sorted(str(item["expected_path"]) for item in group),
                    "duplicate_candidate_paths": sorted(all_valid_paths - {selected_trash_path}),
                }
            )

    conflicted_entries: set[str] = set()
    for field, reason in (
        ("original_path", "planned_original_path_conflict"),
        ("trash_path", "planned_trash_path_conflict"),
    ):
        actions_by_path: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for action in actions:
            actions_by_path[str(action[field])].append(action)
        for path, path_actions in actions_by_path.items():
            if len(path_actions) < 2:
                continue
            for action in path_actions:
                conflicted_entries.add(str(action["entry_id"]))
                blocked.extend(
                    {
                        "file_id": file_id,
                        "path": path,
                        "reason": reason,
                    }
                    for file_id in action["source_file_ids"]
                )
    if conflicted_entries:
        actions = [action for action in actions if str(action["entry_id"]) not in conflicted_entries]

    duplicate_candidates = sum(len(action["duplicate_candidate_paths"]) for action in actions)
    summary = {
        "tracked_rows": len(rows),
        "missing_rows": missing_rows_seen,
        "candidate_files_scanned": candidate_summary["candidate_files_scanned"],
        "candidate_files_hashed": len(hash_cache),
        "source_rows_importable": sum(len(action["source_file_ids"]) for action in actions),
        "removed_entries_importable": len(actions),
        "duplicate_candidates_retained": duplicate_candidates,
        "blocked_rows": len(blocked),
        "bytes_represented": sum(int(action["size_bytes"]) for action in actions),
    }
    return {
        "summary": summary,
        "actions": actions,
        "blocked": blocked,
        "trash_root": str(trash_root),
    }


def apply_legacy_trash_plan(db_path: Path, plan: dict[str, Any]) -> dict[str, Any]:
    """Atomically import a complete, unblocked legacy-trash plan."""

    blocked = plan.get("blocked") or []
    if blocked:
        raise ValueError("Legacy trash reconciliation is blocked; review the dry-run report.")
    actions = list(plan.get("actions") or [])
    trash_root = _lexical_path(Path(str(plan.get("trash_root") or "")))
    if trash_root.name != ".trash":
        raise ValueError("Legacy trash plan has an invalid trash root.")
    library_root = trash_root.parent
    _require_safe_path(trash_root, library_root, allow_missing=False)
    for action in actions:
        trash_path = _lexical_path(Path(str(action["trash_path"])))
        original_paths = [
            _lexical_path(Path(str(value)))
            for value in action.get("source_original_paths", [])
        ]
        if not original_paths:
            raise ValueError("Legacy trash plan has no source paths.")
        for original_path in original_paths:
            _require_safe_path(original_path, library_root, allow_missing=True)
        _require_safe_regular_content(
            trash_path,
            trash_root,
            str(action["checksum"]),
        )
        if trash_path.stat().st_size != int(action["size_bytes"]):
            raise ValueError(f"Legacy trash content changed after planning: {trash_path}")

    now = datetime.now(UTC).isoformat()
    source_rows_linked = 0
    entries_imported = 0
    linked_file_ids: list[int] = []
    with db.connect(db_path) as connection:
        for action in actions:
            checksum = str(action["checksum"])
            blob_id = f"blob_{checksum.removeprefix('sha256:')}"
            connection.execute(
                """
                INSERT INTO content_blobs (id, checksum, size_bytes, mime_type, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(checksum) DO UPDATE SET updated_at = excluded.updated_at
                """,
                (blob_id, checksum, action["size_bytes"], action.get("mime_type"), now, now),
            )
            blob = connection.execute("SELECT id FROM content_blobs WHERE checksum = ?", (checksum,)).fetchone()
            stored_blob = connection.execute(
                "SELECT size_bytes FROM content_blobs WHERE id = ?",
                (blob["id"],),
            ).fetchone()
            if int(stored_blob["size_bytes"]) not in (0, int(action["size_bytes"])):
                raise ValueError("Legacy trash checksum identity has conflicting file sizes.")
            existing = connection.execute(
                """
                SELECT id, state, trash_path FROM library_entries
                WHERE content_blob_id = ? AND presentation_key = ?
                """,
                (blob["id"], action["presentation_key"]),
            ).fetchone()
            if existing is not None and str(existing["state"]) != "removed":
                raise ValueError("Legacy trash identity became active after planning.")
            entry_id = str(existing["id"]) if existing is not None else str(action["entry_id"])
            trash_path = str(action["trash_path"])
            if existing is None:
                connection.execute(
                    """
                    INSERT INTO library_entries (
                        id, content_blob_id, presentation_key, state, local_path,
                        library_relative_path, trash_path, removed_at, created_at, updated_at
                    ) VALUES (?, ?, ?, 'removed', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry_id,
                        blob["id"],
                        action["presentation_key"],
                        action["original_path"],
                        action.get("library_relative_path"),
                        trash_path,
                        now,
                        now,
                        now,
                    ),
                )
                entries_imported += 1
            elif str(existing["trash_path"] or "") != trash_path:
                connection.execute(
                    """
                    UPDATE library_entries
                    SET trash_path = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (trash_path, now, entry_id),
                )
            metadata = {
                "import_kind": "legacy_trash",
                "source_file_ids": action["source_file_ids"],
                "source_original_paths": action["source_original_paths"],
                "duplicate_candidate_paths": action["duplicate_candidate_paths"],
            }
            connection.execute(
                """
                INSERT OR IGNORE INTO library_operations (
                    id, operation_type, library_entry_id, state, original_path,
                    target_path, reason, metadata_json, created_at, completed_at
                ) VALUES (?, 'remove', ?, 'completed', ?, ?, 'legacy trash import', ?, ?, ?)
                """,
                (
                    action["removal_id"],
                    entry_id,
                    action["original_path"],
                    trash_path,
                    json.dumps(metadata, sort_keys=True),
                    now,
                    now,
                ),
            )
            file_ids = [int(value) for value in action["source_file_ids"]]
            linked_file_ids.extend(file_ids)
            placeholders = ",".join("?" for _ in file_ids)
            connection.execute(
                f"""
                UPDATE media_files
                SET library_entry_id = ?, local_path = ?,
                    library_relative_path = ?, file_health = 'valid',
                    verified_at = ?, updated_at = ?
                WHERE id IN ({placeholders})
                """,
                (
                    entry_id,
                    trash_path,
                    action.get("library_relative_path"),
                    now,
                    now,
                    *file_ids,
                ),
            )
            source_rows_linked += len(file_ids)
    from mediagent.core import assets

    for file_id in linked_file_ids:
        assets.attach_inactive_media_file(db_path, file_id=file_id)
    return {
        **plan,
        "applied": {
            "removed_entries_imported": entries_imported,
            "source_rows_linked": source_rows_linked,
            "files_moved": 0,
            "duplicate_candidates_retained": sum(
                len(action["duplicate_candidate_paths"])
                for action in actions
            ),
        },
    }


def _index_legacy_trash_candidates(*, trash_root: Path, missing: list[dict[str, Any]]) -> dict[str, int]:
    if not trash_root.is_dir() or not missing:
        return {"candidate_files_scanned": 0}
    full_paths: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    short_paths: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]]] = defaultdict(list)
    full_depths: set[int] = set()
    short_depths: dict[str, set[int]] = defaultdict(set)
    platforms: set[str] = set()
    for item in missing:
        relative_parts = Path(str(item["expected_relative"])).parts
        full_paths[relative_parts].append(item)
        full_depths.add(len(relative_parts))
        platform = str(item["platform"])
        platforms.add(platform)
        if relative_parts and relative_parts[0].lower() == platform.lower() and len(relative_parts) > 1:
            short = relative_parts[1:]
            short_paths[(platform, short)].append(item)
            short_depths[platform].add(len(short))

    files_scanned = 0
    excluded_roots = {"mediagent", "mediagent-jmcomic-reconcile"}
    for directory, directories, files in os.walk(trash_root, followlinks=False):
        directory_path = Path(directory)
        relative_directory = directory_path.relative_to(trash_root)
        root_bucket = relative_directory.parts[0] if relative_directory.parts else ""
        if root_bucket in excluded_roots:
            directories[:] = []
            continue
        for name in files:
            raw_candidate = directory_path / name
            try:
                metadata = raw_candidate.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(metadata.st_mode):
                continue
            candidate = raw_candidate.resolve()
            try:
                candidate.relative_to(trash_root)
            except ValueError:
                continue
            files_scanned += 1
            relative_candidate = (relative_directory / name).parts
            matches: dict[int, dict[str, Any]] = {}
            for depth in full_depths:
                if len(relative_candidate) >= depth:
                    for item in full_paths.get(relative_candidate[-depth:], []):
                        matches[int(item["id"])] = item
            for platform in platforms:
                if not _legacy_provider_bucket(root_bucket, platform):
                    continue
                for depth in short_depths.get(platform, set()):
                    if len(relative_candidate) >= depth:
                        for item in short_paths.get((platform, relative_candidate[-depth:]), []):
                            matches[int(item["id"])] = item
            for item in matches.values():
                if int(item["size_bytes"]) != int(metadata.st_size):
                    continue
                item["candidates"].append(
                    {
                        "path": str(candidate),
                        "device": metadata.st_dev,
                        "inode": metadata.st_ino,
                        "size_bytes": metadata.st_size,
                        "mtime_ns": metadata.st_mtime_ns,
                    }
                )
    return {"candidate_files_scanned": files_scanned}


def _legacy_provider_bucket(bucket: str, platform: str) -> bool:
    lowered_bucket = bucket.lower()
    lowered_platform = platform.lower()
    return lowered_bucket == lowered_platform or any(
        lowered_bucket.startswith(f"{lowered_platform}{separator}")
        for separator in ("-", "_", ".")
    )


def resolve_entry(
    db_path: Path,
    *,
    entry_id: str | None = None,
    path: Path | None = None,
) -> dict[str, Any] | None:
    db.initialize_database(db_path)
    with db.connect(db_path) as connection:
        row = None
        if entry_id:
            row = connection.execute(
                "SELECT * FROM library_entries WHERE id = ?",
                (entry_id,),
            ).fetchone()
        elif path is not None:
            resolved = str(path.resolve())
            row = connection.execute(
                "SELECT * FROM library_entries WHERE local_path = ? OR trash_path = ?",
                (resolved, resolved),
            ).fetchone()
            if row is None:
                media_file = connection.execute(
                    "SELECT id, checksum, size_bytes FROM media_files WHERE local_path = ? ORDER BY id LIMIT 1",
                    (resolved,),
                ).fetchone()
                if media_file:
                    file_id = int(media_file["id"])
                    if not _normalized_checksum(media_file["checksum"]) and path.is_file():
                        checksum, size_bytes = sha256_checksum(path)
                        connection.execute(
                            "UPDATE media_files SET checksum = ?, size_bytes = ? WHERE id = ?",
                            (checksum, size_bytes, file_id),
                        )
    if row is not None:
        return _entry_details(db_path, str(row["id"]))
    if path is not None:
        with db.connect(db_path) as connection:
            media_file = connection.execute(
                "SELECT id FROM media_files WHERE local_path = ? ORDER BY id LIMIT 1",
                (str(path.resolve()),),
            ).fetchone()
        if media_file:
            adoption = adopt_media_file(db_path, file_id=int(media_file["id"]))
            if adoption.get("adopted"):
                return _entry_details(db_path, str(adoption["entry_id"]))
    return None


def resolve_removal_entry(db_path: Path, removal_id: str) -> dict[str, Any] | None:
    operation = _operation(db_path, removal_id)
    if operation is None or operation["operation_type"] != "remove":
        return None
    return _entry_details(db_path, str(operation["library_entry_id"]))


def remove_entry(
    db_path: Path,
    *,
    entry_id: str,
    library_root: Path,
    reason: str | None = None,
    external_ref: str | None = None,
) -> dict[str, Any]:
    entry = _entry_details(db_path, entry_id)
    if entry is None:
        raise ValueError(f"Unknown library entry: {entry_id}")
    if entry["state"] == "removed":
        operation = _latest_operation(db_path, entry_id=entry_id, operation_type="remove")
        return {
            "changed": False,
            "result": "already_removed",
            "entry": entry,
            "removal_id": operation["id"] if operation else None,
        }
    if entry["state"] == "purged":
        raise ValueError("A permanently purged library entry cannot be removed or restored.")
    if entry["state"] != "active":
        raise ValueError("Only an active library entry can be removed.")

    root = library_root.expanduser().resolve()
    source = _lexical_path(Path(str(entry["local_path"])))
    _require_safe_path(source, root, allow_missing=True)
    planned = _latest_operation(db_path, entry_id=entry_id, operation_type="remove")
    if planned and planned["state"] == "planned" and planned.get("target_path"):
        namespace = _lexical_path(managed_trash_path(root))
        _require_safe_path(namespace, root, allow_missing=True)
        planned_source = _lexical_path(Path(str(planned.get("original_path") or "")))
        planned_target = _lexical_path(Path(str(planned["target_path"])))
        if planned_source != source:
            raise ValueError("Remove recovery journal does not match the managed source path.")
        _require_safe_path(planned_target, namespace, allow_missing=True)
        if planned_target != namespace / planned["id"] / source.relative_to(root):
            raise ValueError("Remove recovery journal does not match the managed trash path.")
        ready = planned_target.exists()
        if source.exists() or not ready:
            _require_safe_regular_content(source, root, str(entry["checksum"]))
        if ready:
            _require_safe_regular_content(planned_target, namespace, str(entry["checksum"]))
        _transition_entry(
            db_path, entry=entry, operation_id=str(planned["id"]),
            source=source, target=planned_target, target_ready=ready,
        )
        return {
            "changed": True,
            "result": "recovered_removed",
            "removal_id": planned["id"],
            "original_path": str(source),
            "trash_path": str(planned_target),
            "entry": _entry_details(db_path, entry_id),
        }
    _require_safe_regular_content(source, root, str(entry["checksum"]))
    trash_namespace = Path(str(prepare_managed_trash(library_root)["managed_path"]))
    operation_id = f"rmv_{uuid.uuid4().hex}"
    relative = _safe_relative_path(entry, source=source, library_root=library_root)
    trash = _lexical_path(trash_namespace / operation_id / relative)
    _require_safe_path(trash, trash_namespace, allow_missing=True)
    now = datetime.now(UTC).isoformat()
    with db.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO library_operations (
                id, operation_type, library_entry_id, state, original_path,
                target_path, reason, external_ref, metadata_json, created_at
            ) VALUES (?, 'remove', ?, 'planned', ?, ?, ?, ?, '{}', ?)
            """,
            (operation_id, entry_id, str(source), str(trash), reason, external_ref, now),
        )
    _transition_entry(
        db_path, entry=entry, operation_id=operation_id,
        source=source, target=trash, target_ready=False,
    )
    return {
        "changed": True,
        "result": "removed",
        "removal_id": operation_id,
        "original_path": str(source),
        "trash_path": str(trash),
        "entry": _entry_details(db_path, entry_id),
    }


def restore_entry(
    db_path: Path,
    *,
    removal_id: str | None = None,
    entry_id: str | None = None,
) -> dict[str, Any]:
    removal: dict[str, Any] | None = None
    if removal_id:
        removal = _operation(db_path, removal_id)
        if removal is None or removal["operation_type"] != "remove":
            raise ValueError(f"Unknown removal: {removal_id}")
        entry_id = str(removal["library_entry_id"])
    if not entry_id:
        raise ValueError("Provide removal_id or entry_id.")
    entry = _entry_details(db_path, entry_id)
    if entry is None:
        raise ValueError(f"Unknown library entry: {entry_id}")
    if entry["state"] == "active":
        return {"changed": False, "result": "already_active", "entry": entry, "removal_id": removal_id}
    if entry["state"] == "purged":
        raise ValueError("A permanently purged library entry cannot be restored.")
    if entry["state"] != "removed":
        raise ValueError("Only a removed library entry can be restored.")
    if removal is not None:
        current_trash = _lexical_path(Path(str(entry.get("trash_path") or "")))
        removal_target = _lexical_path(Path(str(removal.get("target_path") or "")))
        if current_trash != removal_target:
            raise ValueError("Removal identifier is stale for the entry's current removed state.")

    source = _lexical_path(Path(str(entry["trash_path"]))) if entry.get("trash_path") else None
    target = _lexical_path(Path(str(entry["local_path"])))
    checksum = str(entry["checksum"])
    if source is None:
        raise FileNotFoundError(str(target))
    root, namespace = _managed_boundaries_from_trash_path(source)
    _require_safe_path(target, root, allow_missing=True)
    _require_safe_path(source, namespace, allow_missing=True)
    target_ready = target.exists()
    if target_ready:
        _require_safe_regular_content(target, root, checksum)
    if source.exists():
        _require_safe_regular_content(source, namespace, checksum)
    elif not target_ready:
        raise FileNotFoundError(str(source))

    operation_id = f"rst_{uuid.uuid4().hex}"
    _transition_entry(
        db_path, entry=entry, operation_id=operation_id, removal_id=removal_id,
        source=source, target=target, target_ready=target_ready,
    )
    return {
        "changed": True,
        "result": "restored",
        "restore_id": operation_id,
        "removal_id": removal_id,
        "restored_path": str(target),
        "entry": _entry_details(db_path, entry_id),
    }


def rename_entry(
    db_path: Path,
    *,
    entry_id: str,
    name: str,
    external_ref: str | None = None,
    library_root: Path | None = None,
    revalidate: Callable[[sqlite3.Connection], None] | None = None,
) -> dict[str, Any]:
    entry = _entry_details(db_path, entry_id)
    if entry is None:
        raise ValueError(f"Unknown library entry: {entry_id}")
    if entry["state"] != "active":
        raise ValueError("Removed library entries must be restored before rename.")
    source = _lexical_path(Path(str(entry["local_path"])))
    root = library_root.resolve() if library_root else Path(source.anchor)
    _require_safe_path(source, root, allow_missing=True)
    filename, display_name = _renamed_filename(source, name)
    target = source.with_name(filename)
    _require_safe_path(target, root, allow_missing=True)
    if target == source:
        return {"changed": False, "result": "already_named", "entry": entry}
    content_changed = source.suffix.lower() == ".cbz"
    if source.exists():
        _require_safe_regular_content(source, root, str(entry["checksum"]))
    planned = _latest_operation(db_path, entry_id=entry_id, operation_type="rename")
    if (
        revalidate is None and planned
        and planned["state"] == "planned"
        and planned.get("target_path")
        and _lexical_path(Path(str(planned.get("original_path") or ""))) == source
        and _lexical_path(Path(str(planned["target_path"]))) == target
        and target.is_file()
    ):
        if content_changed:
            _require_cbz_title(target, display_name)
        else:
            _require_checksum(target, str(entry["checksum"]))
        if source.is_file() and not _same_file(source, target):
            source.unlink()
        return _complete_rename(
            db_path,
            entry=entry,
            entry_id=entry_id,
            operation_id=str(planned["id"]),
            source=source,
            target=target,
            display_name=display_name,
            content_changed=content_changed,
            completed_at=datetime.now(UTC).isoformat(),
            recovered=True,
        )
    if not source.is_file():
        raise FileNotFoundError(str(source))
    if target.exists():
        raise FileExistsError(str(target))
    with db.connect(db_path) as connection:
        reserved = connection.execute(
            "SELECT id FROM library_entries WHERE local_path = ? AND id != ?",
            (str(target), entry_id),
        ).fetchone()
    if reserved is not None:
        raise FileExistsError(str(target))

    operation_id = f"ren_{uuid.uuid4().hex}"
    now = datetime.now(UTC).isoformat()
    with db.connect(db_path) as connection:
        if revalidate is not None:
            # Hashing can take seconds. Recheck consent under the same writer
            # lock that records the intent, before touching either filename.
            connection.execute("BEGIN IMMEDIATE")
            revalidate(connection)
            if not connection.execute(
                "SELECT 1 FROM library_entries WHERE id=? AND local_path=? AND content_blob_id=? AND state='active'",
                (entry_id, str(source), entry["content_blob_id"]),
            ).fetchone():
                raise ValueError("revision_conflict")
        connection.execute(
            """
            INSERT INTO library_operations (
                id, operation_type, library_entry_id, state, original_path,
                target_path, external_ref, metadata_json, created_at
            ) VALUES (?, 'rename', ?, 'planned', ?, ?, ?, ?, ?)
            """,
            (
                operation_id,
                entry_id,
                str(source),
                str(target),
                external_ref,
                json.dumps({"display_name": display_name}, sort_keys=True),
                now,
            ),
        )

    try:
        if content_changed:
            _rewrite_cbz_title(source=source, target=target, title=display_name)
            source.unlink()
        else:
            _rename_exclusive(source, target)
    except Exception as exc:
        # Keep a recoverable plan whenever publication may have succeeded.
        if isinstance(exc, FileExistsError) or (source.is_file() and not target.exists()):
            with db.connect(db_path) as connection:
                connection.execute(
                    "UPDATE library_operations SET state='failed', completed_at=? WHERE id=?",
                    (datetime.now(UTC).isoformat(), operation_id),
                )
        if isinstance(exc, (BadZipFile, ElementTree.ParseError)):
            raise ValueError("Invalid managed comic archive.") from None
        raise
    return _complete_rename(
        db_path,
        entry=entry,
        entry_id=entry_id,
        operation_id=operation_id,
        source=source,
        target=target,
        display_name=display_name,
        content_changed=content_changed,
        completed_at=now,
        recovered=False,
    )


def _transition_entry(
    db_path: Path,
    *,
    entry: dict[str, Any],
    operation_id: str,
    source: Path,
    target: Path,
    target_ready: bool,
    removal_id: str | None = None,
) -> None:
    """Commit an entry and its Asset together, compensating a failed file move."""

    from mediagent.core import assets

    if source == target:
        raise ValueError("A library entry cannot be its own trash path.")
    entry_id = entry["id"]
    restoring = entry["state"] == "removed"
    now = datetime.now(UTC).isoformat()
    moved = False
    duplicate_removed = False
    try:
        with db.connect(db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                """
                UPDATE library_entries
                SET state = ?, trash_path = ?, removed_at = ?, updated_at = ?
                WHERE id = ? AND state = ? AND local_path = ? AND trash_path IS ?
                  AND content_blob_id = ?
                """,
                (
                    "active" if restoring else "removed",
                    None if restoring else str(target), None if restoring else now, now,
                    entry_id, entry["state"], entry["local_path"], entry["trash_path"],
                    entry["content_blob_id"],
                ),
            )
            if changed.rowcount != 1:
                raise ValueError("Library entry changed during the requested operation.")
            connection.execute(
                "UPDATE media_files SET local_path = ?, updated_at = ? WHERE library_entry_id = ?",
                (str(target), now, entry_id),
            )
            assets.refresh_entry_in_transaction(connection, entry_id, now=now)
            if restoring:
                connection.execute(
                    """
                    INSERT INTO library_operations (
                        id, operation_type, library_entry_id, state, original_path,
                        target_path, metadata_json, created_at, completed_at
                    ) VALUES (?, 'restore', ?, 'completed', ?, ?, ?, ?, ?)
                    """,
                    (operation_id, entry_id, str(source), str(target),
                     json.dumps({"removal_id": removal_id}), now, now),
                )
            else:
                connection.execute(
                    "UPDATE library_operations SET state = 'completed', completed_at = ? WHERE id = ?",
                    (now, operation_id),
                )
            # The SQL write lock may have been held by another operation.
            # Recheck the paths before moving bytes or discarding a duplicate.
            _require_safe_path(source, Path(source.anchor), allow_missing=target_ready)
            _require_safe_path(target, Path(target.anchor), allow_missing=not target_ready)
            if target_ready:
                if source.exists():
                    _require_safe_regular_content(target, Path(target.anchor), entry["checksum"])
                    _require_safe_regular_content(source, Path(source.anchor), entry["checksum"])
                    source.unlink()
                    duplicate_removed = True
            else:
                if target.exists() or target.is_symlink():
                    raise FileExistsError(str(target))
                _move_file(source, target)
                moved = True
    except Exception:
        if moved or duplicate_removed:
            if source.exists() or source.is_symlink():
                raise RuntimeError("Library rollback path is occupied. The verified destination was retained.")
            if moved:
                _move_file(target, source)
            else:
                shutil.copy2(target, source)
        raise


def _complete_rename(
    db_path: Path,
    *,
    entry: dict[str, Any],
    entry_id: str,
    operation_id: str,
    source: Path,
    target: Path,
    display_name: str,
    content_changed: bool,
    completed_at: str,
    recovered: bool,
) -> dict[str, Any]:
    checksum, size_bytes = sha256_checksum(target)
    relative = Path(str(entry.get("library_relative_path") or source.name))
    renamed_relative = (relative.parent / target.name).as_posix()
    blob_id = f"blob_{checksum.removeprefix('sha256:')}"
    with db.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO content_blobs (id, checksum, size_bytes, mime_type, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(checksum) DO UPDATE SET updated_at = excluded.updated_at
            """,
            (blob_id, checksum, size_bytes, entry.get("mime_type"), completed_at, completed_at),
        )
        blob = connection.execute("SELECT id FROM content_blobs WHERE checksum = ?", (checksum,)).fetchone()
        connection.execute(
            """
            UPDATE library_entries
            SET content_blob_id = ?, local_path = ?, library_relative_path = ?,
                display_name_override = ?, updated_at = ?
            WHERE id = ?
            """,
            (blob["id"], str(target), renamed_relative, display_name, completed_at, entry_id),
        )
        connection.execute(
            """
            UPDATE media_files
            SET file_key = CASE WHEN file_key = ? THEN ? ELSE file_key END,
                local_path = ?, library_relative_path = ?, checksum = ?,
                size_bytes = ?, updated_at = ?
            WHERE library_entry_id = ?
            """,
            (
                f"local:{source}",
                f"local:{target}",
                str(target),
                renamed_relative,
                checksum,
                size_bytes,
                completed_at,
                entry_id,
            ),
        )
        connection.execute(
            "UPDATE library_operations SET state = 'completed', completed_at = ? WHERE id = ?",
            (completed_at, operation_id),
        )
        if db._table_exists(connection, "member_entries"):
            connection.execute("""
                UPDATE works SET revision=revision+1 WHERE id IN (
                    SELECT m.work_id FROM member_entries e JOIN work_members m ON m.id=e.member_id
                    WHERE e.entry_id=? AND e.role!='retired' AND m.state!='purged'
                )
            """, (entry_id,))
    return {
        "changed": True,
        "result": "renamed",
        "rename_id": operation_id,
        "old_path": str(source),
        "new_path": str(target),
        "content_changed": content_changed,
        "recovered": recovered,
        "entry": _entry_details(db_path, entry_id),
    }


def _media_file_row(db_path: Path, file_id: int) -> dict[str, Any] | None:
    with db.connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT mf.*, mi.platform, mi.remote_id
            FROM media_files mf
            JOIN media_items mi ON mi.id = mf.media_item_id
            WHERE mf.id = ?
            """,
            (file_id,),
        ).fetchone()
    return dict(row) if row else None


def _entry_details(db_path: Path, entry_id: str) -> dict[str, Any] | None:
    with db.connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT le.*, cb.checksum, cb.size_bytes, cb.mime_type,
                   ar.asset_id, COUNT(mf.id) AS source_file_count
            FROM library_entries le
            JOIN content_blobs cb ON cb.id = le.content_blob_id
            LEFT JOIN media_files mf ON mf.library_entry_id = le.id
            LEFT JOIN asset_representations ar ON ar.library_entry_id = le.id
            WHERE le.id = ?
            GROUP BY le.id
            """,
            (entry_id,),
        ).fetchone()
    return dict(row) if row else None


def _operation(db_path: Path, operation_id: str) -> dict[str, Any] | None:
    with db.connect(db_path) as connection:
        row = connection.execute(
            "SELECT * FROM library_operations WHERE id = ?",
            (operation_id,),
        ).fetchone()
    return dict(row) if row else None


def _latest_operation(db_path: Path, *, entry_id: str, operation_type: str) -> dict[str, Any] | None:
    with db.connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT * FROM library_operations
            WHERE library_entry_id = ? AND operation_type = ?
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (entry_id, operation_type),
        ).fetchone()
    return dict(row) if row else None


def _downloaded_rows(db_path: Path) -> list[dict[str, Any]]:
    with db.connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT mf.*, mi.platform, mi.remote_id
            FROM media_files mf
            JOIN media_items mi ON mi.id = mf.media_item_id
            WHERE mf.status = 'downloaded' AND mf.local_path IS NOT NULL
            ORDER BY mf.id
            """
        ).fetchall()
    return [dict(row) for row in rows]


def _active_blob_path(db_path: Path, *, blob_id: str, checksum: str, exclude: Path) -> Path | None:
    with db.connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT local_path FROM library_entries
            WHERE content_blob_id = ? AND state = 'active'
            ORDER BY created_at, id
            """,
            (blob_id,),
        ).fetchall()
    for row in rows:
        path = _lexical_path(Path(str(row["local_path"])))
        if path == exclude:
            continue
        try:
            _require_safe_regular_content(path, Path(path.anchor), checksum)
        except (ValueError, OSError):
            # A broken projection must never replace a good incoming file.
            continue
        return path
    return None


def _normalized_checksum(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if not text.startswith("sha256:") or len(text) != len("sha256:") + 64:
        return None
    digest = text.removeprefix("sha256:")
    if any(character not in "0123456789abcdef" for character in digest):
        return None
    return text


def _require_checksum(path: Path, expected: str) -> None:
    actual, _ = sha256_checksum(path)
    if actual != expected:
        raise ValueError(f"Content checksum changed for tracked library file: {path}")


def _require_adoption_path(
    path: Path,
    *,
    library_relative_path: str,
    checksum: str,
) -> None:
    """Validate a downloaded path using its persisted relative library identity."""

    candidate = _lexical_path(path)
    relative = Path(library_relative_path)
    if (
        not library_relative_path
        or relative.is_absolute()
        or any(part in {"", ".", ".."} for part in relative.parts)
        or len(candidate.parents) < len(relative.parts)
    ):
        raise ValueError("Downloaded content has no safe managed library path.")
    root = candidate.parents[len(relative.parts) - 1]
    if candidate != _lexical_path(root / relative):
        raise ValueError("Downloaded content path does not match its library identity.")
    _require_safe_regular_content(candidate, root, checksum)


def _require_safe_regular_content(path: Path, boundary: Path, checksum: str) -> None:
    _require_safe_path(path, boundary, allow_missing=False)
    try:
        metadata = path.lstat()
    except FileNotFoundError as exc:
        raise ValueError("Managed content is missing or is not a regular file.") from exc
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError("Managed content is missing or is not a regular file.")
    _require_checksum(path, checksum)


def _managed_boundaries_from_trash_path(path: Path) -> tuple[Path, Path]:
    lexical = _lexical_path(path)
    parts = lexical.parts
    marker = MANAGED_TRASH_DIRECTORY.parts
    for index in range(len(parts) - len(marker)):
        if parts[index : index + len(marker)] == marker:
            root = Path(*parts[:index])
            namespace = root / MANAGED_TRASH_DIRECTORY
            _require_safe_path(namespace, root, allow_missing=True)
            _require_safe_path(lexical, namespace, allow_missing=True)
            return root, namespace
    for index, part in enumerate(parts):
        if part == ".trash":
            root = Path(*parts[:index])
            namespace = root / ".trash"
            _require_safe_path(lexical, namespace, allow_missing=True)
            return root, namespace
    raise ValueError("Removed content is outside a recognized library trash namespace.")


def _require_cbz_title(path: Path, expected: str) -> None:
    try:
        with ZipFile(path, "r") as archive:
            root = ElementTree.fromstring(archive.read("ComicInfo.xml"))
    except (BadZipFile, KeyError, OSError, ElementTree.ParseError) as exc:
        raise ValueError(f"CBZ rename recovery found an invalid ComicInfo.xml: {path}") from exc
    actual = root.findtext("Title")
    if actual != expected:
        raise ValueError(f"CBZ rename recovery title does not match the requested name: {path}")


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except FileNotFoundError:
        return False


def _replace_with_hardlink(*, source: Path, target: Path) -> bool:
    if _same_file(source, target):
        return False
    temporary = target.with_name(f".mediagent-link-{uuid.uuid4().hex}.partial")
    try:
        os.link(source, temporary)
        os.replace(temporary, target)
        return True
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        if exc.errno in {errno.EXDEV, errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.EOPNOTSUPP}:
            return False
        raise


def _move_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(source, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        temporary = target.with_name(f".mediagent-move-{uuid.uuid4().hex}.partial")
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, target)
            source.unlink()
        finally:
            temporary.unlink(missing_ok=True)


def _directory_status(path: Path) -> dict[str, Any]:
    exists = path.exists() or path.is_symlink()
    result: dict[str, Any] = {
        "exists": exists,
        "is_directory": path.is_dir() if exists else False,
        "is_symlink": path.is_symlink() or path.is_junction(),
        "writable": os.access(path, os.W_OK) if exists else False,
        "searchable": os.access(path, os.X_OK) if exists else False,
        "uid": None,
        "gid": None,
        "mode": None,
    }
    if exists:
        metadata = path.lstat()
        result.update(
            {
                "uid": metadata.st_uid,
                "gid": metadata.st_gid,
                "mode": f"{stat.S_IMODE(metadata.st_mode):04o}",
            }
        )
    return result


def _safe_relative_path(entry: dict[str, Any], *, source: Path, library_root: Path) -> Path:
    root = library_root.resolve()
    try:
        relative = source.relative_to(root)
    except ValueError as exc:
        raise ValueError("Library entry is outside the configured library root.") from exc
    if any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("Library entry has an unsafe relative path.")
    return relative


def _renamed_filename(source: Path, name: str) -> tuple[str, str]:
    value = str(name or "").strip()
    if not value:
        raise ValueError("Rename requires a non-empty name.")
    if value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError("Rename accepts a file name, not a path.")
    if any(ord(character) < 32 for character in value):
        raise ValueError("Rename contains control characters.")
    suffix = source.suffix
    display_name = value
    if suffix and value.lower().endswith(suffix.lower()):
        display_name = value[: -len(suffix)].rstrip()
        filename = value
    else:
        filename = value + suffix
    filename = filename.strip(" .")
    display_name = display_name.strip(" .")
    if not filename or not display_name:
        raise ValueError("Rename produced an empty file name.")
    if len(filename.encode("utf-8")) > 240:
        raise ValueError("Rename exceeds the 240-byte file-name limit.")
    return filename, display_name


def _rename_exclusive(source: Path, target: Path) -> None:
    """Publish in the same directory without replacing a late-arriving file."""
    if os.name == "nt":
        os.rename(source, target)  # Windows rename fails if the destination exists.
    else:
        os.link(source, target, follow_symlinks=False)
        source.unlink()


def _rewrite_cbz_title(*, source: Path, target: Path, title: str) -> None:
    partial = target.with_name(f".mediagent-rename-{uuid.uuid4().hex}.partial")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with ZipFile(source, "r") as input_archive, ZipFile(partial, "w", allowZip64=True) as output_archive:
            found_comic_info = False
            for info in input_archive.infolist():
                content = input_archive.read(info)
                if info.filename == "ComicInfo.xml":
                    root = ElementTree.fromstring(content)
                    title_element = root.find("Title")
                    if title_element is None:
                        title_element = ElementTree.SubElement(root, "Title")
                    title_element.text = title
                    ElementTree.indent(root, space="  ")
                    content = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
                    found_comic_info = True
                copied = ZipInfo(info.filename, date_time=info.date_time)
                copied.compress_type = info.compress_type
                copied.comment = info.comment
                copied.extra = info.extra
                copied.internal_attr = info.internal_attr
                copied.external_attr = info.external_attr
                copied.create_system = info.create_system
                output_archive.writestr(copied, content)
            if not found_comic_info:
                raise ValueError("CBZ rename requires a root-level ComicInfo.xml.")
        _rename_exclusive(partial, target)
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def _in_trash(path: Path) -> bool:
    return any(part.lower() == ".trash" for part in path.parts)
