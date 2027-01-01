"""Read-only V1 preflight, consistent recovery copy and cutover invariants."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from mediagent.core import db


def _check(c: sqlite3.Connection) -> str | None:
    version = db._schema_version(c)
    if version is not None and (not version.isdecimal() or not 1 <= int(version) <= int(db.SCHEMA_VERSION)):
        raise ValueError("Unsupported database schema. Open with the matching Mediagent release.")
    if version is None and c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone():
        # Standalone commands may create their own tables before the first
        # library initialization. Recognize them by their existing columns.
        components = {
            "media_items": {"platform", "remote_id"},
            "subscriptions": {"provider", "target_kind", "target_id"},
            "provider_settings": {"provider_id", "enabled", "settings_json"},
            "intake_jobs": {"input_url", "status", "max_attempts"},
            "comic_sync_albums": {"provider", "account_key", "album_id"},
            "link_delivery_jobs": {"link_id", "status", "attempt_count"},
            "asset_tagging_jobs": {"asset_id", "status"},
        }
        if not any(keys <= {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
                   for table, keys in components.items()):
            raise ValueError("Unsupported database schema. Expected a Mediagent library.")
    if version == "19":
        for table, columns in {
            "assets": {"id", "state", "metadata_json"},
            "asset_sources": {"asset_id", "media_item_id"},
            "asset_representations": {"asset_id", "library_entry_id"},
            "media_files": {"id", "media_item_id", "library_entry_id"},
            "library_entries": {"id", "state", "content_blob_id"},
            "content_blobs": {"id", "checksum"},
        }.items():
            if not columns.issubset({r[1] for r in c.execute(f"PRAGMA table_info({table})")}):
                raise ValueError(f"Incomplete schema 19 table: {table}")
        for table in ("asset_operations", "library_operations"):
            if c.execute(
                f"SELECT 1 FROM {table} WHERE state IN ('planned','pending','running','partial','cleanup_pending') LIMIT 1"
            ).fetchone():
                raise ValueError(
                    "Recover unfinished library operations with the previous release before upgrading."
                )
    return version


def inspect(path: Path) -> dict:
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as c:
        c.row_factory = sqlite3.Row
        version = _check(c)
        if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Database check failed")
        counts = {}
        if version in ("19", db.SCHEMA_VERSION):
            for table in ("assets", "asset_sources", "library_entries", "content_blobs"):
                counts[table] = c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if c.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Broken library references. Check the source database before upgrading.")
        return {
            **counts,
            "previous_schema_version": version,
            "schema_version": db.SCHEMA_VERSION,
            "requires_upgrade": version != db.SCHEMA_VERSION,
        }


def snapshot(source: Path, target: Path) -> None:
    # Exclusive creation prevents overwriting a backup or following a symlink.
    with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True)) as c:
        c.row_factory = sqlite3.Row
        _check(c)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = target.with_name(target.name + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                raise ValueError("Destination has existing SQLite sidecar files.")
        with target.open("xb"):
            pass
        target.chmod(0o600)
        with closing(sqlite3.connect(target)) as dest:
            c.backup(dest, pages=256)
            if dest.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Database copy failed verification")


def prepare(path: Path, *, recovery_copy: bool = True) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        return
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as c:
        c.row_factory = sqlite3.Row
        version = _check(c)
        if (
            version == db.SCHEMA_VERSION
            or not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()
        ):
            return
    if recovery_copy:
        snapshot(path, path.with_name(f"{path.name}.before-v20-{uuid4().hex}.sqlite3"))


def verify(c: sqlite3.Connection) -> None:
    if c.execute("SELECT 1 FROM work_pending LIMIT 1").fetchone():
        raise ValueError("Concurrent media writes during migration")
    for table in ("works", "work_sources", "work_members", "member_entries", "member_files", "work_assets"):
        if c.execute(f"PRAGMA foreign_key_check({table})").fetchone():
            raise ValueError(f"Broken migration link in {table}")
    if c.execute("""
        SELECT 1 FROM asset_representations r
        WHERE NOT EXISTS (SELECT 1 FROM member_entries e WHERE e.entry_id=r.library_entry_id)
        LIMIT 1
    """).fetchone():
        raise ValueError("Unmapped legacy representation")
    if c.execute("""
        SELECT 1 FROM asset_sources s
        JOIN assets a ON a.id=s.asset_id AND a.state!='merged'
        WHERE EXISTS (SELECT 1 FROM asset_representations r WHERE r.asset_id=s.asset_id)
            AND NOT EXISTS (SELECT 1 FROM work_sources ws WHERE ws.media_item_id=s.media_item_id)
        LIMIT 1
    """).fetchone():
        raise ValueError("Unmapped legacy source")
    if c.execute("""
        SELECT 1 FROM work_members m JOIN member_entries e ON e.member_id=m.id
        JOIN library_entries l ON l.id=e.entry_id WHERE e.role!='retired'
        GROUP BY m.id HAVING m.state='active' AND MAX(l.state='active')=0 LIMIT 1
    """).fetchone():
        raise ValueError("Migration would revive unavailable content")
