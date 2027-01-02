"""Short display names at intake and optional, offline captions for new entries."""

from __future__ import annotations

import hashlib
import mimetypes
import re
import sqlite3
import stat
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from mediagent.core import db, work_actions, works
from mediagent.core.filesystem import lexical_path, require_safe_path
from mediagent.core.storage import normalize_extension


# Use native SQLite expressions so CLI writers need no registered functions.
# Trim the trailing run of non-separators to find the basename on either OS.
_BASENAME = "substr(local_path,length(rtrim(local_path,replace(replace(local_path,'/',''),char(92),'')))+1)"
_ORIGINAL = "CASE WHEN json_valid(metadata_json) THEN json_extract(metadata_json,'$.local.original_name') END"


def _ensure_name_indexes(con: sqlite3.Connection) -> None:
    con.execute("""CREATE INDEX IF NOT EXISTS naming_labels ON library_entries(display_name_override COLLATE NOCASE)
                   WHERE display_name_override IS NOT NULL""")
    con.execute(f"""CREATE INDEX IF NOT EXISTS naming_paths ON library_entries({_BASENAME} COLLATE NOCASE)
                    WHERE state='active' AND display_name_override IS NULL""")
    con.execute(f"""CREATE INDEX IF NOT EXISTS naming_originals ON media_items(({_ORIGINAL}) COLLATE NOCASE)
                    WHERE lower(platform)='local'""")


# Adoption commits an Entry before attaching the source and its representation.
# Enqueue at insertion, but only claim once the representation is visible.
_INSTALL = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS auto_naming (
    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL,
    named INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0
);
INSERT INTO auto_naming(id,enabled) VALUES(1,1) ON CONFLICT(id) DO UPDATE SET enabled=1;
CREATE TABLE IF NOT EXISTS auto_naming_queue (
    entry_id TEXT PRIMARY KEY REFERENCES library_entries(id),
    queued_at INTEGER NOT NULL DEFAULT (unixepoch()),
    lease_until INTEGER NOT NULL DEFAULT 0, token TEXT
);
CREATE INDEX IF NOT EXISTS naming_ready ON auto_naming_queue(lease_until);
CREATE TRIGGER IF NOT EXISTS naming_insert AFTER INSERT ON library_entries
WHEN (SELECT enabled FROM auto_naming WHERE id=1) AND NEW.state='active'
    AND NEW.display_name_override IS NULL AND NEW.presentation_key NOT LIKE 'comic-source:%'
    AND lower(substr(NEW.local_path,-4)) NOT IN ('.srt','.vtt','.ass','.ssa','.sub')
    AND NOT EXISTS (SELECT 1 FROM content_blobs WHERE id=NEW.content_blob_id
                    AND mime_type IN ('text/vtt','application/x-subrip'))
BEGIN
    INSERT INTO auto_naming_queue(entry_id) VALUES(NEW.id) ON CONFLICT DO NOTHING;
END;
CREATE TRIGGER IF NOT EXISTS naming_cancel
AFTER UPDATE OF state,display_name_override,local_path,content_blob_id ON library_entries
WHEN NEW.state!='active' OR NEW.display_name_override IS NOT NULL
    OR NEW.local_path!=OLD.local_path OR NEW.content_blob_id!=OLD.content_blob_id
BEGIN
    DELETE FROM auto_naming_queue WHERE entry_id=NEW.id;
END;
"""


def configure(db_path: Path, enabled: bool) -> None:
    if not db_path.is_file():
        if enabled:
            raise ValueError("Library must be initialized first")
        return
    with db.connect(db_path) as con:
        if enabled:
            if db._schema_version(con) != db.SCHEMA_VERSION:
                raise ValueError("Library must be upgraded first")
            con.executescript(_INSTALL)
        elif db._table_exists(con, "auto_naming"):
            con.execute("UPDATE auto_naming SET enabled=0 WHERE id=1")
            con.execute("DELETE FROM auto_naming_queue")


def status(db_path: Path) -> dict[str, bool | int]:
    if db_path.is_file():
        with db.connect(db_path) as con:
            if db._table_exists(con, "auto_naming"):
                row = con.execute("""
                    SELECT enabled,named,failed,(SELECT count(*) FROM auto_naming_queue) AS pending
                    FROM auto_naming WHERE id=1
                """).fetchone()
                return {**dict(row), "enabled": bool(row["enabled"])}
    return {"enabled": False, "pending": 0, "named": 0, "failed": 0}


def _operation_pending(con: sqlite3.Connection) -> bool:
    return con.execute("SELECT 1 FROM work_operations WHERE result_json IS NULL LIMIT 1").fetchone() is not None


def _claim(con: sqlite3.Connection) -> tuple[str, str] | None:
    if not db._table_exists(con, "auto_naming_queue"):
        return None
    # Empty polls never take the writer lock. Abandoned, half-adopted entries
    # become visible failures after a day rather than staying pending forever.
    row = con.execute("""
        SELECT entry_id FROM auto_naming_queue q WHERE lease_until<=unixepoch()
        AND (queued_at<=unixepoch()-86400 OR EXISTS (
            SELECT 1 FROM asset_representations WHERE library_entry_id=q.entry_id))
        ORDER BY lease_until,rowid LIMIT 1
    """).fetchone()
    if not row:
        return None
    entry_id, token = row[0], uuid4().hex
    con.execute("BEGIN IMMEDIATE")
    if _operation_pending(con):
        return None
    _ensure_name_indexes(con)
    if not con.execute("""
        UPDATE auto_naming_queue SET token=?,lease_until=unixepoch()+900
        WHERE entry_id=? AND lease_until<=unixepoch()
    """, (token, entry_id)).rowcount:
        return None
    pending = con.execute("""
        SELECT p.asset_id,p.legacy FROM asset_representations r JOIN work_pending p ON p.asset_id=r.asset_id
        WHERE r.library_entry_id=?
    """, (entry_id,)).fetchone()
    if pending:
        works._reconcile(con, *pending)
        con.execute("DELETE FROM work_pending WHERE asset_id=?", (pending[0],))
    return entry_id, token


class _Snapshot(NamedTuple):
    entry: sqlite3.Row
    refs: list[sqlite3.Row]
    path: Path
    identity: tuple[int, ...]


def _snapshot(con: sqlite3.Connection, entry_id: str, library_dir: Path) -> _Snapshot:
    row = con.execute("""
        SELECT e.id,e.local_path,e.library_relative_path,e.content_blob_id,b.mime_type,b.size_bytes,
               a.id AS asset_id,a.media_type,r.representation_role AS role
        FROM library_entries e JOIN content_blobs b ON b.id=e.content_blob_id
        JOIN asset_representations r ON r.library_entry_id=e.id JOIN assets a ON a.id=r.asset_id
        WHERE e.id=? AND e.state='active' AND e.display_name_override IS NULL
          AND e.removed_at IS NULL AND e.trash_path IS NULL AND r.active=1 AND a.state='active'
          AND r.representation_role IN ('original','primary','comic_archive')
          AND NOT EXISTS (SELECT 1 FROM work_pending WHERE asset_id=a.id)
          AND NOT EXISTS (SELECT 1 FROM library_operations WHERE library_entry_id=e.id AND state='planned')
          AND NOT EXISTS (SELECT 1 FROM asset_operations WHERE asset_id=a.id
                          AND state IN ('planned','partial','cleanup_pending'))
          AND EXISTS (SELECT 1 FROM media_files WHERE library_entry_id=e.id
                      AND status='downloaded' AND local_path=e.local_path)
          AND NOT EXISTS (SELECT 1 FROM media_files WHERE library_entry_id=e.id
                          AND file_health IN ('missing','corrupt','invalid','purged'))
    """, (entry_id,)).fetchone()
    refs = con.execute("""
        SELECT m.id,m.state,m.work_id,w.revision,w.review,w.removed_at,r.role
        FROM member_entries r JOIN work_members m ON m.id=r.member_id JOIN works w ON w.id=m.work_id
        WHERE r.entry_id=? AND r.role!='retired' ORDER BY m.id
    """, (entry_id,)).fetchall()
    if not row or not refs or any(
        m["state"] != "active" or m["review"] or m["removed_at"] or m["role"] != row["role"] for m in refs
    ):
        raise ValueError("Entry no longer eligible")
    path = lexical_path(Path(row["local_path"]))
    root = lexical_path(library_dir)
    require_safe_path(path, root, allow_missing=False)
    relative = path.relative_to(root)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size != row["size_bytes"] or not relative.parts
            or any(part.casefold() == ".trash" for part in relative.parts)
            or (row["library_relative_path"] and relative != Path(row["library_relative_path"]))
            or not re.fullmatch(r"\.[a-zA-Z0-9]{1,10}", path.suffix)):
        raise ValueError("Invalid managed file")
    return _Snapshot(row, refs, path, work_actions._identity(path))


def _suggest(data_dir: Path, path: Path, row: sqlite3.Row) -> str:
    if row["role"] == "comic_archive":
        if path.suffix.lower() != ".cbz":
            raise ValueError("Invalid comic")
        kind = "comic"
    else:
        kind = (row["mime_type"] or "").split("/")[0].lower()
        if kind not in {"image", "audio", "video"}:
            kind = row["media_type"]
    if kind not in ("image", "video", "comic"):
        return ("audio" if kind == "audio" else "file") + "-" + _code(row["id"])

    from mediagent.core import naming_inference

    stem = naming_inference.suggest(data_dir, path, kind)
    # An undecodable frame or inconclusive caption still gets an English
    # label. Scope and file identity must pass the same checks at publication.
    if stem is None:
        return kind + "-" + _code(row["id"])
    if (not stem or len(stem) > 48 or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z][a-z0-9]*){0,5}", stem)
            or re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", stem)):
        raise ValueError("No safe English caption")
    return stem


def _code(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:6]


def _taken(con: sqlite3.Connection, entry_id: str, title: str, suffix: str) -> bool:
    # Cards are optional and can be stale. Check the ledger directly, including
    # bare manual titles and local names that differ from the managed basename.
    return con.execute(f"""
        SELECT 1 FROM library_entries WHERE display_name_override IS NOT NULL
          AND display_name_override COLLATE NOCASE IN (:name,:title)
          AND (display_name_override=:name COLLATE NOCASE
               OR substr(local_path,-length(:suffix))=:suffix COLLATE NOCASE)
        UNION ALL
        SELECT 1 FROM library_entries WHERE state='active' AND display_name_override IS NULL
          AND {_BASENAME}=:name COLLATE NOCASE AND id!=:id
        UNION ALL
        SELECT 1 FROM media_items mi CROSS JOIN media_files f ON f.media_item_id=mi.id
        CROSS JOIN library_entries e ON e.id=f.library_entry_id
        WHERE lower(mi.platform)='local' AND ({_ORIGINAL})=:name COLLATE NOCASE
          AND e.state='active' AND e.display_name_override IS NULL AND e.id!=:id
        LIMIT 1
    """, {"name": title + suffix, "title": title, "suffix": suffix, "id": entry_id}).fetchone() is not None


def _suffixes(suffix: str) -> tuple[str, ...]:
    # A single .jpg entry may be presented as .JPEG for one of its sources.
    return (".jpg", ".jpeg", ".jpe") if normalize_extension(suffix) == ".jpg" else (suffix,)


def name_new_entry(con: sqlite3.Connection, entry_id: str, file_id: int, key: str,
                   path: Path, mime_type: str | None) -> None:
    """Called only for a successful INSERT, under the same SQLite writer lock."""
    suffix = path.suffix.lower()
    mime = (mime_type or "").partition(";")[0].strip().lower()
    if (key.startswith("comic-source:") or suffix in {".srt", ".vtt", ".ass", ".ssa", ".sub"}
            or mime in {"text/vtt", "application/x-subrip"}):
        return
    cutoff = con.execute("SELECT value FROM schema_meta WHERE key='short_names_after_file_id'").fetchone()
    queued = db._table_exists(con, "auto_naming_queue")
    if not cutoff or file_id <= int(cutoff[0]):
        if queued:
            con.execute("DELETE FROM auto_naming_queue WHERE entry_id=?", (entry_id,))
        return
    # The VLM trigger and this fallback are mutually exclusive, including when
    # another connection toggles the model while a download is in flight.
    if queued and con.execute("SELECT 1 FROM auto_naming_queue WHERE entry_id=?", (entry_id,)).fetchone():
        return
    if suffix and not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
        return
    if key.startswith("comic:") or suffix == ".cbz":
        kind = "comic"
    else:
        family = mime.partition("/")[0]
        if family not in {"image", "video", "audio"}:
            family = (mimetypes.guess_type("media" + suffix)[0] or "").partition("/")[0]
        kind = {"image": "photo", "video": "video", "audio": "audio"}.get(family, "file")

    _ensure_name_indexes(con)
    # Probe other six-digit codes on collision. Never append a second suffix.
    start = int(_code(entry_id), 16)
    for offset in range(32):
        title = f"{kind}-{(start + offset) % (1 << 24):06x}"
        if not any(_taken(con, entry_id, title, ext) for ext in _suffixes(suffix)):
            con.execute("UPDATE library_entries SET display_name_override=? WHERE id=?",
                        (title + path.suffix, entry_id))
            return


def _label(con: sqlite3.Connection, entry_id: str, stem: str, suffix: str) -> str:
    for i in range(8):
        title = stem if not i else stem + "-" + _code(f"{entry_id}:{i}")
        if not any(_taken(con, entry_id, title, ext) for ext in _suffixes(suffix)):
            return title + suffix
    raise ValueError("Display name conflict")


def process_one(db_path: Path, data_dir: Path, library_dir: Path) -> bool:
    """Run at most one local inference, rechecking the lease and file before publishing."""
    if not db_path.is_file():
        return False
    with db.connect(db_path) as con:
        claim = _claim(con)
        if not claim:
            return False
        entry_id, token = claim
    blocked = False
    try:
        with db.connect(db_path) as con:
            con.execute("BEGIN")
            if not con.execute("""
                SELECT 1 FROM auto_naming_queue WHERE entry_id=? AND token=? AND lease_until>unixepoch()
            """, claim).fetchone():
                return False
            blocked = _operation_pending(con)
            snapshot = None if blocked else _snapshot(con, entry_id, library_dir)
        stem = _suggest(data_dir, snapshot.path, snapshot.entry) if snapshot else None
    except Exception:
        # A decoder/model failure must not abort collection or leak paths/captions.
        stem = None

    with db.connect(db_path) as con:
        con.execute("BEGIN IMMEDIATE")
        # A journaled move, even for another work, can briefly block a safe
        # snapshot. Retry from scratch only if we still own this exact lease.
        if blocked or _operation_pending(con):
            con.execute("""
                UPDATE auto_naming_queue SET token=NULL,lease_until=unixepoch()+5
                WHERE entry_id=? AND token=? AND lease_until>unixepoch()
            """, claim)
            return False
        if not con.execute("""
            DELETE FROM auto_naming_queue WHERE entry_id=? AND token=? AND lease_until>unixepoch()
        """, (entry_id, token)).rowcount:
            return False
        name = None
        try:
            if stem and _snapshot(con, entry_id, library_dir) == snapshot:
                name = _label(con, entry_id, stem, snapshot.path.suffix)
        except (OSError, ValueError):
            pass
        if name:
            con.execute("UPDATE library_entries SET display_name_override=? WHERE id=?", (name, entry_id))
            # The validated snapshot has no pending changes for this asset.
            # This display-only write triggers work_pending but cannot change
            # membership. Invalidate its cards without blocking media reads.
            con.execute("DELETE FROM work_pending WHERE asset_id=? AND legacy=0", (snapshot.entry["asset_id"],))
            con.execute("""
                UPDATE works SET revision=revision+1 WHERE id IN (
                    SELECT m.work_id FROM member_entries e JOIN work_members m ON m.id=e.member_id
                    WHERE e.entry_id=? AND e.role!='retired')
            """, (entry_id,))
            con.execute("UPDATE auto_naming SET named=named+1")
        else:
            con.execute("UPDATE auto_naming SET failed=failed+1")
    return True
