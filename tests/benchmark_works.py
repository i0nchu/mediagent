"""Offline metadata benchmark. Run python -m tests.benchmark_works in an isolated workspace.

Cold marks the first request after building projections. No operating-system
page cache eviction, external media, thumbnail generation or network are involved.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, process_time

from mediagent.core import db, works
from mediagent.server import work_catalog
from tests.benchmark_catalog import seed


def _size(con):
    return con.execute("PRAGMA page_size").fetchone()[0] * con.execute("PRAGMA page_count").fetchone()[0]


def _prepared_works(con, *, single: bool):
    """Model a completed migration in synthetic data, to isolate projection costs."""
    con.executescript("""
        BEGIN;
        CREATE TEMP TABLE ready AS
        SELECT a.id AS aid, a.primary_library_entry_id AS eid, f.id AS fid, f.media_item_id AS sid,
               'w_' || lower(hex(randomblob(16))) AS wid, 'm_' || lower(hex(randomblob(16))) AS mid,
               a.created_at AS t, json_extract(a.metadata_json,'$.tags') AS tags
        FROM assets a JOIN media_files f ON f.library_entry_id=a.primary_library_entry_id;
    """)
    if single:
        con.execute("UPDATE ready SET wid='w_large'")
        con.execute("INSERT INTO works(id,mode,created_at) SELECT 'w_large','parts',min(t) FROM ready")
    else:
        con.execute("INSERT INTO works(id,mode,created_at,tags_json) SELECT wid,'whole',t,tags FROM ready")
    con.executescript("""
        INSERT INTO work_members(id,work_id,position,state,created_at)
            SELECT mid,wid,fid,'active',t FROM ready;
        INSERT INTO work_sources SELECT wid,sid FROM ready;
        INSERT INTO work_assets SELECT wid,aid FROM ready;
        INSERT INTO member_entries SELECT mid,eid,'original' FROM ready;
        INSERT INTO member_files SELECT mid,fid FROM ready;
        DELETE FROM work_pending;
        DROP TABLE ready;
    """)


def run(path: Path, count: int, runs: int, *, prepared: bool, single: bool) -> None:
    seed(path, count)
    with db.connect(path) as con:
        start = perf_counter()
        if prepared or single:
            _prepared_works(con, single=single)
        else:
            works.sync_pending(path)
        indexed = perf_counter()
        base = _size(con)
        work_catalog.refresh(path)
        stage = "fixture" if prepared or single else "reconcile"
        print(f"{count} members, {stage} {indexed - start:.2f}s, build {perf_counter() - indexed:.2f}s, "
              f"projection growth {(_size(con) - base) / 1048576:.1f} MiB", flush=True)

        def measure(label, call, n=runs):
            times = []
            cpu = process_time()
            for _ in range(n):
                start = perf_counter()
                page = call()
                times.append((perf_counter() - start) * 1000)
            p95 = sorted(times)[math.ceil(.95*n) - 1]
            print(f"  {label:16s} median {median(times):8.2f} ms  p95 {p95:8.2f} ms  "
                  f"mean CPU {(process_time() - cpu)*1000/n:8.2f} ms  cards {page['count']}", flush=True)
            return page

        first = measure("first", lambda: work_catalog.query_works(path), 1)
        assert first["total"] == (1 if single else count) and first["count"] <= 48
        print(f"  first payload {len(json.dumps(first).encode())} bytes", flush=True)
        measure("repeat", lambda: work_catalog.query_works(path))
        if single:
            measure("large work", lambda: work_catalog.query_works(path, view="members", work_id="w_large"))
            return
        tail = measure("last (reverse)", lambda: work_catalog.query_works(path, sort="oldest", limit=1))
        last = tail["assets"][0]["work_id"]
        deep = work_catalog.query_works(path, anchor_id=last, anchor_offset=count - 1)
        if deep["prev_cursor"]:
            measure("deep page", lambda: work_catalog.query_works(path, cursor=deep["prev_cursor"]))
        measure("member page", lambda: work_catalog.query_works(path, view="members"))
        result = measure("search (sparse)", lambda: work_catalog.query_works(path, query="photo_000001.jpg"))
        assert result["count"] == 1

        def change():
            con.execute("UPDATE works SET revision=revision+1 WHERE id=?", (last,))
            con.commit()
            return work_catalog.query_works(path)

        measure("one work write", change)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000, 100000])
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--prepared", action="store_true", help="start with a synthetic, prepopulated membership graph")
    parser.add_argument("--single-work", action="store_true", help="put every synthetic item in one large work")
    args = parser.parse_args()
    if min(*args.sizes, args.runs) <= 0:
        parser.error("counts must be positive")
    for count in args.sizes:
        with TemporaryDirectory() as tmp:
            run(Path(tmp) / "works.db", count, args.runs, prepared=args.prepared, single=args.single_work)


if __name__ == "__main__":
    main()
