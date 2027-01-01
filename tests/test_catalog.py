from __future__ import annotations

import gzip
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from mediagent.core import db
from mediagent.server import asset_media
from mediagent.server.catalog import AssetCatalog
from tests.benchmark_catalog import seed


class AssetCatalogTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "catalog #1.db"
        seed(self.path, 5)
        self.catalog = self.reader()

    def reader(self, **bounds):
        reader = AssetCatalog(self.path, **bounds)
        self.addCleanup(reader.close)
        return reader

    def test_cached_bytes_preserve_contract_and_are_not_mutable_by_dict_callers(self):
        expected = asset_media.query_assets(self.path, query="owner_2")
        page = self.catalog.page(query="owner_2")
        self.assertEqual(json.loads(page.body), expected)
        self.assertEqual(gzip.decompress(page.gzip_body), page.body)
        self.assertEqual(page.gzip_body[4:8], bytes(4))
        self.assertTrue(page.etag.startswith('"') and page.etag.endswith('"'))
        copy = self.catalog.query(query="owner_2")
        copy["assets"].clear()
        self.assertEqual(self.catalog.query(query="owner_2"), expected)
        self.assertNotIn("owner_2", self.catalog.revision())
        self.assertIs(page, self.catalog.page(query="owner_2"))

    def test_only_committed_external_changes_invalidate_all_cached_pages(self):
        first = self.catalog.page(limit=2)
        other = self.catalog.page(sort="name")
        before = self.catalog.revision()
        with db.connect(self.path) as con:
            con.execute("UPDATE assets SET state='purged'")
            self.assertIs(self.catalog.page(limit=2), first)
            con.rollback()
            self.assertEqual(self.catalog.revision(), before)
            self.assertIs(self.catalog.page(sort="name"), other)
            con.execute("UPDATE assets SET state='purged'")
        self.assertNotEqual(self.catalog.revision(), before)
        after = self.catalog.page(limit=2)
        self.assertNotEqual(first.etag, after.etag)
        self.assertEqual(json.loads(after.body)["total"], 0)
        self.assertEqual(self.catalog.query(sort="name")["assets"], [])
        self.assertEqual(self.catalog.query(state="all")["total"], 0)

    def test_snapshot_never_published_under_later_commit(self):
        direct = asset_media.query_assets

        def racing_query(path, **kwargs):
            original = direct(path, **kwargs)
            with db.connect(path) as con:
                con.execute("UPDATE library_entries SET state='removed'")
            return original

        with patch.object(asset_media, "query_assets", side_effect=racing_query):
            self.assertEqual(self.catalog.query()["total"], 5)
        self.assertEqual(self.catalog.query()["total"], 0)
        self.assertEqual(self.catalog.query(state="removed")["total"], 5)

    def test_targeted_pages_rank_comics_once_and_exclude_purged_files(self):
        comic = "asset_000001"
        with db.connect(self.path) as con:
            con.execute("UPDATE assets SET media_type='comic' WHERE id=?", (comic,))
            con.execute("UPDATE assets SET state='merged' WHERE id IN ('asset_000002', 'asset_000003')")
            con.execute("""
                UPDATE asset_representations SET asset_id=?, representation_role='comic_archive'
                WHERE library_entry_id IN ('entry_000002', 'entry_000003')
            """, (comic,))
            con.execute("UPDATE library_entries SET state='purged' WHERE id='entry_000002'")
        archive = self.catalog.query(asset_id=comic)
        self.assertEqual(archive["total"], 1)
        self.assertEqual(archive["assets"][0]["entry_id"], "entry_000003")
        self.assertEqual(archive["facets"]["media_types"], ["comic"])
        with db.connect(self.path) as con:
            con.execute("UPDATE library_entries SET state='removed' WHERE id='entry_000003'")
        self.assertEqual(self.catalog.query(asset_id=comic)["assets"][0]["entry_id"], "entry_000001")
        with db.connect(self.path) as con:
            con.execute("UPDATE library_entries SET state='purged'")
        self.assertEqual(self.catalog.query(state="all")["total"], 0)

    def test_cache_never_exposes_sensitive_or_private_source_urls(self):
        with db.connect(self.path) as con:
            con.execute("UPDATE media_items SET source_url='https://example.test/asset?token=secret'")
            con.execute("UPDATE media_items SET source_url=NULL, metadata_json=? WHERE platform='instagram'",
                        (json.dumps({"source_url": "http://127.0.0.1/internal"}),))
        for platform in ("instagram", "pixiv"):
            page = self.catalog.page(platform=platform)
            self.assertEqual(json.loads(page.body)["total"], 5)
            for item in json.loads(page.body)["assets"]:
                self.assertIsNone(item["source_url"])
            self.assertNotIn(b"secret", page.body)
            self.assertNotIn(b"127.0.0.1", gzip.decompress(page.gzip_body))

    def test_no_schema_or_data_writes_and_no_database_created_when_missing(self):
        with db.connect(self.path) as observer:
            version = observer.execute("PRAGMA data_version").fetchone()[0]
            self.catalog.page(query="pIxIv")
            self.catalog.page(sort="name", offset=200)
            self.assertEqual(observer.execute("PRAGMA data_version").fetchone()[0], version)
        missing = self.path.with_name("missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            asset_media.query_assets(missing)
        self.assertFalse(missing.exists())

    def test_concurrent_cold_requests_share_one_scan_and_retry_after_errors(self):
        barrier = Barrier(8)

        def read():
            barrier.wait(timeout=10)
            return self.catalog.page(limit=1)

        with patch.object(asset_media, "query_assets", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.catalog.page(limit=1)
        with patch.object(asset_media, "query_assets", wraps=asset_media.query_assets) as scan:
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: read(), range(8)))
        self.assertEqual(scan.call_count, 1)
        self.assertTrue(all(result is results[0] for result in results))

    def test_lru_page_bound_and_gzip_included_in_byte_budget(self):
        reader = self.reader(max_pages=2)
        first = reader.page(offset=0, limit=2)
        second = reader.page(offset=2, limit=2)
        self.assertIs(reader.page(limit=2, offset=0), first)
        reader.page(offset=4, limit=2)
        self.assertIs(reader.page(offset=0, limit=2), first)
        self.assertIsNot(reader.page(offset=2, limit=2), second)
        tiny = self.reader(max_bytes=len(first.body))
        self.assertIsNot(tiny.page(offset=0, limit=2), tiny.page(offset=0, limit=2))
        self.assertEqual(first.size, len(first.body) + len(first.gzip_body))

    def test_close_and_reopen_never_reuse_a_prior_revision(self):
        old = self.catalog.revision()
        self.catalog.close()
        self.catalog.close()
        self.assertNotEqual(self.catalog.revision(), old)
        self.assertEqual(self.catalog.query()["total"], 5)
