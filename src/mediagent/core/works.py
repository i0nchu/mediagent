"""Work identity and the incremental bridge from the managed media ledger.

Source membership, storage equality and legacy Asset identity are distinct.
Producers commit the affected asset keys with the data, even during recovery.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from uuid import uuid4

from mediagent.core import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS works(
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK(mode IN ('whole','parts')),
    revision INTEGER NOT NULL DEFAULT 1,
    removed_at TEXT,
    review INTEGER NOT NULL DEFAULT 0 CHECK(review IN (0,1)),
    tags_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS work_sources(
    work_id TEXT NOT NULL REFERENCES works(id),
    media_item_id INTEGER NOT NULL UNIQUE REFERENCES media_items(id),
    PRIMARY KEY(work_id,media_item_id)
);
CREATE TABLE IF NOT EXISTS work_assets(
    work_id TEXT NOT NULL REFERENCES works(id),
    asset_id TEXT NOT NULL REFERENCES assets(id),
    PRIMARY KEY(work_id,asset_id)
);
CREATE INDEX IF NOT EXISTS work_assets_legacy ON work_assets(asset_id,work_id);
CREATE TABLE IF NOT EXISTS work_members(
    id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL REFERENCES works(id),
    position INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('active','removed','purged')),
    removed_at TEXT,
    detached INTEGER NOT NULL DEFAULT 0 CHECK(detached IN (0,1)),
    tags_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE(work_id,position)
);
CREATE INDEX IF NOT EXISTS members_by_state ON work_members(work_id,state,position);
CREATE TABLE IF NOT EXISTS member_entries(
    member_id TEXT NOT NULL REFERENCES work_members(id),
    entry_id TEXT NOT NULL REFERENCES library_entries(id),
    role TEXT NOT NULL,
    PRIMARY KEY(member_id,entry_id)
);
CREATE INDEX IF NOT EXISTS members_by_entry ON member_entries(entry_id,member_id);
CREATE TABLE IF NOT EXISTS member_files(
    member_id TEXT NOT NULL REFERENCES work_members(id),
    media_file_id INTEGER NOT NULL UNIQUE REFERENCES media_files(id),
    PRIMARY KEY(member_id,media_file_id)
);
CREATE TABLE IF NOT EXISTS work_operations (
            id TEXT PRIMARY KEY, digest TEXT NOT NULL, action TEXT NOT NULL,
            targets_json TEXT NOT NULL, manifest TEXT NOT NULL,
            result_json TEXT, created_at TEXT NOT NULL
        );
CREATE UNIQUE INDEX IF NOT EXISTS idx_work_pending
           ON work_operations((1)) WHERE result_json IS NULL;
CREATE INDEX IF NOT EXISTS idx_work_expiry ON work_members(removed_at)
           WHERE detached=1 AND state='removed';
CREATE TABLE IF NOT EXISTS work_dirty(work_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS work_pending(asset_id TEXT PRIMARY KEY, legacy INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS work_file_links ON media_files(media_item_id,library_entry_id,id);
CREATE INDEX IF NOT EXISTS work_removal_history ON library_operations(library_entry_id,operation_type,created_at DESC);
"""


def ensure_schema(c: sqlite3.Connection) -> None:
    c.executescript(_SCHEMA)
    for table, columns, owner in (
        ("assets", "metadata_json,state,merged_into_asset_id", "NEW.id"),
        ("asset_sources", "asset_id", "NEW.asset_id"),
        (
            "asset_representations",
            "asset_id,active,representation_role",
            "NEW.asset_id",
        ),
        (
            "media_items",
            "author_name,metadata_json,source_url,media_type",
            "(SELECT asset_id FROM asset_sources WHERE media_item_id=NEW.id)",
        ),
        (
            "media_files",
            "library_entry_id,file_health,mime_type,size_bytes,status",
            "(SELECT asset_id FROM asset_sources WHERE media_item_id=NEW.media_item_id)",
        ),
        (
            "library_entries",
            "state,local_path,display_name_override,content_blob_id",
            "(SELECT asset_id FROM asset_representations WHERE library_entry_id=NEW.id)",
        ),
    ):
        changed = " OR ".join(f"NEW.{k} IS NOT OLD.{k}" for k in columns.split(","))
        for event, clause in (("insert", "INSERT"), ("update", f"UPDATE OF {columns}")):
            when = f"WHEN {changed}" if event == "update" else ""
            c.execute(f"""
                CREATE TRIGGER IF NOT EXISTS work_{table}_{event} AFTER {clause} ON {table} {when}
                BEGIN
                    INSERT INTO work_pending(asset_id) SELECT {owner} WHERE {owner} IS NOT NULL
                    ON CONFLICT DO NOTHING;
                END
            """)
    for table, field in (("works", "id"), ("work_members", "work_id")):
        for event in ("INSERT", "UPDATE", "DELETE"):
            record = "OLD" if event == "DELETE" else "NEW"
            c.execute(f"""
                CREATE TRIGGER IF NOT EXISTS dirty_{table}_{event} AFTER {event} ON {table}
                BEGIN
                    INSERT INTO work_dirty VALUES ({record}.{field}) ON CONFLICT DO NOTHING;
                END
            """)


def _tags(raw: str) -> str:
    try:
        values = json.loads(raw).get("tags", [])
    except (ValueError, AttributeError):
        values = []
    return json.dumps(
        [t for t in values if isinstance(t, str)] if isinstance(values, list) else [],
        ensure_ascii=False,
    )


def _new_work(c, asset, mode, review, created, *, copy_tags):
    wid = "w_" + uuid4().hex
    c.execute(
        "INSERT INTO works(id,mode,review,tags_json,created_at) VALUES(?,?,?,?,?)",
        (
            wid,
            mode,
            int(review),
            _tags(asset["metadata_json"]) if copy_tags else "[]",
            created,
        ),
    )
    return wid


def _link(c, wid, sources, asset_id):
    c.execute("INSERT OR IGNORE INTO work_assets VALUES(?,?)", (wid, asset_id))
    c.executemany(
        "INSERT OR IGNORE INTO work_sources VALUES(?,?)",
        ((wid, sid) for sid in sources),
    )


def _entries(c, aid):
    return c.execute(
        """
        SELECT ar.library_entry_id AS eid,ar.representation_role AS role,le.created_at,le.state,
               le.removed_at, (SELECT reason FROM library_operations o
                 WHERE o.library_entry_id=le.id AND o.operation_type='remove'
                 ORDER BY created_at DESC LIMIT 1) AS reason
        FROM asset_representations ar JOIN library_entries le ON le.id=ar.library_entry_id
        WHERE ar.asset_id=? ORDER BY le.created_at,le.id
    """,
        (aid,),
    ).fetchall()


def _bind(c, wid, position, rows, *, force_single=False):
    """Keep the same member when a source slot receives a new representation."""
    bindings = set()
    for entry, file in rows:
        if file and file["member_id"]:
            bindings.add(file["member_id"])
        else:
            # A V1 representation may predate its first completed source slot.
            # Once claimed, the same bytes in another slot need a new member.
            prior = c.execute(
                """
                SELECT m.id FROM work_members m JOIN member_entries e ON e.member_id=m.id
                WHERE m.work_id=? AND e.entry_id=?
                  AND (? OR NOT EXISTS (SELECT 1 FROM member_files f WHERE f.member_id=m.id))
                LIMIT 1
            """,
                (wid, entry["eid"], file is None),
            ).fetchone()
            if prior:
                bindings.add(prior[0])
    if force_single:
        first = c.execute(
            "SELECT id FROM work_members WHERE work_id=? ORDER BY position LIMIT 1",
            (wid,),
        ).fetchone()
        if first:
            bindings.add(first[0])
    if len(bindings) > 1:
        c.execute("UPDATE works SET review=1 WHERE id=?", (wid,))
        return
    mid = next(iter(bindings), None)
    if not mid:
        mid = "m_" + uuid4().hex
        c.execute(
            """
            INSERT INTO work_members(id,work_id,position,state,created_at)
            VALUES(?,?,?,'active',?)
        """,
            (mid, wid, position, rows[0][0]["created_at"]),
        )
    elif not c.execute(
        "SELECT 1 FROM work_members WHERE id=? AND work_id=?", (mid, wid)
    ).fetchone():
        raise ValueError("Work source relationship changed")
    for entry, file in rows:
        role = entry["role"]
        if (
            entry["reason"] == "retire legacy comic archive layout"
            and entry["state"] != "active"
        ):
            role = "retired"
        elif file and file["companion"]:
            role = "companion"
        c.execute(
            """
            INSERT INTO member_entries VALUES(?,?,?)
            ON CONFLICT(member_id,entry_id) DO UPDATE SET role=excluded.role WHERE role!=excluded.role
        """,
            (mid, entry["eid"], role),
        )
        if file:
            c.execute(
                "INSERT OR IGNORE INTO member_files VALUES(?,?)", (mid, file["fid"])
            )


def _member_states(c, wid):
    # A legacy move changes physical availability. A detached member has an
    # independent removal decision even if another reference is still visible.
    for row in c.execute(
        """
        SELECT m.id, m.state, m.detached, m.removed_at,
               MAX(e.state='active') AS live, MAX(e.state='removed') AS restorable,
               MIN(e.removed_at) AS since
        FROM work_members m JOIN member_entries r ON r.member_id=m.id AND r.role!='retired'
        JOIN library_entries e ON e.id=r.entry_id WHERE m.work_id=? GROUP BY m.id
    """,
        (wid,),
    ):
        state = (
            "active" if row["live"] else "removed" if row["restorable"] else "purged"
        )
        if row["state"] == "purged" or (row["detached"] and state != "purged"):
            continue
        if row["state"] != state:
            c.execute(
                "UPDATE work_members SET state=?,removed_at=? WHERE id=?",
                (
                    state,
                    None if state == "active" else row["since"] or row["removed_at"],
                    row["id"],
                ),
            )


def _populate(
    c, asset, entries, sources, records, *, legacy, copy_tags, ambiguous=False
):
    aid = asset["id"]
    wids = {r["work_id"] for r in sources if r["work_id"]}
    wid = next(iter(wids), None)
    if not sources:
        mapped = c.execute(
            "SELECT work_id FROM work_assets WHERE asset_id=?", (aid,)
        ).fetchone()
        wid = mapped[0] if mapped else None
    if len(sources) > 1:
        # Once equivalent V1 sources may diverge on a later resync. Retain
        # their exact edges, but never treat the resulting union as one edit.
        source_entries = defaultdict(set)
        for record in records:
            source_entries[record["sid"]].add(record["eid"])
        # V1 gaps are unproven. A live provenance-only source (e.g. a
        # suppressed redownload) owns no slot and cannot conflict with one.
        for source in sources:
            sid = source["sid"]
            if sid not in source_entries and (
                not wid
                or c.execute(
                    """SELECT 1 FROM media_files f JOIN member_files r ON r.media_file_id=f.id
                       WHERE f.media_item_id=? LIMIT 1""",
                    (sid,),
                ).fetchone()
            ):
                ambiguous = True
        first = next(iter(source_entries.values()), set())
        ambiguous |= any(ids != first for ids in source_entries.values())
    comic = asset["media_type"] == "comic" or any(
        e["role"] in ("comic_archive", "source_page") for e in entries.values()
    )
    if (
        comic
        and len(
            {
                e["state"]
                for e in entries.values()
                if e["reason"] != "retire legacy comic archive layout"
            }
        )
        > 1
    ):
        ambiguous = True
    groups = defaultdict(list)
    prior_groups = {}
    principal = [r for r in records if not r["companion"]]
    for r in records:
        # A companion needs a known owner. Never guess between several files.
        if comic:
            key = "whole"
        elif r["companion"] and len(principal) == 1:
            key = (
                principal[0]["eid"]
                if legacy and len(sources) > 1
                else principal[0]["fid"]
            )
        else:
            ambiguous |= bool(r["companion"])
            key = r["eid"] if legacy and len(sources) > 1 else r["fid"]
        mid = r["member_id"]
        if mid and prior_groups.setdefault(mid, key) != key:
            ambiguous = True
        groups[key].append((entries[r["eid"]], r))
    if legacy or not records:
        bound = {r["eid"] for r in records}
        for eid, entry in entries.items():
            if eid not in bound:
                groups["whole" if comic else eid].append((entry, None))
    if not groups:
        return
    separate = not comic and (len(groups) > 1 or any(r["parts"] for r in sources))
    mode = "parts" if separate else "whole"
    existing = bool(wid)
    before = c.total_changes
    if not wid:
        wid = _new_work(
            c,
            asset,
            mode,
            ambiguous,
            min(e["created_at"] for e in entries.values()),
            copy_tags=copy_tags,
        )
    else:
        c.execute(
            """
            UPDATE works SET review=MAX(review,?),
                mode=CASE WHEN ? THEN 'parts' ELSE mode END WHERE id=?
            AND (review<? OR (mode='whole' AND ?))
        """,
            (int(ambiguous), separate, wid, int(ambiguous), separate),
        )
    _link(c, wid, (s["sid"] for s in sources), aid)
    position = c.execute(
        "SELECT COALESCE(MAX(position),-1)+1 FROM work_members WHERE work_id=?", (wid,)
    ).fetchone()[0]
    for i, group in enumerate(groups.values()):
        _bind(c, wid, position + i, group, force_single=comic)
    # File keys can be revised. Do not let former bytes remain a preview
    # candidate or a target of a future removal after their slot was updated.
    c.execute(
        """
        UPDATE member_entries AS r SET role='retired'
        WHERE r.role!='retired' AND r.member_id IN (SELECT id FROM work_members WHERE work_id=?)
        AND EXISTS (SELECT 1 FROM member_files f WHERE f.member_id=r.member_id)
        AND NOT EXISTS (SELECT 1 FROM member_files f JOIN media_files mf ON mf.id=f.media_file_id
                        WHERE f.member_id=r.member_id AND mf.library_entry_id=r.entry_id)
        AND EXISTS (SELECT 1 FROM member_files f JOIN media_files mf ON mf.id=f.media_file_id
                    WHERE f.member_id=r.member_id AND mf.library_entry_id IS NOT NULL)
    """,
        (wid,),
    )
    _member_states(c, wid)
    if copy_tags:
        tags = _tags(asset["metadata_json"])
        if json.loads(
            c.execute("SELECT tags_json FROM works WHERE id=?", (wid,)).fetchone()[0]
        ) != json.loads(tags):
            c.execute("UPDATE works SET tags_json=? WHERE id=?", (tags, wid))
    live = c.execute(
        "SELECT 1 FROM work_members WHERE work_id=? AND state='active' LIMIT 1", (wid,)
    ).fetchone()
    if not live and asset["removed_at"]:
        c.execute(
            "UPDATE works SET removed_at=? WHERE id=? AND removed_at IS NULL AND NOT EXISTS "
            "(SELECT 1 FROM work_members WHERE work_id=? AND detached=1)",
            (asset["removed_at"], wid, wid),
        )
    elif (
        live
        and not c.execute(
            "SELECT 1 FROM work_members WHERE work_id=? AND detached=1 LIMIT 1", (wid,)
        ).fetchone()
    ):
        c.execute(
            "UPDATE works SET removed_at=NULL WHERE id=? AND removed_at IS NOT NULL",
            (wid,),
        )
    if (
        comic
        and not ambiguous
        and len(sources) == 1
        and all(e["state"] == "active" for e in entries.values())
    ):
        c.execute("UPDATE works SET review=0 WHERE id=? AND review=1", (wid,))
    if existing:
        if c.total_changes != before:
            c.execute("UPDATE works SET revision=revision+1 WHERE id=?", (wid,))
        else:
            c.execute("INSERT OR IGNORE INTO work_dirty VALUES(?)", (wid,))


def _reconcile(c, aid, legacy):
    asset = c.execute("SELECT * FROM assets WHERE id=?", (aid,)).fetchone()
    if not asset:
        return
    if asset["state"] == "merged":
        c.execute(
            """
            INSERT OR IGNORE INTO work_assets SELECT work_id,? FROM work_assets WHERE asset_id=?
        """,
            (asset["merged_into_asset_id"], aid),
        )
        return
    entries = {r["eid"]: r for r in _entries(c, aid)}
    if not entries:
        return
    sources = c.execute(
        """
        SELECT s.media_item_id AS sid, ws.work_id,
               (m.media_type IN ('carousel','album','gallery','multi') OR
                 (SELECT COUNT(*) FROM media_files f WHERE f.media_item_id=m.id AND
                    COALESCE(f.mime_type,'') NOT IN ('text/vtt','application/x-subrip'))>1) AS parts
        FROM asset_sources s JOIN media_items m ON m.id=s.media_item_id
        LEFT JOIN work_sources ws ON ws.media_item_id=s.media_item_id
        WHERE s.asset_id=? ORDER BY s.media_item_id
    """,
        (aid,),
    ).fetchall()
    by_source = defaultdict(list)
    for r in c.execute(
        """
        SELECT f.media_item_id AS sid, f.id AS fid, f.library_entry_id AS eid, link.member_id,
               COALESCE(f.mime_type,'') IN ('text/vtt','application/x-subrip') AS companion
        FROM asset_sources s JOIN media_files f ON f.media_item_id=s.media_item_id
        LEFT JOIN member_files link ON link.media_file_id=f.id
        WHERE s.asset_id=? AND f.library_entry_id IS NOT NULL AND (f.status!='skipped' OR link.member_id IS NOT NULL)
        ORDER BY f.id
    """,
        (aid,),
    ):
        if r["eid"] in entries:
            by_source[r["sid"]].append(r)
    # Keep ambiguous V1 unions readable without inventing source x file edges.
    if (legacy and not any(s["work_id"] for s in sources)) or not sources:
        _populate(
            c,
            asset,
            entries,
            sources,
            [r for rows in by_source.values() for r in rows],
            legacy=True,
            copy_tags=True,
        )
        return
    groups = defaultdict(list)
    for source in sources:
        if source["work_id"] or source["sid"] in by_source:
            groups[source["work_id"] or source["sid"]].append(source)
    if not groups:
        _populate(
            c,
            asset,
            entries,
            sources,
            [],
            legacy=True,
            copy_tags=True,
            ambiguous=len(sources) > 1,
        )
        return
    for group in groups.values():
        rows = [r for s in group for r in by_source[s["sid"]]]
        bound = {r["eid"]: entries[r["eid"]] for r in rows}
        if len(groups) == 1:
            bound = entries
        if not bound:
            continue
        _populate(
            c,
            asset,
            bound,
            group,
            rows,
            legacy=len(group) > 1 or not rows,
            copy_tags=len(groups) == 1,
        )
    if len(groups) == 1:
        # Keep provenance even for alternate sources that have no downloaded files.
        row = c.execute(
            "SELECT work_id FROM work_assets WHERE asset_id=? LIMIT 1", (aid,)
        ).fetchone()
        if row:
            _link(
                c, row[0], (s["sid"] for s in sources if s["sid"] not in by_source), aid
            )


def _seed_singles(c: sqlite3.Connection, size: int) -> int:
    """Batch the unambiguous one-file case. Complex graphs use the same slow path as live edits."""
    # Shared random prefixes within a batch give the B-tree locality without
    # making a work ID disclose a path, source, database row or other Work IDs.
    c.execute("DELETE FROM temp.work_seed")
    c.execute(
        """
        INSERT INTO temp.work_seed
        WITH batch AS MATERIALIZED (SELECT * FROM work_pending ORDER BY rowid LIMIT ?)
        SELECT a.id, ? || lower(hex(randomblob(10))), ? || lower(hex(randomblob(10))),
               e.id, f.id, r.representation_role, e.created_at, legacy_tags(a.metadata_json)
        FROM batch b
        CROSS JOIN assets a ON a.id=b.asset_id
        CROSS JOIN asset_representations r ON r.asset_id=a.id
        CROSS JOIN library_entries e ON e.id=r.library_entry_id
        CROSS JOIN media_files f ON f.library_entry_id=e.id
        CROSS JOIN asset_sources s ON s.asset_id=a.id AND s.media_item_id=f.media_item_id
        WHERE a.state='active' AND e.state='active' AND r.active=1 AND f.status!='skipped'
          AND a.media_type IN ('photo','image','audio','video')
          AND r.representation_role IN ('original','primary')
          AND COALESCE(f.mime_type,'') NOT IN ('text/vtt','application/x-subrip')
          AND NOT EXISTS (SELECT 1 FROM work_assets WHERE asset_id=a.id)
          AND NOT EXISTS (SELECT 1 FROM asset_representations WHERE asset_id=a.id AND library_entry_id!=e.id)
          AND NOT EXISTS (SELECT 1 FROM media_files WHERE library_entry_id=e.id AND id!=f.id)
          AND NOT EXISTS (SELECT 1 FROM media_files WHERE media_item_id=f.media_item_id AND id!=f.id)
          AND NOT EXISTS (SELECT 1 FROM asset_sources s2 JOIN media_items i ON i.id=s2.media_item_id
                  LEFT JOIN work_sources w ON w.media_item_id=i.id WHERE s2.asset_id=a.id
                  AND (w.work_id IS NOT NULL OR i.media_type IN ('carousel','album','gallery','multi')
                       OR (b.legacy=1 AND i.id!=f.media_item_id)))
    """,
        (size, "w_" + uuid4().hex[:12], "m_" + uuid4().hex[:12]),
    )
    count = c.execute("SELECT COUNT(*) FROM temp.work_seed").fetchone()[0]
    if count:
        c.execute("""INSERT INTO works(id,mode,tags_json,created_at)
                     SELECT wid,'whole',tags,created FROM temp.work_seed""")
        c.execute("INSERT INTO work_assets SELECT wid,aid FROM temp.work_seed")
        c.execute("""INSERT INTO work_sources SELECT z.wid,s.media_item_id FROM temp.work_seed z
                     CROSS JOIN asset_sources s ON s.asset_id=z.aid""")
        c.execute("""INSERT INTO work_members(id,work_id,position,state,created_at)
                     SELECT mid,wid,0,'active',created FROM temp.work_seed""")
        c.execute("INSERT INTO member_entries SELECT mid,eid,role FROM temp.work_seed")
        c.execute("INSERT INTO member_files SELECT mid,fid FROM temp.work_seed")
        c.execute(
            "DELETE FROM work_pending WHERE asset_id IN (SELECT aid FROM temp.work_seed)"
        )
    return count


def drain(c: sqlite3.Connection, *, batch_size: int = 512) -> int:
    if batch_size < 1:
        raise ValueError("Invalid migration batch size")
    count = 0
    bulk = (
        batch_size >= 128
        and c.execute("SELECT 1 FROM work_pending LIMIT 1 OFFSET 127").fetchone()
    )
    if bulk:
        c.execute("PRAGMA cache_size=-16384")
        c.create_function("legacy_tags", 1, _tags)
        c.execute(
            "CREATE TEMP TABLE IF NOT EXISTS work_seed(aid,wid,mid,eid,fid,role,created,tags)"
        )
    while c.execute("SELECT 1 FROM work_pending LIMIT 1").fetchone():
        c.execute("BEGIN IMMEDIATE")
        try:
            seeded = _seed_singles(c, batch_size) if bulk else 0
            batch = c.execute(
                "SELECT asset_id,legacy FROM work_pending ORDER BY rowid LIMIT ?",
                (batch_size - seeded,),
            ).fetchall()
            for aid, legacy in batch:
                _reconcile(c, aid, legacy)
                c.execute("DELETE FROM work_pending WHERE asset_id=?", (aid,))
            c.commit()
            count += len(batch) + seeded
        except BaseException:
            c.rollback()
            raise
    return count


def sync_pending(db_path: Path) -> int:
    with db.connect(db_path) as c:
        return drain(c) if db._table_exists(c, "work_pending") else 0


def guard_legacy(
    c: sqlite3.Connection,
    *,
    entry_id: str | None = None,
    asset_id: str | None = None,
    restore: bool = False,
) -> None:
    """An old unscoped command may only affect one unambiguous management unit."""
    if not db._table_exists(c, "work_operations"):
        return
    if c.execute(
        "SELECT 1 FROM work_operations WHERE result_json IS NULL LIMIT 1"
    ).fetchone():
        raise ValueError("operation_pending")
    if entry_id:
        scopes = c.execute(
            """
            SELECT w.id, w.review, m.detached, r.role,
                   (SELECT COUNT(*) FROM member_entries me WHERE me.member_id=m.id AND me.role!='retired') AS files
            FROM member_entries r
            JOIN work_members m ON m.id=r.member_id JOIN works w ON w.id=m.work_id
            WHERE r.entry_id=?
        """,
            (entry_id,),
        ).fetchall()
        if len(scopes) > 1 or any(
            s["review"]
            or s["detached"]
            or s["files"] > 1
            or s["role"] in ("comic_archive", "source_page", "companion", "retired")
            for s in scopes
        ):
            raise ValueError("scope_conflict")
    elif asset_id:
        scopes = c.execute(
            """
            SELECT w.id,w.review FROM works w JOIN work_assets a ON a.work_id=w.id WHERE a.asset_id=?
        """,
            (asset_id,),
        ).fetchall()
        if c.execute(
            """
            SELECT 1 FROM work_assets a JOIN work_members m ON m.work_id=a.work_id
            JOIN member_entries r ON r.member_id=m.id
            WHERE a.asset_id=? AND (m.detached=1 OR r.role='retired') LIMIT 1
        """,
            (asset_id,),
        ).fetchone():
            raise ValueError("scope_conflict")
        if len(scopes) == 1 and scopes[0]["review"] and restore:
            wid = scopes[0]["id"]
            if (
                c.execute(
                    "SELECT COUNT(*) FROM work_sources WHERE work_id=?", (wid,)
                ).fetchone()[0]
                == 1
            ):
                return  # Explicit legacy restore can repair a single partially removed comic.
        if len(scopes) > 1 or any(s["review"] for s in scopes):
            raise ValueError("scope_conflict")


def guard_entry_action(path: Path, entry_id: str) -> None:
    sync_pending(path)
    with db.connect(path) as c:
        guard_legacy(c, entry_id=entry_id)


def suppressed(c: sqlite3.Connection, source: int, file_key: str) -> str | None:
    """Check the source slot before a resync can reattach shared or removed content."""
    if not db._table_exists(c, "works"):
        return None
    guard_legacy(c)
    row = c.execute(
        """
        SELECT w.removed_at,m.state,m.detached
        FROM work_sources s JOIN works w ON w.id=s.work_id
        LEFT JOIN media_files f ON f.media_item_id=s.media_item_id AND f.file_key=?
        LEFT JOIN member_files r ON r.media_file_id=f.id
        LEFT JOIN work_members m ON m.id=r.member_id
        WHERE s.media_item_id=?
    """,
        (file_key, source),
    ).fetchone()
    if row and row["detached"] and row["state"] != "active":
        return row["state"]
    if row and row["removed_at"]:
        return "removed"
    return None
