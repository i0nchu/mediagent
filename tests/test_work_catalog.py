"""Work identity, scope, privacy and keyset pagination regression tests."""

from __future__ import annotations

import base64
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediagent.core import db
from mediagent.server import work_catalog
from tests.benchmark_catalog import seed


class WorkCatalogTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "catalog #2.sqlite3"
        seed(self.path, 8)

    def page(self, **params):
        return work_catalog.query_works(self.path, **params)

    def group(self, *, comic=False):
        with db.connect(self.path) as con:
            con.execute("UPDATE assets SET state='merged',merged_into_asset_id='asset_000001' "
                        "WHERE id IN ('asset_000002','asset_000003')")
            con.execute("UPDATE asset_representations SET asset_id='asset_000001' "
                        "WHERE asset_id IN ('asset_000002','asset_000003')")
            con.execute("UPDATE media_files SET media_item_id=2 WHERE media_item_id IN (4,6)")
            if comic:
                con.execute("UPDATE assets SET media_type='comic' WHERE id='asset_000001'")
                con.execute("UPDATE asset_representations SET representation_role="
                            "CASE WHEN library_entry_id='entry_000003' THEN 'comic_archive' ELSE 'source_page' END "
                            "WHERE asset_id='asset_000001'")
            else:
                con.execute("UPDATE content_blobs SET mime_type='video/mp4' WHERE id='blob_000002'")
        return self.page(asset_id="asset_000003")["assets"][0]

    def test_forward_reverse_scoped_offsets_stable_under_ties(self):
        with db.connect(self.path) as con:
            con.execute("UPDATE library_entries SET created_at='2026-01-01',display_name_override='same.jpg'")
            con.execute("UPDATE content_blobs SET size_bytes=100")
        for view in ("works", "members"):
            for sort in ("newest", "oldest", "name", "largest"):
                with self.subTest(view=view, sort=sort):
                    pages, keys, cursor = [], [], None
                    while True:
                        page = self.page(view=view, sort=sort, limit=3, cursor=cursor)
                        self.assertEqual(page["offset"], len(keys))
                        keys.extend(row["item_key"] for row in page["assets"])
                        self.assertEqual(len(keys), len(set(keys)))
                        pages.append(page)
                        cursor = page["next_cursor"]
                        if not cursor:
                            break
                    self.assertEqual(len(keys), 8)
                    for expected in pages[-2::-1]:
                        page = self.page(view=view, sort=sort, cursor=page["prev_cursor"], limit=3)
                        self.assertEqual(page, expected)

    def test_private_cursor_rejects_other_scopes_and_stale_pages(self):
        first = self.page(query="photo_", limit=2)
        self.assertIsNone(first["total"])
        cursor = first["next_cursor"]
        decoded = base64.urlsafe_b64decode(cursor)
        self.assertNotIn(b"photo_", decoded)
        for filters in ({"query": "other"}, {"view": "members"}, {"sort": "name"}, {"state": "removed"}):
            with self.assertRaisesRegex(ValueError, "stale_cursor"):
                self.page(cursor=cursor, **filters)
        with self.assertRaisesRegex(ValueError, "invalid_cursor"):
            self.page(cursor="not a cursor")
        last = first["assets"][-1]["item_key"]
        with db.connect(self.path) as con:
            con.execute("UPDATE works SET revision=revision+1 WHERE id=?", (last,))
        with self.assertRaisesRegex(ValueError, "stale_cursor"):
            self.page(query="photo_", cursor=cursor)
        anchor = self.page(query="photo_", anchor_id=last, anchor_offset=1, limit=1)
        self.assertEqual(anchor["assets"][0]["item_key"], last)
        after = self.page(query="photo_", cursor=anchor["next_cursor"], limit=3)
        self.assertEqual(after["offset"], 2)

    def test_multifile_and_member_scope_filters_and_tags(self):
        work = self.group()
        self.assertEqual(work["mode"], "parts")
        self.assertEqual(work["member_count"], 3)
        self.assertEqual(self.page()["total"], 6)
        self.assertEqual(self.page(view="members")["total"], 8)
        work_id = work["work_id"]
        rows = self.page(view="members", work_id=work_id)["assets"]
        self.assertEqual([r["media_type"] for r in rows], ["image", "video", "image"])
        self.assertEqual(rows[0]["inherited_tags"], ["group-1"])
        self.assertEqual(rows[0]["tags"], [])
        with db.connect(self.path) as con:
            con.execute("UPDATE work_members SET tags_json=? WHERE id=?",
                        (json.dumps(["收藏", "still"]), rows[0]["member_id"]))
        self.assertEqual(self.page(tag="still", media_type="video")["count"], 0)
        match = self.page(tag="STILL", media_type="image")["assets"][0]
        self.assertTrue(match["has_favorites"])
        self.assertNotIn("收藏", match["tags"])
        self.assertEqual(match["matched_count"], 1)
        self.assertEqual(self.page(query="photo_000002", media_type="image")["count"], 0)
        self.assertEqual(self.page(query="PHOTO_000002", media_type="video")["count"], 1)
        with db.connect(self.path) as con:
            con.execute("UPDATE works SET tags_json=? WHERE id=?", (json.dumps(["收藏"]), work_id))
        favorites = self.page(view="members", tag="收藏")["assets"]
        self.assertEqual([r["member_id"] for r in favorites], [rows[0]["member_id"]])
        self.assertEqual(favorites[0]["inherited_tags"], [])
        self.assertEqual(self.page(tag="收藏")["count"], 1)

    def test_position_seek_uses_visible_rank_and_pages_in_original_order(self):
        work = self.group()
        query = dict(view="members", work_id=work["work_id"], sort="position", limit=1)
        original = self.page(view="members", work_id=work["work_id"])["assets"]
        ids = [item["member_id"] for item in original]
        self.assertEqual(work["cover_member_id"], ids[0])
        with db.connect(self.path) as con:
            con.executemany("UPDATE work_members SET position=?,created_at=? WHERE id=?",
                            [(10, "2026-03", ids[0]), (25, "2026-02", ids[1]), (70, "2026-01", ids[2])])
            # Availability changes the representative, not the sequence.
            con.execute("UPDATE media_files SET file_health='missing' WHERE library_entry_id='entry_000001'")
        cover = self.page(asset_id="asset_000001")["assets"][0]
        self.assertEqual(cover["cover_member_id"], ids[1])
        self.assertIsNone(cover["member_id"])
        middle = self.page(**query, anchor_id=cover["cover_member_id"])
        self.assertEqual((middle["offset"], middle["total"]), (1, 3))
        self.assertEqual(middle["assets"][0]["member_id"], ids[1])
        before = self.page(**query, cursor=middle["prev_cursor"])
        after = self.page(**query, cursor=middle["next_cursor"])
        self.assertEqual((before["offset"], before["assets"][0]["member_id"]), (0, ids[0]))
        self.assertEqual((after["offset"], after["assets"][0]["member_id"]), (2, ids[2]))
        self.assertIsNone(before["prev_cursor"])
        self.assertIsNone(after["next_cursor"])
        self.assertEqual(self.page(**query, cursor=after["prev_cursor"]), middle)
        filtered = self.page(**query, media_type="image", anchor_id=ids[2])
        self.assertEqual(filtered["offset"], 1)
        with self.assertRaisesRegex(ValueError, "stale_cursor"):
            self.page(**query, media_type="image", anchor_id=ids[1])
        with db.connect(self.path) as con:
            con.execute("UPDATE work_members SET state='removed', detached=1 WHERE id=?", (ids[0],))
        resumed = self.page(**query, anchor_id=ids[1], anchor_offset=1)
        self.assertEqual((resumed["offset"], resumed["total"]), (0, 2))
        self.assertIsNone(resumed["prev_cursor"])
        with self.assertRaisesRegex(ValueError, "stale_cursor"):
            self.page(**query, anchor_id=ids[0])
        with self.assertRaisesRegex(ValueError, "stale_cursor"):
            self.page(**query, cursor=middle["next_cursor"])

    def test_position_sort_requires_a_single_work_and_rejects_foreign_anchors(self):
        first, second = self.page(limit=2)["assets"]
        for scope in ({}, {"view": "members"}, {"work_id": first["work_id"]}):
            with self.subTest(scope=scope), self.assertRaisesRegex(ValueError, "invalid_query"):
                self.page(sort="position", **scope)
        with self.assertRaisesRegex(ValueError, "stale_cursor"):
            self.page(view="members", work_id=first["work_id"], sort="position", anchor_id=second["cover_member_id"])

    def test_comic_always_one_item_and_only_the_archive_is_exposed(self):
        work = self.group(comic=True)
        rows = self.page(view="members", work_id=work["work_id"])
        self.assertEqual(rows["total"], 1)
        self.assertEqual(rows, self.page(view="members", work_id=work["work_id"],
                                         sort="position", anchor_id=work["cover_member_id"]))
        self.assertIsNone(rows["prev_cursor"])
        self.assertIsNone(rows["next_cursor"])
        item = rows["assets"][0]
        self.assertEqual(item["mode"], "whole")
        self.assertEqual(item["entry_id"], "entry_000003")
        self.assertEqual(item["tags"], ["group-1"])
        self.assertEqual(item["inherited_tags"], [])
        resolve = work_catalog.resolve_entry
        self.assertEqual(resolve(self.path, work["work_id"], item["member_id"]),
                         ("asset_000001", "entry_000003"))
        with db.connect(self.path) as con:
            con.execute("UPDATE library_entries SET state='removed' WHERE id='entry_000003'")
        self.assertIsNone(resolve(self.path, work["work_id"], item["member_id"]))
        self.assertIsNone(self.page(view="members", work_id=work["work_id"])["assets"][0]["media_url"])

    def test_removed_member_with_live_entry_not_accessible_even_with_stale_card(self):
        work = self.group()
        work_id = work["work_id"]
        item = self.page(view="members", work_id=work_id)["assets"][0]
        member = item["member_id"]
        resolve = work_catalog.resolve_entry
        self.assertIsNone(resolve(self.path, "unrelated", member))
        self.assertEqual(resolve(self.path, work_id, member), ("asset_000001", item["entry_id"]))
        with db.connect(self.path) as con:
            con.execute("UPDATE work_members SET state='removed',detached=1 WHERE id=?", (member,))
        self.assertIsNone(resolve(self.path, work_id, member))
        self.assertEqual(self.page(view="members", work_id=work_id)["total"], 2)
        trash = self.page(state="removed")
        self.assertEqual(trash["total"], 1)
        self.assertIsNone(trash["assets"][0]["media_url"])
        self.assertIsNone(trash["assets"][0]["thumbnail_url"])
        self.assertNotEqual(self.page(asset_id="asset_000001")["assets"][0]["entry_id"], item["entry_id"])
        with db.connect(self.path) as con:
            con.execute("UPDATE work_members SET state='purged' WHERE id=?", (member,))
        self.assertEqual(self.page(state="removed")["total"], 0)

    def test_source_privacy_and_concurrent_build(self):
        with db.connect(self.path) as con:
            con.execute("UPDATE media_items SET source_url='https://example.test/a?token=private_key'")
            con.execute("UPDATE media_files SET file_key='remote:https://example.test/?token=file_key_secret'")
            con.execute("UPDATE library_entries SET local_path='private_dir/' || id || '.jpg'")
        with ThreadPoolExecutor(max_workers=3) as pool:
            pages = list(pool.map(lambda _: self.page(), range(3)))
        for page in pages:
            self.assertEqual(page, pages[0])
            self.assertEqual(page["total"], 8)
            for secret in ("private_key", "file_key_secret", "private_dir"):
                self.assertNotIn(secret, json.dumps(page))
        with db.connect(self.path) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM work_dirty").fetchone()[0], 0)
            before = con.execute("PRAGMA data_version").fetchone()[0]
            self.page()
            self.assertEqual(con.execute("PRAGMA data_version").fetchone()[0], before)
        missing = self.path.with_name("missing.sqlite3")
        with self.assertRaises(sqlite3.OperationalError):
            work_catalog.query_works(missing)
        self.assertFalse(missing.exists())

    def test_interrupted_backfill_resumes_without_double_counting(self):
        project = work_catalog._project
        calls = 0

        def fail_after_commit(con, batch_size):
            nonlocal calls
            project(con, batch_size)
            calls += 1
            if calls == 2:
                raise sqlite3.OperationalError("synthetic disk failure")

        with patch.object(work_catalog, "_project", fail_after_commit):
            with self.assertRaisesRegex(sqlite3.OperationalError, "synthetic"):
                work_catalog.refresh(self.path, batch_size=2)
        with db.connect(self.path) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM work_dirty").fetchone()[0], 6)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM work_cards").fetchone()[0], 2)
        self.assertEqual(self.page()["total"], 8)
        with db.connect(self.path) as con:
            plan = con.execute("""
                EXPLAIN QUERY PLAN SELECT * FROM work_cards
                WHERE state='active' AND member_count>0 AND (work_date,work_id)<(?,?)
                ORDER BY work_date DESC,work_id DESC LIMIT 49
            """, ("2026", "w_test")).fetchall()
            self.assertTrue(any("SEARCH" in row[3] and "card_work_date" in row[3] for row in plan), plan)
            self.assertFalse(any("TEMP B-TREE" in row[3] for row in plan))

    def test_no_cross_source_matches_and_removed_intent(self):
        with db.connect(self.path) as con:
            con.execute("UPDATE assets SET state='merged',merged_into_asset_id='asset_000001' "
                        "WHERE id='asset_000002'")
            con.execute("UPDATE asset_representations SET asset_id='asset_000001' WHERE asset_id='asset_000002'")
            con.execute("UPDATE asset_sources SET asset_id='asset_000001' WHERE asset_id='asset_000002'")
            con.execute("UPDATE media_items SET platform='telegram' WHERE id=4")
            con.execute("UPDATE content_blobs SET mime_type='video/mp4' WHERE id='blob_000002'")
            con.execute("UPDATE work_pending SET legacy=1")
        self.assertEqual(self.page(platform="telegram", media_type="image")["count"], 0)
        match = self.page(platform="telegram", media_type="video")["assets"][0]
        self.assertTrue(match["review"])
        self.assertEqual(match["matched_count"], 1)
        self.assertEqual(match["author_name"], "author_2")
        wid = match["work_id"]
        with db.connect(self.path) as con:
            con.execute("UPDATE works SET removed_at='2026' WHERE id=?", (wid,))
            con.execute("UPDATE work_members SET state='removed',detached=1 WHERE work_id=?", (wid,))
        rows = self.page(view="members", work_id=wid, state="removed")["assets"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["work_removed"] and not r["media_url"] for r in rows))
