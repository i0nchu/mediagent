"""Paged, rebuildable work cards. Media access always checks authoritative membership."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from urllib.parse import quote

from mediagent.core import assets, db, intake_jobs, library_content, work_actions, works
from mediagent.core.filesystem import lexical_path, require_safe_path
from mediagent.core.storage import normalize_extension
from mediagent.core.tag_values import canonicalize_tags, tag_key
from mediagent.server import asset_media

_FAVORITE = "收藏"
_CURSOR_KEY = secrets.token_bytes(32)
_REFRESH_LOCK = threading.Lock()
_SEARCH_LOCK = threading.Lock()


def _tags(raw: str) -> list[str]:
    try:
        return canonicalize_tags(json.loads(raw), strict=True)
    except (ValueError, TypeError):
        return []


def _fields(*values: str | None) -> str:
    return "\n".join(value.casefold() for value in values if value)


def _origin_text(platform: str, author: str | None, remote_id: str, original: str | None) -> str:
    # Old IDs can contain a private path, or URL parameters. Never index them.
    key = remote_id if re.fullmatch(r"[\w.:-]{1,256}", remote_id or "") else None
    return _fields(platform, author, key, _filename(None, original, None, None) if original else None)


def _tag_index(work: str, member: str) -> str:
    return "\n" + _fields(*_tags(work), *_tags(member)) + "\n"


def member_filename(db_path: Path, member_id: str, entry_id: str, fallback: str) -> str:
    # Different local imports of one Entry can have different visible suffixes.
    # This is only the download label. The file is resolved independently.
    with db.connect(db_path) as con:
        if not db._table_exists(con, "work_cards"):
            return fallback
        card = con.execute("""
            SELECT filename FROM work_cards c WHERE member_id=? AND entry_id=? AND state='active'
              AND NOT EXISTS (SELECT 1 FROM work_dirty d WHERE d.work_id=c.work_id)
        """, (member_id, entry_id)).fetchone()
        if card:
            return card[0]
        # A background label can arrive while the preview is open. Resolve only
        # this member with the same source scope as the gallery, without writes.
        row = con.execute(f"""
            WITH batch_members AS (
                SELECT m.id,m.work_id,m.state,NOT EXISTS (
                    SELECT 1 FROM work_members s WHERE s.work_id=m.work_id
                    AND s.state IN ('active','removed') AND s.id!=m.id
                ) AS single
                FROM work_members m WHERE m.id=? AND m.state='active'
            ), mapped AS ({_MAPPED})
            SELECT e.display_name_override,e.local_path,e.library_relative_path,
                   (SELECT mi.metadata_json FROM mapped o CROSS JOIN media_items mi ON mi.id=o.media_item_id
                    WHERE lower(mi.platform)='local' ORDER BY o.media_item_id LIMIT 1) AS metadata
            FROM batch_members m JOIN member_entries link ON link.member_id=m.id
            JOIN library_entries e ON e.id=link.entry_id
            WHERE e.id=? AND e.state='active' AND link.role IN ('original','primary','comic_archive')
        """, (member_id, entry_id)).fetchone()
    if not row:
        return fallback
    return _filename(row["display_name_override"], asset_media._original_name(row["metadata"]),
                     row["local_path"], row["library_relative_path"]) or member_id


def _filename(override: str | None, original: str | None, path: str | None, relative: str | None) -> str:
    name = asset_media._basename(override or original or path, relative)
    if not name or name in {".", ".."} or any(c in name for c in "/\\:?"):
        return ""
    if override:
        # A legacy display override is a bare title, also used by ComicInfo.
        stored = Path(asset_media._basename(path, relative) or "")
        if name == stored.stem:
            return name + _visible_suffix(stored, original)
        # Automatic labels store a complete filename. Preserve a compatible
        # source extension per member, just as a later manual rename would.
        if original and Path(original).suffix and stored.suffix and name.endswith(stored.suffix):
            return Path(name).stem + _visible_suffix(stored, original)
    return name


def _visible_suffix(source: Path, original: str | None) -> str:
    suffix = Path(original).suffix if original else ""
    if original and not suffix:
        return ""
    if suffix and normalize_extension(suffix) == normalize_extension(source.suffix) != ".bin":
        return suffix
    return source.suffix


def _create(con: sqlite3.Connection) -> None:
    # member_count is populated only on the representative member of each
    # (work, state). A single-file library need not store a second set of cards.
    con.execute("""
        CREATE TABLE work_cards (
            member_id TEXT PRIMARY KEY, work_id TEXT NOT NULL, state TEXT NOT NULL,
            position INTEGER NOT NULL, created_at TEXT NOT NULL, work_date TEXT NOT NULL,
            asset_id TEXT, entry_id TEXT, filename TEXT NOT NULL, sort_name TEXT NOT NULL,
            media_type TEXT NOT NULL, mime_type TEXT, size_bytes INTEGER NOT NULL,
            available INTEGER NOT NULL, tag_index TEXT NOT NULL,
            member_count INTEGER NOT NULL, has_favorites INTEGER NOT NULL
        ) WITHOUT ROWID
    """)
    con.execute("CREATE INDEX card_position ON work_cards(work_id,state,position,member_id)")
    con.execute("CREATE UNIQUE INDEX card_cover ON work_cards(work_id,state) WHERE member_count>0")
    con.execute("""
        CREATE TABLE card_origins (
            member_id TEXT NOT NULL, source_id INTEGER NOT NULL, state TEXT NOT NULL,
            platform TEXT NOT NULL, lookup TEXT NOT NULL, PRIMARY KEY(member_id,source_id)
        ) WITHOUT ROWID
    """)
    con.execute("""
        CREATE TABLE card_counts (
            state TEXT, field TEXT, value TEXT, n INTEGER NOT NULL,
            PRIMARY KEY(state,field,value)
        ) WITHOUT ROWID
    """)
    for table, buckets in (
        ("work_cards", [("members", "''", "1"), ("works", "''", "({row}.member_count>0)"),
                        ("media_types", "{row}.media_type", "1")]),
        ("card_origins", [("platforms", "{row}.platform", "1")]),
    ):
        for event, row, sign in (("INSERT", "NEW", "+"), ("DELETE", "OLD", "-")):
            values = ", ".join(
                f"({row}.state,'{field}',{value.format(row=row)},{sign}{delta.format(row=row)})"
                for field, value, delta in buckets
            )
            con.execute(f"""
                CREATE TRIGGER {table}_{event} AFTER {event} ON {table}
                BEGIN
                    INSERT INTO card_counts VALUES {values}
                    ON CONFLICT(state,field,value) DO UPDATE SET n=n+excluded.n;
                END
            """)
    con.execute("CREATE TABLE card_version (token TEXT NOT NULL)")
    con.execute("INSERT INTO card_version VALUES (lower(hex(randomblob(16))))")
    con.execute("INSERT OR IGNORE INTO work_dirty SELECT id FROM works")


def _create_sort_indexes(con: sqlite3.Connection) -> None:
    # Build these in sorted order once, not as six random writes for each
    # imported card. IF NOT EXISTS also permits resuming a partial backfill.
    for name, column in (("date", "created_at"), ("name", "sort_name"), ("bytes", "size_bytes")):
        con.execute(f"CREATE INDEX IF NOT EXISTS card_member_{name} ON work_cards(state,{column},member_id)")
        key = "work_date" if name == "date" else column
        con.execute(f"""CREATE INDEX IF NOT EXISTS card_work_{name} ON work_cards(state,{key},work_id)
                         WHERE member_count>0""")


# Use the same ranking for the list and the protected media route. Never
# expose a raw page or companion as a substitute for a missing finished file.
_ENTRY = """
    SELECT link.entry_id FROM member_entries link
    JOIN library_entries e ON e.id=link.entry_id
    JOIN asset_representations r ON r.library_entry_id=e.id
    JOIN assets a ON a.id=r.asset_id
    WHERE link.member_id=m.id AND link.role IN ('original','primary','comic_archive')
      AND a.state IN ('active','removed') AND e.state IN ('active','removed')
      AND EXISTS (SELECT 1 FROM work_assets wa WHERE wa.work_id=m.work_id AND wa.asset_id=a.id)
    ORDER BY (e.state='active' AND r.active=1 AND a.state='active') DESC,
             CASE link.role WHEN 'comic_archive' THEN 0 WHEN 'primary' THEN 1 ELSE 2 END,
             e.created_at, e.id
    LIMIT 1
"""


def resolve_entry(db_path: Path, work_id: str, member_id: str) -> tuple[str, str] | None:
    if not db_path.is_file():
        return None
    with db.connect(db_path) as con:
        row = con.execute(f"""
            SELECT r.asset_id, e.id
            FROM work_members m JOIN works w ON w.id=m.work_id
            JOIN library_entries e ON e.id=({_ENTRY})
            JOIN asset_representations r ON r.library_entry_id=e.id
            JOIN assets a ON a.id=r.asset_id
            WHERE w.id=? AND m.id=? AND w.removed_at IS NULL AND m.state='active'
              AND e.state='active' AND r.active=1 AND a.state='active'
              AND NOT EXISTS (SELECT 1 FROM work_pending WHERE asset_id=r.asset_id)
              AND NOT EXISTS (SELECT 1 FROM media_files f WHERE f.library_entry_id=e.id
                              AND f.file_health IN ('missing','corrupt','invalid','purged'))
        """, (work_id, member_id)).fetchone()
        return (row[0], row[1]) if row else None


def _rename_scope(con: sqlite3.Connection, work_id: str, member_id: str, entry_id: str,
                  expected_revision: int) -> tuple[Path, int]:
    work_actions.guard_no_pending(con)
    row = con.execute(f"""
        SELECT w.review, w.revision, w.mode, w.removed_at, m.state, e.id, e.local_path,
               r.asset_id, r.representation_role, a.media_type,
               (e.state='active' AND r.active=1 AND a.state='active') AS available
        FROM work_members m JOIN works w ON w.id=m.work_id
        LEFT JOIN library_entries e ON e.id=({_ENTRY})
        LEFT JOIN asset_representations r ON r.library_entry_id=e.id
        LEFT JOIN assets a ON a.id=r.asset_id
        WHERE w.id=? AND m.id=?
    """, (work_id, member_id)).fetchone()
    if not row or row["state"] != "active" or row["removed_at"]:
        raise ValueError("not_found")
    if row["id"] != entry_id:
        raise ValueError("scope_conflict")
    if row["revision"] != expected_revision:
        raise ValueError("revision_conflict")
    if not row["available"] or not row["local_path"] or con.execute("""
        SELECT 1 FROM media_files WHERE library_entry_id=?
        AND file_health IN ('missing','corrupt','invalid','purged') LIMIT 1
    """, (entry_id,)).fetchone():
        raise ValueError("content_unavailable")
    if con.execute("""
        SELECT 1 FROM work_pending WHERE asset_id=:asset
        UNION ALL SELECT 1 FROM library_operations WHERE library_entry_id=:entry AND state='planned'
        UNION ALL SELECT 1 FROM asset_operations WHERE asset_id=:asset
            AND state IN ('planned','partial','cleanup_pending') LIMIT 1
    """, {"asset": row["asset_id"], "entry": entry_id}).fetchone():
        raise ValueError("operation_pending")
    # Each surviving or restorable member counts once, regardless of source
    # aliases or whether it shares the same work with another member.
    references, review = con.execute("""
        SELECT count(*), max(w.review)
        FROM member_entries e JOIN work_members m ON m.id=e.member_id JOIN works w ON w.id=m.work_id
        WHERE e.entry_id=? AND e.role!='retired' AND m.state!='purged'
    """, (entry_id,)).fetchone()
    if row["review"] or review:
        raise ValueError("needs_review")
    source = lexical_path(Path(row["local_path"]))
    if row["media_type"] == "comic" or row["representation_role"] == "comic_archive":
        if row["mode"] != "whole" or row["representation_role"] != "comic_archive" or source.suffix.lower() != ".cbz":
            raise ValueError("scope_conflict")
    return source, references


def rename_member(db_path: Path, library_root: Path, work_id: str, member_id: str, *,
                  entry_id: str, expected_revision: int, name: str, dry_run: bool,
                  expected_references: int | None) -> dict[str, Any]:
    """Rename the selected presentation with explicit consent for every shared use."""
    refresh(db_path)
    with db.connect(db_path) as con:
        con.execute("BEGIN")
        source, references = _rename_scope(con, work_id, member_id, entry_id, expected_revision)
    if (not dry_run or expected_references is not None) and references != expected_references:
        raise ValueError("references_conflict")
    root = library_root.resolve()
    require_safe_path(source, root, allow_missing=False)
    if not source.is_file():
        raise ValueError("content_unavailable")
    stamp = work_actions._identity(source)
    try:
        suffix = _visible_suffix(source, member_filename(db_path, member_id, entry_id, source.name))
        visible, title = library_content._renamed_filename(source.with_suffix(suffix), name)
        filename, _ = library_content._renamed_filename(source, title + source.suffix)
        if (visible != name or name != title + suffix or Path(name).suffix != suffix or name.startswith(".")
                or re.search(r'[<>:"|?*\x7f-\x9f\u202a-\u202e\u2066-\u2069]', name)
                or re.match(r"(?i)^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]) *(?:\.|$)", name)):
            raise ValueError
    except ValueError:
        raise ValueError("invalid_filename") from None
    target = source.with_name(filename)
    require_safe_path(target, root, allow_missing=True)

    def revalidate(connection):
        actual, affected = _rename_scope(connection, work_id, member_id, entry_id, expected_revision)
        if actual != source:
            raise ValueError("revision_conflict")
        if affected != references:
            raise ValueError("references_conflict")
        require_safe_path(source, root, allow_missing=False)
        require_safe_path(target, root, allow_missing=True)
        if stamp != work_actions._identity(source):
            raise ValueError("content_unavailable")
        if connection.execute(
            "SELECT 1 FROM library_entries WHERE local_path=? AND id!=? LIMIT 1", (str(target), entry_id)
        ).fetchone():
            raise FileExistsError
        # A generated name can differ from the on-disk basename. Keep the
        # existing same-directory conflict check for these visible names too.
        labels = connection.execute("""
            SELECT local_path FROM library_entries WHERE display_name_override IS NOT NULL
            AND display_name_override=? COLLATE NOCASE AND id!=? AND state='active'
        """, (filename, entry_id))
        if any(Path(row[0]).parent == target.parent for row in labels):
            raise FileExistsError

    if target.name != source.name and target.exists():
        raise FileExistsError
    result: dict[str, Any] = {"filename": visible, "references": references}
    if dry_run:
        with db.connect(db_path) as con:
            revalidate(con)
        return result
    library_content.rename_entry(
        db_path, entry_id=entry_id, name=filename, library_root=root, revalidate=revalidate,
    )
    refresh(db_path)
    with db.connect(db_path) as con:
        # Always include the current work. Bound the remaining updates to
        # the size of a client window even for heavily reused files.
        revisions = dict(con.execute("""
            SELECT id, revision FROM works WHERE id=?
            UNION ALL
            SELECT DISTINCT w.id, w.revision FROM member_entries e
            JOIN work_members m ON m.id=e.member_id JOIN works w ON w.id=m.work_id
            WHERE e.entry_id=? AND e.role!='retired' AND m.state!='purged' AND w.id!=?
            LIMIT 100
        """, (work_id, entry_id, work_id)))
        result.update(revision=revisions[work_id], revisions=revisions)
    return result


# The projection never sees file_key, local directories, download context or source URLs.
# A source linked to one member must not match a sibling's filters.
_MAPPED = """
        SELECT m.id, m.state, f.media_item_id
        FROM batch_members m
        CROSS JOIN member_files ref ON ref.member_id=m.id
        CROSS JOIN media_files f ON f.id=ref.media_file_id
        UNION
        SELECT m.id, m.state, s.media_item_id
        FROM batch_members m CROSS JOIN work_sources s ON s.work_id=m.work_id
        WHERE m.single OR NOT EXISTS (SELECT 1 FROM member_files mf WHERE mf.member_id=m.id)
"""

_ORIGINS = f"""
    INSERT INTO card_origins(member_id,source_id,state,platform,lookup)
    WITH mapped AS ({_MAPPED})
    SELECT t.id, t.media_item_id, t.state, lower(mi.platform),
           origin_text(mi.platform,mi.author_name,mi.remote_id,
                       CASE WHEN lower(mi.platform)='local' THEN original_name(mi.metadata_json) END)
    FROM mapped t CROSS JOIN media_items mi ON mi.id=t.media_item_id
"""

_CARDS = f"""
    INSERT INTO work_cards
    WITH contents AS MATERIALIZED (
        SELECT m.id, m.work_id, m.state, m.position, m.created_at, w.created_at AS work_date,
               r.asset_id, e.id AS entry_id, b.mime_type, COALESCE(b.size_bytes,0) AS size_bytes,
               a.media_type AS parent_type,
               COALESCE(NULLIF(card_name(e.display_name_override,
                    (SELECT original_name(mi.metadata_json) FROM card_origins o
                     JOIN media_items mi ON mi.id=o.source_id
                     WHERE o.member_id=m.id AND o.platform='local' ORDER BY o.source_id LIMIT 1),
                    e.local_path,e.library_relative_path),''), m.id) AS filename,
               COALESCE(m.state='active' AND w.removed_at IS NULL AND e.state='active'
                    AND r.active=1 AND a.state='active' AND NOT EXISTS (
                        SELECT 1 FROM media_files f WHERE f.library_entry_id=e.id
                        AND f.file_health IN ('missing','corrupt','invalid','purged')
                    ),0) AS available,
               tag_index(w.tags_json,m.tags_json) AS tags,
               is_favorite(m.tags_json) AS favorite
        FROM batch_members m
        JOIN works w ON w.id=m.work_id
        LEFT JOIN library_entries e ON e.id=({_ENTRY})
        LEFT JOIN content_blobs b ON b.id=e.content_blob_id
        LEFT JOIN asset_representations r ON r.library_entry_id=e.id
        LEFT JOIN assets a ON a.id=r.asset_id
    ),
    members AS (
        SELECT *,media_kind(parent_type,mime_type,filename) AS kind FROM contents
    )
    SELECT id,work_id,state,position,created_at,work_date,asset_id,entry_id,
           filename,casefold(filename),kind,mime_type,size_bytes,available,tags,
           CASE WHEN row_number() OVER g=1 THEN count(*) OVER g ELSE 0 END,
           max(favorite) OVER g
    FROM members
    WINDOW g AS (PARTITION BY work_id,state ORDER BY available DESC,
            kind IN ('image','video','comic') DESC, position,id
            ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)
"""


def _project(con: sqlite3.Connection, batch_size: int) -> None:
    con.execute("CREATE TEMP TABLE batch (work_id TEXT PRIMARY KEY) WITHOUT ROWID")
    con.execute("INSERT INTO batch SELECT work_id FROM work_dirty LIMIT ?", (batch_size,))
    con.execute("""
        CREATE TEMP TABLE batch_members AS
        SELECT m.id,m.work_id,m.position,m.created_at,m.state,m.tags_json,
               count(*) OVER (PARTITION BY m.work_id)=1 AS single
        FROM work_members m WHERE m.work_id IN batch AND m.state IN ('active','removed')
    """)
    con.execute("DELETE FROM card_origins WHERE member_id IN (SELECT member_id FROM work_cards WHERE work_id IN batch)")
    con.execute("DELETE FROM work_cards WHERE work_id IN batch")
    con.execute(_ORIGINS)
    con.execute(_CARDS)
    con.execute("DELETE FROM work_dirty WHERE work_id IN batch")
    con.execute("UPDATE card_version SET token=lower(hex(randomblob(16)))")
    con.execute("DROP TABLE batch_members")
    con.execute("DROP TABLE batch")


def refresh(db_path: Path, *, batch_size: int = 512) -> None:
    """Serialize projection misses, not ordinary reads. Each bounded batch commits separately."""
    if not db_path.is_file():
        raise sqlite3.OperationalError("missing work database")
    with db.connect(db_path) as con:
        if con.execute("SELECT 1 FROM work_pending LIMIT 1").fetchone():
            works.sync_pending(db_path)
        ready = con.execute("SELECT 1 FROM sqlite_master WHERE name='card_version'").fetchone()
        if ready and not con.execute("SELECT 1 FROM work_dirty LIMIT 1").fetchone():
            return
        with _REFRESH_LOCK:
            con.execute("PRAGMA cache_size=-8192")
            asset_media._register_filters(con)
            con.create_function("card_name", 4, _filename)
            con.create_function("origin_text", 4, _origin_text)
            con.create_function("tag_index", 2, _tag_index)
            con.create_function("is_favorite", 1, lambda s: _FAVORITE in _tags(s))
            con.execute("BEGIN IMMEDIATE")
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name='card_version'").fetchone():
                _create(con)
            while con.execute("SELECT 1 FROM work_dirty LIMIT 1").fetchone():
                _project(con, max(1, min(1024, batch_size)))
                if not con.execute("SELECT 1 FROM work_dirty LIMIT 1").fetchone():
                    break
                con.commit()
                con.execute("BEGIN IMMEDIATE")
            _create_sort_indexes(con)


def _cursor(scope: bytes, row_key: str, offset: int, backward: bool) -> str:
    # The anchor's opaque ID suffices. Re-read sort keys in the same revision
    # instead of putting names, tags or search terms in a transferable cursor.
    body = json.dumps([row_key, offset, backward], separators=(",", ":")).encode()
    signature = hmac.digest(_CURSOR_KEY, scope + body, "sha256")
    return base64.urlsafe_b64encode(signature + body).decode("ascii")


def _unpack(scope: bytes, token: str) -> tuple[str, int, bool]:
    if not token.isascii() or len(token) > 1024:
        raise ValueError("invalid_cursor")
    try:
        raw = base64.b64decode(token, altchars=b"-_", validate=True)
    except binascii.Error:
        raise ValueError("invalid_cursor") from None
    if not hmac.compare_digest(raw[:32], hmac.digest(_CURSOR_KEY, scope + raw[32:], "sha256")):
        raise ValueError("stale_cursor")
    return tuple(json.loads(raw[32:]))


def _filters(params: dict, *, scan: bool = False) -> tuple[str, str]:
    member = []
    if params["kind"]:
        member.append("x.media_type=:kind")
    if params["tag"]:
        member.append("instr(x.tag_index,:tag)>0")
        if params["member_favorite"]:
            # A work-level favorite does not select every child. Keep using
            # the compact tag index above to restrict the JSON lookup.
            member.append("""EXISTS (
                SELECT 1 FROM work_members m JOIN works w ON w.id=m.work_id
                WHERE m.id=x.member_id AND (w.mode='whole' OR EXISTS (
                    SELECT 1 FROM json_each(m.tags_json) WHERE value='收藏'
                )))""")
    source = []
    if params["platform"]:
        source.append("o.platform=:platform")
    if params["query"]:
        source.append("(instr(x.sort_name,:query) OR instr(x.tag_index,:query) OR instr(o.lookup,:query))")
    on_source = " AND ".join(source) or "1"
    if scan and params["query"] and not params["platform"]:
        member.append("""(instr(x.sort_name,:query) OR instr(x.tag_index,:query) OR
                           x.member_id IN (SELECT member_id FROM card_origins WHERE instr(lookup,:query)))""")
    elif params["query"] and not params["platform"]:
        member.append("""(instr(x.sort_name,:query) OR instr(x.tag_index,:query) OR
                           EXISTS (SELECT 1 FROM card_origins o
                                   WHERE o.member_id=x.member_id AND instr(o.lookup,:query)))""")
    elif source:
        member.append(f"""EXISTS (SELECT 1 FROM card_origins o
                                  WHERE o.member_id=x.member_id AND {on_source})""")
    return " AND ".join(member), on_source


def _render(con, row, view, member_filter, source_filter, params):
    work_id, member = row["work_id"], row["member_id"]
    viewing_work = view == "works"
    if not viewing_work or not row["member_count"]:
        cover = con.execute("""
            SELECT member_id,member_count,has_favorites FROM work_cards
            WHERE work_id=? AND state=? AND member_count>0
        """, (work_id, row["state"])).fetchone()
    else:
        cover = row
    count = cover["member_count"]
    matched = count
    origin_member = member
    if viewing_work and member_filter:
        hit = con.execute(f"""
            SELECT count(*) AS n, min(x.member_id) AS first_match FROM work_cards x
            WHERE x.work_id=:work AND x.state=:state AND {member_filter}
        """, dict(params, work=work_id)).fetchone()
        matched = hit["n"]
        origin_member = hit["first_match"]
    source = con.execute(f"""
        SELECT o.platform, mi.author_name, mi.source_url
        FROM work_cards x JOIN card_origins o ON o.member_id=x.member_id
        JOIN media_items mi ON mi.id=o.source_id
        WHERE x.member_id=:member AND {source_filter}
        ORDER BY o.source_id LIMIT 1
    """, dict(params, member=origin_member)).fetchone()
    url = source["source_url"] if source else None
    if url and not intake_jobs.is_safe_http_url(url):
        url = None
    own_work = viewing_work or row["mode"] == "whole"
    work_tags = _tags(row["work_tags"])
    inherited = [] if own_work else [t for t in work_tags if t != _FAVORITE]
    kind, mime = row["media_type"], row["mime_type"]
    previews = {"image": asset_media.IMAGE_TYPES, "audio": asset_media.NATIVE_AUDIO_MIME,
                "video": asset_media.NATIVE_VIDEO_MIME}
    preview = kind if kind == "comic" or mime in previews.get(kind, ()) else "download"
    base = f"/api/works/{quote(work_id, safe='')}/members/{quote(member, safe='')}"
    has_thumb = bool(row["available"]) and kind in {"image", "comic", "video"}
    return {
        "item_key": work_id if viewing_work else member,
        "work_id": work_id, "member_id": None if viewing_work else member,
        "cover_member_id": cover["member_id"],
        "mode": row["mode"], "revision": row["revision"], "review": bool(row["review"]),
        "work_removed": row["removed_at"] is not None,
        "member_count": count, "matched_count": matched, "has_favorites": bool(cover["has_favorites"]),
        "asset_id": row["asset_id"], "entry_id": row["entry_id"], "sibling_count": count,
        "filename": row["filename"], "size_bytes": row["size_bytes"],
        "media_type": kind, "mime_type": mime, "preview_kind": preview,
        "tags": work_tags if own_work else _tags(row["local_tags"]),
        "inherited_tags": inherited, "lifecycle_state": row["state"],
        "created_at": row["work_date"] if viewing_work else row["created_at"],
        "platform": source["platform"] if source else "local",
        "author_name": source["author_name"] if source else None, "source_url": url,
        "has_thumbnail": has_thumb,
        "thumbnail_url": base + "/thumbnail" if has_thumb else None,
        "media_url": base + "/media" if row["available"] else None,
    }


def _page(con, *, view, sort, limit, cursor, anchor_id, anchor_offset, params):
    viewing_work = view == "works"
    token = con.execute("SELECT token FROM card_version").fetchone()[0]
    scope = hashlib.sha256(json.dumps([view, sort, params, token], sort_keys=True).encode()).digest()
    backward = False
    offset = anchor_offset if anchor_id else 0
    if cursor:
        anchor_id, offset, backward = _unpack(scope, cursor)
    item_key = "work_id" if viewing_work else "member_id"
    date = "work_date" if viewing_work else "created_at"
    column = {"name": "sort_name", "size": "size_bytes", "largest": "size_bytes"}.get(sort, date)
    descending = sort in {"newest", "size", "largest"}
    if params["work"] and sort in {"newest", "position"}:
        column, descending = "position", False
    if backward:
        descending = not descending
    direction = "DESC" if descending else "ASC"
    member_filter, source_filter = _filters(params)
    constraints = ["x.state=:state"]
    if viewing_work:
        constraints.append("x.member_count>0")
    if params["work"]:
        constraints.append("x.work_id=:work")
    if params["asset"]:
        constraints.append("x.work_id IN (SELECT work_id FROM work_assets WHERE asset_id=:asset)")
    if member_filter:
        # All predicates must hold on the *same* member and source, not a
        # mix of an author's photo and another contributor's video.
        if params["query"] and not (params["work"] or params["asset"]):
            # Substring matching cannot seek a SQLite B-tree. Scan the two compact
            # projections sequentially instead of making random origin lookups for
            # every visible member. Unary + keeps SQLite off the ordering indexes.
            scan_filter, _ = _filters(params, scan=True)
            constraints.append(f"""x.{item_key} IN (
                SELECT x.{item_key} FROM work_cards x WHERE +x.state=:state AND {scan_filter})""")
        elif viewing_work:
            constraints.append(f"""EXISTS (SELECT 1 FROM work_cards candidate
                WHERE candidate.work_id=x.work_id AND candidate.state=x.state
                AND {member_filter.replace('x.', 'candidate.')})""")
        else:
            constraints.append(member_filter)
    if anchor_id:
        anchor = con.execute(f"""
            SELECT x.{column} AS position_key FROM work_cards x
            WHERE x.{item_key}=:anchor AND {" AND ".join(constraints)}
        """, dict(params, anchor=anchor_id)).fetchone()
        if not anchor:
            raise ValueError("stale_cursor")
        params.update(mark=anchor[0], anchor=anchor_id)
        if sort == "position" and not cursor:
            # A remembered member may have a new rank after earlier siblings
            # were removed. Count the matching prefix once on explicit seek.
            # Subsequent pages carry this rank in their signed cursors.
            offset = con.execute(f"""
                SELECT count(*) FROM work_cards x
                WHERE {" AND ".join(constraints)} AND x.position<:mark
            """, params).fetchone()[0]
        operator = ("<" if descending else ">") + ("" if cursor else "=")
        constraints.append(f"(x.{column},x.{item_key}) {operator} (:mark,:anchor)")
    rows = con.execute(f"""
        SELECT x.*, w.mode, w.revision, w.review, w.removed_at, w.tags_json AS work_tags, m.tags_json AS local_tags
        FROM work_cards x JOIN works w ON w.id=x.work_id JOIN work_members m ON m.id=x.member_id
        WHERE {" AND ".join(constraints)}
        ORDER BY x.{column} {direction},x.{item_key} {direction}
        LIMIT :limit
    """, dict(params, limit=limit+1)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    if backward:
        rows.reverse()
        offset = max(0, offset-len(rows))
    facets = {"platforms": [], "media_types": []}
    total = 0
    for key, value, n in con.execute("SELECT field,value,n FROM card_counts WHERE state=? AND n>0 "
                                     "ORDER BY field,value", (params["state"],)):
        if key == view:
            total = n
        elif key in facets:
            facets[key].append(value)
    if params["work"]:
        total = con.execute("""
            SELECT member_count FROM work_cards WHERE state=:state AND work_id=:work AND member_count>0
        """, params).fetchone()
        total = total[0] if total else 0
    has_prev = more if backward else offset > 0
    has_next = bool(rows) if backward else more
    if member_filter or params["asset"]:
        total = None if has_next or has_prev else len(rows)
    rendered = [_render(con, row, view, member_filter, source_filter, params) for row in rows]
    # Count once per distinct visible Entry, including references that can still
    # be restored. Drive indexed lookups from the bounded page, never the library.
    if params["state"] == "active" and rendered:
        visible = list({card["entry_id"] for card in rendered})
        references = dict(con.execute("""
            SELECT e.entry_id, COUNT(*) FROM json_each(?) keys
            CROSS JOIN member_entries e ON e.entry_id=keys.value
            CROSS JOIN work_members m ON m.id=e.member_id
            WHERE e.role!='retired' AND m.state!='purged' GROUP BY e.entry_id
        """, (json.dumps(visible),)))
        for card in rendered:
            card["references"] = references.get(card["entry_id"], 0)
    return {
        "assets": rendered, "count": len(rows), "total": total, "offset": offset,
        "unit": view, "total_known": total is not None, "facets": facets, "has_more": has_next,
        "next_cursor": _cursor(scope, rows[-1][item_key], offset+len(rows), False) if rows and has_next else None,
        "prev_cursor": _cursor(scope, rows[0][item_key], offset, True) if rows and has_prev else None,
    }


def query_works(db_path: Path, *, view: str = "works", work_id: str | None = None,
                asset_id: str | None = None, query: str = "", tag: str = "", media_type: str = "",
                platform: str = "", state: str = "active", sort: str = "newest", cursor: str | None = None,
                limit: int = 48, anchor_id: str | None = None, anchor_offset: int = 0) -> dict[str, Any]:
    """Read a stable snapshot with keyset paging and optional within-work position seeking."""
    if (view not in {"works", "members"} or (work_id and view != "members")
            or sort not in {"newest", "oldest", "size", "largest", "name", "position"}
            or (sort == "position" and not work_id)
            or state not in {"active", "removed"} or not 1 <= limit <= 200
            or (cursor and anchor_id) or anchor_offset < 0):
        raise ValueError("invalid_query")
    if not db_path.is_file():
        raise sqlite3.OperationalError("missing work database")
    # Serialize substring scans before opening a read snapshot. A burst of
    # search input cannot multiply full-scan memory or pin multiple WAL readers.
    with (_SEARCH_LOCK if query else nullcontext()), db.connect(db_path) as con:
        for _ in range(3):
            con.execute("BEGIN")
            if (not con.execute("SELECT 1 FROM sqlite_master WHERE name='card_version'").fetchone()
                    or con.execute("SELECT 1 FROM work_dirty LIMIT 1").fetchone()
                    or con.execute("SELECT 1 FROM work_pending LIMIT 1").fetchone()):
                con.rollback()
                refresh(db_path)
                continue
            params = {
                "work": work_id or "", "state": state,
                "asset": (assets.resolve_asset_id(con, asset_id) or asset_id) if asset_id else "",
                "query": (query or "").strip().casefold(),
                "kind": (media_type or "").strip().lower(),
                "platform": (platform or "").strip().lower(),
                "tag": "\n" + tag_key(tag.strip()) + "\n" if tag and tag.strip() else "",
                "member_favorite": view == "members" and (tag or "").strip() == _FAVORITE,
            }
            return _page(con, view=view, sort=sort, limit=limit, cursor=cursor, anchor_id=anchor_id,
                         anchor_offset=anchor_offset, params=params)
    raise sqlite3.OperationalError("work catalog changed during refresh")
