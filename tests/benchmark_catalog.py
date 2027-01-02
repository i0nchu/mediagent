"""Offline benchmark. Run with python -m tests.benchmark_catalog [--baseline PATH].

PATH can point to a trusted earlier asset_media.py from a local checkout.
Both implementations receive the same synthetic SQLite library and queries.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from contextlib import closing
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from mediagent.core import db
from mediagent.server import asset_media
from mediagent.server.catalog import AssetCatalog


def seed(path: Path, count: int) -> None:
    db.initialize_database(path)
    with db.connect(path) as con:
        con.executescript(f"""
            CREATE TEMP TABLE sample AS
            WITH RECURSIVE nums(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM nums WHERE i < {int(count)})
            SELECT i, printf('asset_%06d', i) AS a, printf('entry_%06d', i) AS e,
                   printf('blob_%06d', i) AS b, printf('photo_%06d.jpg', i) AS filename,
                   datetime('2025-01-01', '+' || i || ' seconds') AS t
            FROM nums;
            BEGIN;
            INSERT INTO content_blobs (id, checksum, size_bytes, mime_type, created_at, updated_at)
                SELECT b, 'hash_' || i, 4096 + i, 'image/jpeg', t, t FROM sample;
            INSERT INTO library_entries
                (id, content_blob_id, presentation_key, local_path, created_at, updated_at)
                SELECT e, b, a, 'library/' || filename, t, t FROM sample;
            INSERT INTO assets
                (id, media_type, metadata_json, primary_library_entry_id, created_at, updated_at)
                SELECT a, 'image', json_object('tags', json_array('group-' || (i % 10))), e, t, t FROM sample;
            INSERT INTO asset_representations
                (asset_id, library_entry_id, representation_role, first_seen_at, last_seen_at)
                SELECT a, e, 'primary', t, t FROM sample;
            INSERT INTO media_items
                (id, platform, remote_id, author_name, media_type, source_url, created_at, updated_at)
                SELECT i*2, 'pixiv', a, 'author_' || i, 'image', 'https://example.test/' || a, t, t FROM sample
                UNION ALL
                SELECT i*2+1, 'instagram', a, 'owner_' || i, 'image', 'https://example.test/' || a, t, t FROM sample;
            INSERT INTO media_files (media_item_id, file_key, library_entry_id, mime_type, size_bytes)
                SELECT i*2, a, e, 'image/jpeg', 4096 + i FROM sample;
            INSERT INTO asset_sources (asset_id, media_item_id, first_seen_at, last_seen_at)
                SELECT a, i*2, t, t FROM sample UNION ALL SELECT a, i*2+1, t, t FROM sample;
            COMMIT;
        """)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=int, default=5000)
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    if min(args.assets, args.runs) < 1:
        parser.error("provide positive asset and run counts")
    baseline = asset_media
    if args.baseline:
        spec = importlib.util.spec_from_file_location("previous_asset_media", args.baseline)
        if not spec or not spec.loader:
            parser.error("expected a Python file as the baseline")
        baseline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(baseline)

    def measure(call, runs):
        timings = []
        for _ in range(runs):
            start = perf_counter_ns()
            result = call()
            timings.append((perf_counter_ns() - start) / 1e6)
        return median(timings), json.loads(result)

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "catalog.sqlite3"
        seed(path, args.assets)
        with closing(AssetCatalog(path)) as catalog:
            print(f"{args.assets} assets, {2 * args.assets} sources, median ms, {args.runs} runs")
            for name, filters in (
                ("library", {}),
                ("platform", {"platform": "instagram", "sort": "name"}),
                ("search", {"query": "owner_17"}),
                ("page 2", {"offset": 48}),
                ("single asset", {"asset_id": f"asset_{args.assets:06d}"}),
            ):
                def previous():
                    page = baseline.query_assets(path, **filters)
                    return json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()

                def cold():
                    with closing(AssetCatalog(path)) as reader:
                        return reader.page(**filters).body

                old_ms, old = measure(previous, args.runs)
                cold_ms, new = measure(cold, args.runs)
                catalog.page(**filters)
                warm_ms, warm = measure(lambda: catalog.page(**filters).body, args.runs)
                if not old == new == warm:
                    raise AssertionError(f"response mismatch for {name}")
                print(f"{name}: baseline {old_ms:.3f}, cold {cold_ms:.3f}, repeat {warm_ms:.3f} ({old_ms/warm_ms:.1f}x)")


if __name__ == "__main__":
    main()
