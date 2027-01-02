"""Scoped Work mutations. A Member owns its removal state, an Entry owns its path."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mediagent.core import asset_tags, assets, db, library_content, lifecycle, works
from mediagent.core.filesystem import lexical_path, require_safe_path
from mediagent.core.tag_values import canonicalize_tags, is_reserved_tag, tag_key


def guard_no_pending(connection: sqlite3.Connection) -> None:
    if connection.execute("SELECT 1 FROM work_operations WHERE result_json IS NULL LIMIT 1").fetchone():
        raise ValueError("operation_pending")


def _digest(data: Any) -> str:
    serialized = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(serialized).hexdigest()


def _validate_target(target: dict[str, Any]) -> None:
    if not isinstance(target, dict) or target.keys() - {"work_id", "expected_revision", "scope", "member_ids"}:
        raise ValueError("invalid_target")
    work_id, scope, ids = target.get("work_id"), target.get("scope"), target.get("member_ids", [])
    if not isinstance(work_id, str) or not work_id or type(target.get("expected_revision")) is not int:
        raise ValueError("invalid_target")
    if scope not in ("work", "members") or not isinstance(ids, list) or len(ids) > 100:
        raise ValueError("invalid_target")
    if (scope == "members") != bool(ids) or any(not isinstance(i, str) or not i for i in ids):
        raise ValueError("invalid_target")
    if len(ids) != len(set(ids)):
        raise ValueError("invalid_target")


def _undo_targets(connection: sqlite3.Connection, undo_id: str) -> list[dict[str, Any]]:
    prior = connection.execute(
        "SELECT * FROM work_operations WHERE id = ? AND action = 'remove'", (undo_id,)
    ).fetchone()
    if not prior or not prior["result_json"]:
        raise ValueError("invalid_undo")
    result = json.loads(prior["result_json"])
    if not result["ok"]:
        raise ValueError("invalid_undo")
    # A previous partial removal must not be restored along with a whole-work undo.
    targets = json.loads(prior["targets_json"])
    for target, applied in zip(targets, result["results"], strict=True):
        target["expected_revision"] = applied["revision"]
    return targets


def _resolve(
    connection: sqlite3.Connection, action: str, targets: list[dict[str, Any]], *, replay: bool = False
) -> list[dict[str, Any]]:
    """Expand each scope to the exact membership snapshot before touching any files."""
    planned = []
    seen: set[str] = set()
    for target in targets:
        work_id, scope = target["work_id"], target["scope"]
        if work_id in seen:
            raise ValueError("invalid_target")
        seen.add(work_id)
        row = connection.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
        if row is None:
            raise ValueError("not_found")
        if row["review"]:
            raise ValueError("needs_review")
        if row["revision"] != target["expected_revision"]:
            raise ValueError("revision_conflict")
        if scope == "members":
            if row["mode"] != "parts":
                raise ValueError("scope_conflict")
            if row["removed_at"]:
                raise ValueError("work_removed")
        ids = target.get("member_ids", [])
        if action == "tag" and scope == "work":
            selected = []
        else:
            expected = "removed" if action in ("restore", "undo") else "active"
            if scope == "members" or replay or action == "undo":
                selected = [r[0] for r in connection.execute(
                    """SELECT id FROM work_members WHERE work_id = ? AND state = ?
                       AND id IN (SELECT value FROM json_each(?)) ORDER BY id""",
                    (work_id, expected, json.dumps(ids)),
                )]
                if len(selected) != len(ids):
                    raise ValueError("scope_conflict")
            else:
                selected = [r[0] for r in connection.execute(
                    "SELECT id FROM work_members WHERE work_id = ? AND state = ? ORDER BY id",
                    (work_id, expected),
                )]
            if not selected:
                raise ValueError("scope_conflict")
        planned.append({**target, "member_ids": selected})
    return planned


def _entries(
    connection: sqlite3.Connection, planned: list[dict[str, Any]], *, removing: bool
) -> list[dict[str, Any]]:
    """Only the last live reference may send a presentation to trash."""
    ids = [mid for t in planned for mid in t["member_ids"]]
    if connection.execute(
        """SELECT 1 FROM json_each(?) s WHERE NOT EXISTS (
              SELECT 1 FROM member_entries r WHERE r.member_id=s.value AND r.role!='retired'
           ) LIMIT 1""", (json.dumps(ids),),
    ).fetchone():
        raise ValueError("content_unavailable")
    rows = connection.execute(
        """WITH selected AS MATERIALIZED (SELECT value AS id FROM json_each(?)),
            touched AS (
                SELECT DISTINCT entry_id FROM member_entries
                WHERE member_id IN selected AND role != 'retired'
            )
            SELECT e.id, e.content_blob_id, e.local_path, e.trash_path, e.state, b.checksum,
                   ar.asset_id,
                   EXISTS (
                       SELECT 1 FROM member_entries other
                       JOIN work_members m ON m.id = other.member_id
                       WHERE other.entry_id=e.id AND other.role != 'retired'
                         AND m.state='active' AND other.member_id NOT IN selected
                   ) AS shared
            FROM touched t LEFT JOIN library_entries e ON e.id=t.entry_id
            LEFT JOIN content_blobs b ON b.id=e.content_blob_id
            LEFT JOIN asset_representations ar ON ar.library_entry_id=e.id
            ORDER BY e.id""",
        (json.dumps(ids),),
    ).fetchall()
    if not rows:
        raise ValueError("content_unavailable")
    entries = [dict(r) for r in rows]
    if connection.execute(
        """SELECT 1 FROM asset_operations
           WHERE asset_id IN (SELECT value FROM json_each(?))
             AND state IN ('planned','partial','cleanup_pending') LIMIT 1""",
        (json.dumps([e["asset_id"] for e in entries]),),
    ).fetchone():
        raise ValueError("operation_pending")
    for entry in entries:
        expected = "active" if removing or entry["shared"] else "removed"
        if entry["state"] != expected or not entry["checksum"] or not entry["asset_id"]:
            raise ValueError("content_unavailable")
    return entries


def _update_tags(encoded: str, add: list[str], remove: list[str]) -> list[str]:
    old = canonicalize_tags(json.loads(encoded), strict=True)
    keys = {tag_key(t) for t in remove}
    updated = canonicalize_tags([t for t in old if tag_key(t) not in keys] + add, strict=True)
    if len(updated) > asset_tags.MAX_TAGS_PER_ASSET:
        raise ValueError("too_many_tags")
    return updated


def _tag(
    connection: sqlite3.Connection, target: dict[str, Any], add: list[str], remove: list[str], now: str
) -> dict[str, Any]:
    work_id = target["work_id"]
    tags = connection.execute("SELECT tags_json FROM works WHERE id=?", (work_id,)).fetchone()[0]
    member_tags: dict[str, list[str]] = {}
    if target["scope"] == "work":
        updated = _update_tags(tags, add, remove)
        tags = json.dumps(updated)
        connection.execute("UPDATE works SET tags_json=? WHERE id=?", (tags, work_id))
        # A v1 Asset spanning multiple Works cannot carry a per-Work edit.
        for row in connection.execute(
            """SELECT a.id, a.metadata_json FROM work_assets wa JOIN assets a ON a.id=wa.asset_id
               WHERE wa.work_id=? AND a.state!='merged' AND NOT EXISTS (
                   SELECT 1 FROM work_assets b WHERE b.asset_id=a.id AND b.work_id!=wa.work_id
               )""", (work_id,),
        ):
            metadata = json.loads(row["metadata_json"])
            baseline = [t for t in canonicalize_tags(metadata.get("tags"), strict=True) if is_reserved_tag(t)]
            metadata["tags"] = canonicalize_tags(baseline + [t for t in updated if not is_reserved_tag(t)])
            connection.execute(
                "UPDATE assets SET metadata_json=?,updated_at=? WHERE id=?",
                (json.dumps(metadata, sort_keys=True), now, row["id"]),
            )
            connection.execute("DELETE FROM work_pending WHERE asset_id=?", (row["id"],))
    else:
        for mid in target["member_ids"]:
            row = connection.execute("SELECT tags_json FROM work_members WHERE id=?", (mid,)).fetchone()
            member_tags[mid] = _update_tags(row[0], add, remove)
            connection.execute(
                "UPDATE work_members SET tags_json=? WHERE id=?", (json.dumps(member_tags[mid]), mid)
            )
    return {"tags": json.loads(tags), "member_tags": member_tags}


def _apply_members(
    connection: sqlite3.Connection, action: str, planned: list[dict[str, Any]], now: str,
    add: list[str], remove: list[str],
) -> list[dict[str, Any]]:
    results = []
    for target in planned:
        work_id = target["work_id"]
        info = {}
        if action == "tag":
            info = _tag(connection, target, add, remove, now)
        else:
            removing = action == "remove"
            connection.execute(
                """UPDATE work_members SET state=?,removed_at=?,detached=?
                   WHERE id IN (SELECT value FROM json_each(?))""",
                ("removed" if removing else "active", now if removing else None,
                 int(removing), json.dumps(target["member_ids"])),
            )
            if target["scope"] == "work":
                connection.execute(
                    "UPDATE works SET removed_at=? WHERE id=?", (now if removing else None, work_id)
                )
        revision = connection.execute(
            "UPDATE works SET revision=revision+1 WHERE id=? RETURNING revision", (work_id,)
        ).fetchone()[0]
        results.append({"work_id": work_id, "revision": revision, "ok": True, **info})
    return results


def _summary(
    connection: sqlite3.Connection, operation_id: str, planned: list[dict[str, Any]], entries: list[dict[str, Any]]
) -> dict[str, Any]:
    shared = sum(e["shared"] for e in entries)
    whole = [t["work_id"] for t in planned if t["scope"] == "work"]
    purged = connection.execute(
        "SELECT COUNT(*) FROM work_members WHERE state='purged' AND work_id IN (SELECT value FROM json_each(?))",
        (json.dumps(whole),),
    ).fetchone()[0]
    return {
        "ok": True, "operation_id": operation_id,
        "members_changed": sum(len(t["member_ids"]) for t in planned),
        "shared_entries": shared, "paths_moved": len(entries) - shared, "purged_members": purged,
    }


def _transfer(
    root: Path, entry: dict[str, Any], operation_id: str, *, removing: bool
) -> tuple[str, Path, Path]:
    """Reconstruct paths from the current checked Entry, never from request data."""
    original = lexical_path(Path(entry["local_path"]))
    require_safe_path(original, root, allow_missing=True)
    if original.is_relative_to(root / ".trash"):
        raise ValueError("content_unavailable")
    move_id = "work_" + _digest([operation_id, entry["id"]])
    namespace = lifecycle._managed_namespace(root, create=False)
    if removing:
        trash = namespace / move_id / original.relative_to(root)
        require_safe_path(trash, namespace, allow_missing=True)
        return move_id, original, trash
    if not entry["trash_path"]:
        raise ValueError("content_unavailable")
    trash = lexical_path(Path(entry["trash_path"]))
    lifecycle._trash_boundary(trash, root=root, namespace=namespace)
    return move_id, trash, original


def _identity(path: Path) -> tuple[int, ...]:
    value = path.lstat()
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


def _verify_sources(
    root: Path, operation_id: str, entries: list[dict[str, Any]], removing: bool,
) -> dict[Path, tuple[int, ...]]:
    """Do potentially long video checksums without occupying the SQLite writer."""
    checked = {}
    for entry in entries:
        if entry["shared"]:
            if removing:
                continue
            source = Path(entry["local_path"])
        else:
            _, source, target = _transfer(root, entry, operation_id, removing=removing)
            if target.exists() or source in checked:
                raise ValueError("content_unavailable")
        require_safe_path(source, root, allow_missing=False)
        checked[source] = _identity(source)
        lifecycle._require_safe_regular_content(source, root, entry["checksum"])
    return checked


def _move(
    connection: sqlite3.Connection, root: Path, operation_id: str, entries: list[dict[str, Any]],
    removing: bool, now: str, checked: dict[Path, tuple[int, ...]] | None,
) -> None:
    changed_assets = set()
    if checked is not None:
        # Recheck all stamps before the first rename (linked files can share an inode).
        for path, stamp in checked.items():
            require_safe_path(path, root, allow_missing=False)
            if _identity(path) != stamp:
                raise ValueError("content_unavailable")
    if removing and any(not e["shared"] for e in entries):
        lifecycle._managed_namespace(root, create=True)
    for entry in entries:
        if entry["shared"]:
            if not removing and checked is None:
                lifecycle._require_safe_regular_content(Path(entry["local_path"]), root, entry["checksum"])
            continue
        move_id, source, target = _transfer(root, entry, operation_id, removing=removing)
        if source.exists():
            if checked is None:
                lifecycle._require_safe_regular_content(source, root, entry["checksum"])
            elif _identity(source)[:-1] != checked[source][:-1]:
                raise ValueError("content_unavailable")
            if target.exists() or target.is_symlink():
                raise ValueError("content_unavailable")
            library_content._move_file(source, target)
        else:
            # A process may have died after the rename and before SQLite committed.
            lifecycle._require_safe_regular_content(target, root, entry["checksum"])
        entry_id = entry["id"]
        connection.execute(
            """UPDATE library_entries SET state=?,trash_path=?,removed_at=?,updated_at=?
               WHERE id=?""",
            ("removed" if removing else "active", str(target) if removing else None,
             now if removing else None, now, entry_id),
        )
        connection.execute(
            "UPDATE media_files SET local_path=?,updated_at=? WHERE library_entry_id=?",
            (str(target), now, entry_id),
        )
        connection.execute(
            "UPDATE asset_representations SET active=?,last_seen_at=? WHERE library_entry_id=?",
            (int(not removing), now, entry_id),
        )
        connection.execute(
            """INSERT INTO library_operations
               (id,operation_type,library_entry_id,state,original_path,target_path,metadata_json,created_at,completed_at)
               VALUES (?, ?, ?, 'completed', ?, ?, '{}', ?, ?)""",
            (move_id, "remove" if removing else "restore", entry_id, str(source), str(target), now, now),
        )
        changed_assets.add(entry["asset_id"])
    for asset_id in changed_assets:
        assets.refresh_asset_in_transaction(connection, asset_id=asset_id, now=now)
        connection.execute("DELETE FROM work_pending WHERE asset_id=?", (asset_id,))


def _physical_identity(entries: list[dict[str, Any]]) -> str:
    return _digest([
        (e["id"], e["state"], e["local_path"], e["trash_path"], e["checksum"]) for e in entries
    ])


def _manifest(action: str, planned: list[dict[str, Any]], entries: list[dict[str, Any]]) -> dict[str, Any]:
    # Only store IDs and fingerprints. Membership can change before crash recovery,
    # but compensation must still be limited to the original physical moves.
    moves = [e for e in entries if not e["shared"]]
    return {
        "digest": _digest([action, planned, entries]),
        "moves": [e["id"] for e in moves],
        "identity": _physical_identity(moves),
    }


def _compensate(
    connection: sqlite3.Connection, root: Path, operation_id: str, removing: bool, manifest: dict[str, Any],
) -> None:
    """Restore the original files, including renames preceding a process crash."""
    entries = [dict(r) for r in connection.execute(
        """SELECT e.id,e.state,e.local_path,e.trash_path,b.checksum
           FROM library_entries e JOIN content_blobs b ON b.id=e.content_blob_id
           WHERE e.id IN (SELECT value FROM json_each(?)) ORDER BY e.id""",
        (json.dumps(manifest["moves"]),),
    )]
    if _physical_identity(entries) != manifest["identity"]:
        raise ValueError("operation_pending")
    try:
        for entry in reversed(entries):
            _, source, target = _transfer(root, entry, operation_id, removing=removing)
            if source.exists():
                if target.exists():
                    raise ValueError("operation_pending")
                continue
            stamp = _identity(target)
            lifecycle._require_safe_regular_content(target, root, entry["checksum"])
            require_safe_path(source, root, allow_missing=True)
            require_safe_path(target, root, allow_missing=False)
            if source.exists() or _identity(target) != stamp:
                raise ValueError("operation_pending")
            library_content._move_file(target, source)
    except (OSError, ValueError):
        # Do not publish a failed result when a path is occupied, missing or
        # unsafe. A later recovery can safely resume after the conflict clears.
        raise ValueError("operation_pending") from None


def _finish(
    connection: sqlite3.Connection, operation_id: str, result: dict[str, Any]
) -> dict[str, Any]:
    connection.execute(
        """UPDATE work_operations SET result_json=?,
               manifest=CASE WHEN substr(manifest,1,1)='{' THEN json_extract(manifest,'$.digest') ELSE manifest END
           WHERE id=?""", (json.dumps(result), operation_id)
    )
    return result


def _failure(
    operation_id: str, planned: list[dict[str, Any]], code: str = "content_unavailable",
) -> dict[str, Any]:
    return {
        "operation_id": operation_id, "ok": False, "code": code,
        "results": [{"work_id": t["work_id"], "ok": False, "code": code} for t in planned],
    }


def _resume(db_path: Path, root: Path, operation_id: str,
            checked: dict[Path, tuple[int, ...]] | None = None) -> dict[str, Any]:
    with db.connect(db_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        op = connection.execute("SELECT * FROM work_operations WHERE id=?", (operation_id,)).fetchone()
        if op["result_json"] is not None:
            return json.loads(op["result_json"])
        action, now = op["action"], op["created_at"]
        if action not in ("remove", "restore", "undo"):
            raise ValueError("operation_conflict")
        planned = json.loads(op["targets_json"])
        removing = action == "remove"
        if op["manifest"].startswith("{"):
            manifest = json.loads(op["manifest"])
        else:
            # An older unfinished journal stored only the full snapshot digest.
            manifest = _manifest(action, planned, _entries(connection, planned, removing=removing))
            if op["manifest"] != manifest["digest"]:
                raise ValueError("operation_pending")

        # Reconcile only this operation's assets, under the same writer lock as
        # revalidation. A queued metadata refresh alone is not a scope change.
        pending = connection.execute(
            """SELECT p.asset_id,p.legacy FROM work_pending p WHERE p.asset_id IN (
                   SELECT asset_id FROM work_assets WHERE work_id IN (
                       SELECT json_extract(value,'$.work_id') FROM json_each(?)
                   )
               )""", (op["targets_json"],)
        ).fetchall()
        for aid, legacy in pending:
            works._reconcile(connection, aid, legacy)
            connection.execute("DELETE FROM work_pending WHERE asset_id=?", (aid,))
        try:
            planned = _resolve(connection, action, planned, replay=True)
            entries = _entries(connection, planned, removing=removing)
            if manifest["digest"] != _digest([action, planned, entries]):
                raise ValueError("revision_conflict")
        except ValueError:
            _compensate(connection, root, operation_id, removing, manifest)
            return _finish(connection, operation_id, _failure(operation_id, planned, "revision_conflict"))
        result = _summary(connection, operation_id, planned, entries)
        connection.execute("SAVEPOINT work_changes")
        try:
            _move(connection, root, operation_id, entries, removing, now, checked)
            result["results"] = _apply_members(connection, action, planned, now, [], [])
        except (OSError, ValueError, sqlite3.Error):
            # Keep an incomplete move recoverable if compensation itself fails.
            connection.execute("ROLLBACK TO work_changes")
            _compensate(connection, root, operation_id, removing, manifest)
            result = _failure(operation_id, planned)
        return _finish(connection, operation_id, result)


def recover(db_path: Path, *, library_root: Path) -> None:
    """Resume the single outstanding journal with its original targets and identity."""
    with db.connect(db_path) as connection:
        row = connection.execute("SELECT id FROM work_operations WHERE result_json IS NULL").fetchone()
    if row:
        _resume(db_path, lifecycle._library_root(library_root), row[0])


def execute(
    db_path: Path, *, library_root: Path, operation_id: str, action: str,
    targets: list[dict[str, Any]], add_tags: list[str] | None = None, remove_tags: list[str] | None = None,
    undo_id: str | None = None, dry_run: bool = False,
) -> dict[str, Any]:
    """Validate an entire selection, then execute it as one recoverable unit."""
    if not isinstance(operation_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", operation_id):
        raise ValueError("invalid_operation")
    if action not in ("tag", "remove", "restore", "undo") or not isinstance(targets, list):
        raise ValueError("invalid_operation")
    if action == "undo":
        if targets or not undo_id or not isinstance(undo_id, str):
            raise ValueError("invalid_undo")
    elif undo_id is not None or not 1 <= len(targets) <= 100:
        raise ValueError("invalid_target")
    for target in targets:
        _validate_target(target)
    add, remove = add_tags or [], remove_tags or []
    if action == "tag":
        try:
            add, remove = asset_tags._validated_tag_changes(add=add, remove=remove)
        except ValueError:
            raise ValueError("invalid_tags") from None
    elif add or remove:
        raise ValueError("invalid_operation")
    digest = _digest([action, targets, add, remove, undo_id])
    if not db_path.is_file():
        raise ValueError("not_found")
    checked = None
    if not dry_run:
        works.sync_pending(db_path)
    with db.connect(db_path) as connection:
        connection.execute("BEGIN" if dry_run else "BEGIN IMMEDIATE")
        previous = connection.execute(
            "SELECT digest,result_json FROM work_operations WHERE id=?", (operation_id,)
        ).fetchone()
        if previous is not None:
            if digest != previous["digest"]:
                raise ValueError("operation_conflict")
            if previous["result_json"] is not None:
                return json.loads(previous["result_json"])
            if dry_run:
                raise ValueError("operation_pending")
        else:
            guard_no_pending(connection)
            if undo_id:
                targets = _undo_targets(connection, undo_id)
            if connection.execute(
                """SELECT 1 FROM work_assets a JOIN work_pending p ON p.asset_id=a.asset_id
                   WHERE a.work_id IN (SELECT json_extract(value,'$.work_id') FROM json_each(?)) LIMIT 1""",
                (json.dumps(targets),),
            ).fetchone():
                raise ValueError("revision_conflict")
            planned = _resolve(connection, action, targets)
            entries = [] if action == "tag" else _entries(connection, planned, removing=action == "remove")
            result = _summary(connection, operation_id, planned, entries)
            if dry_run:
                return {**result, "dry_run": True, "results": [
                    {"work_id": t["work_id"], "ok": True, "revision": t["expected_revision"]} for t in planned
                ]}
            if entries:
                root = lifecycle._library_root(library_root)
                connection.commit()
                try:
                    checked = _verify_sources(root, operation_id, entries, action == "remove")
                except (ValueError, OSError):
                    checked = None
                connection.execute("BEGIN IMMEDIATE")
                guard_no_pending(connection)
                concurrent = connection.execute(
                    "SELECT digest,result_json FROM work_operations WHERE id=?", (operation_id,)
                ).fetchone()
                if concurrent:
                    if concurrent["digest"] != digest:
                        raise ValueError("operation_conflict")
                    return json.loads(concurrent["result_json"])
                if (_resolve(connection, action, targets) != planned
                    or _entries(connection, planned, removing=action == "remove") != entries
                    or connection.execute(
                        "SELECT 1 FROM work_pending WHERE asset_id IN (SELECT value FROM json_each(?)) LIMIT 1",
                        (json.dumps([e["asset_id"] for e in entries]),),
                    ).fetchone()):
                    raise ValueError("revision_conflict")
            now = datetime.now(UTC).isoformat()
            connection.execute(
                """INSERT INTO work_operations (id,digest,action,targets_json,manifest,created_at)
                   VALUES (?,?,?,?,?,?)""",
                (operation_id, digest, action, json.dumps(planned), json.dumps(_manifest(action, planned, entries)), now),
            )
            if action == "tag":
                result["results"] = _apply_members(connection, action, planned, now, add, remove)
                return _finish(connection, operation_id, result)
            if checked is None:
                return _finish(connection, operation_id, _failure(operation_id, planned))
    # No filesystem mutation until the intent has been durably committed.
    return _resume(db_path, lifecycle._library_root(library_root), operation_id, checked)
