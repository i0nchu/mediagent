"""End-to-end checks for scoped Work mutations on managed files."""

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediagent.core import assets, db, library_content, lifecycle, work_actions, works


class WorkActionsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "db.sqlite3"
        db.initialize_database(self.db)

    def adopt(self, source, key, payload, *, comic=False):
        db.upsert_media_item(self.db, {
            "platform": "example", "remote_id": source,
            "media_type": "comic" if comic else "carousel", "status": "downloaded",
        })
        folder = "comic-pages" if comic else "pictures"
        path = self.root / folder / f"{source}-{key}.jpg"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(payload)
        checksum, size = library_content.sha256_checksum(path)
        record = db.upsert_media_file(
            self.db, platform="example", remote_id=source, file_key=key,
            remote_url=None, local_path=str(path), mime_type="image/jpeg", size_bytes=size,
            status="downloaded", checksum=checksum, library_relative_path=str(path.relative_to(self.root)),
        )
        result = library_content.adopt_media_file(self.db, file_id=record["id"])
        works.sync_pending(self.db)
        return result

    def rows(self, sql, *params):
        with db.connect(self.db) as conn:
            return conn.execute(sql, params).fetchall()

    def members(self, source):
        return self.rows(
            """SELECT m.*,w.revision,w.removed_at AS work_removed FROM work_members m
               JOIN works w ON m.work_id=w.id JOIN work_sources ws ON ws.work_id=w.id
               JOIN media_items mi ON mi.id=ws.media_item_id WHERE mi.remote_id=?
               ORDER BY m.position""", source,
        )

    def target(self, source, *indices):
        rows = self.members(source)
        return {
            "work_id": rows[0]["work_id"], "expected_revision": rows[0]["revision"],
            "scope": "members" if indices else "work",
            "member_ids": [rows[i]["id"] for i in indices],
        }

    def execute(self, op, action, *targets, **options):
        return work_actions.execute(
            self.db, library_root=self.root, operation_id=op, action=action,
            targets=list(targets), **options,
        )

    def overlap(self):
        self.adopt("a", "1", b"X")
        shared = self.adopt("a", "2", b"Y")
        self.adopt("b", "1", b"Y")
        self.adopt("b", "2", b"Z")
        self.assertEqual(len(self.members("a")), 2)
        self.assertEqual(len(self.members("b")), 2)
        self.assertNotEqual(self.target("a")["work_id"], self.target("b")["work_id"])
        return shared

    def test_shared_removal_whole_undo_and_explicit_restore(self):
        shared = self.overlap()
        member = self.target("a", 1)
        preview = self.execute("first", "remove", member, dry_run=True)
        self.assertEqual((preview["members_changed"], preview["shared_entries"], preview["paths_moved"]), (1, 1, 0))
        self.assertFalse(self.rows("SELECT * FROM work_operations"))
        self.assertEqual(self.members("a")[1]["state"], "active")
        first = self.execute("first", "remove", member)
        self.assertEqual(first, self.execute("first", "remove", member))
        with self.assertRaisesRegex(ValueError, "operation_conflict"):
            self.execute("first", "remove", self.target("b"))
        self.assertEqual(self.members("b")[0]["state"], "active")
        self.assertEqual(self.rows("SELECT state FROM library_entries WHERE id=?", shared["entry_id"])[0][0], "active")
        self.assertEqual(self.execute("second", "remove", self.target("a"))["paths_moved"], 1)
        self.assertTrue(self.members("a")[0]["work_removed"])
        with self.assertRaisesRegex(ValueError, "work_removed"):
            self.execute("forbidden", "restore", self.target("a", 1))
        self.assertTrue(self.execute("undo", "undo", undo_id="second")["ok"])
        self.assertEqual([m["state"] for m in self.members("a")], ["active", "removed"])
        self.assertEqual(self.execute("last", "restore", self.target("a", 1))["paths_moved"], 0)
        self.assertEqual(len(self.rows("SELECT * FROM library_entries WHERE state='active'")), 3)
        with self.assertRaisesRegex(ValueError, "revision_conflict"):
            self.execute("stale", "undo", undo_id="first")

    def test_validate_entire_batch_first_and_reject_stale_or_unrelated_members(self):
        self.overlap()
        bad = self.target("b", 0)
        bad["member_ids"] = self.target("a", 1)["member_ids"]
        with self.assertRaisesRegex(ValueError, "scope_conflict"):
            self.execute("foreign", "remove", self.target("a", 0), bad)
        stale = self.target("a")
        self.execute("tag", "tag", self.target("a", 0), add_tags=["local"])
        with self.assertRaisesRegex(ValueError, "revision_conflict"):
            self.execute("stale", "remove", stale)
        for bad in ({"scope": "members"}, {"member_ids": ["m_1"]}, {"expected_revision": True}):
            with self.assertRaisesRegex(ValueError, "invalid_target"):
                self.execute("invalid", "remove", {**self.target("a"), **bad})
        self.assertEqual(len(self.rows("SELECT * FROM library_entries WHERE state='active'")), 3)

    def test_tag_scope_favorites_and_legacy_projection(self):
        asset = self.adopt("a", "1", b"X")
        self.adopt("a", "2", b"Y")
        result = self.execute("album", "tag", self.target("a"), add_tags=["Travel"])
        self.assertIn("Travel", result["results"][0]["tags"])
        self.assertIn("Travel", assets.load_asset(self.db, asset["asset_id"])["metadata"]["tags"])
        result = self.execute("local", "tag", self.target("a", 1), add_tags=["收藏"], remove_tags=["Travel"])
        first, second = self.members("a")
        self.assertEqual(json.loads(first["tags_json"]), [])
        self.assertEqual(result["results"][0]["member_tags"][second["id"]], ["收藏"])
        self.assertIn("Travel", result["results"][0]["tags"])
        self.assertNotIn("收藏", result["results"][0]["tags"])
        with self.assertRaisesRegex(ValueError, "invalid_tags"):
            self.execute("bad", "tag", self.target("a"), add_tags=["SOURCE:unknown"])

    def test_comic_has_one_membership_and_only_allows_whole_commands(self):
        self.adopt("series", "1", b"page1", comic=True)
        self.adopt("series", "2", b"page2", comic=True)
        self.assertEqual(len(self.members("series")), 1)
        with self.assertRaisesRegex(ValueError, "scope_conflict"):
            self.execute("one", "remove", self.target("series", 0))
        self.assertEqual(self.execute("all", "remove", self.target("series"))["paths_moved"], 2)
        self.assertEqual(self.execute("back", "restore", self.target("series"))["paths_moved"], 2)

    def test_purge_shared_rights_and_keep_other_work(self):
        self.overlap()
        self.execute("a-y", "remove", self.target("a", 1))
        options = dict(library_root=self.root, retention_days=0, now=datetime.now(UTC) + timedelta(seconds=1))
        lifecycle.purge_trash(self.db, dry_run=True, **options)
        self.assertEqual(self.members("a")[1]["state"], "removed")
        result = lifecycle.purge_trash(self.db, dry_run=False, **options)
        self.assertEqual(result["paths_unlinked"], 0)
        self.assertEqual(result["members_expired"], 1)
        self.assertEqual(self.members("a")[1]["state"], "purged")
        self.assertEqual(self.members("b")[0]["state"], "active")
        self.execute("remove-rest", "remove", self.target("a"))
        self.execute("restore-rest", "restore", self.target("a"))
        self.assertEqual([m["state"] for m in self.members("a")], ["active", "purged"])

    def test_crash_after_rename_replays_only_once(self):
        self.adopt("a", "1", b"X")
        self.adopt("a", "2", b"Y")
        target = self.target("a")
        move = library_content._move_file

        def crash(source, destination):
            move(source, destination)
            raise KeyboardInterrupt

        with patch.object(library_content, "_move_file", crash), self.assertRaises(KeyboardInterrupt):
            self.execute("crash", "remove", target)
        self.assertEqual(len(self.rows("SELECT * FROM library_entries WHERE state='active'")), 2)
        with self.assertRaisesRegex(ValueError, "operation_pending"):
            self.execute("another", "remove", target)
        work_actions.recover(self.db, library_root=self.root)
        work_actions.recover(self.db, library_root=self.root)
        self.assertTrue(self.execute("crash", "remove", target)["ok"])
        removed = self.rows("SELECT * FROM library_entries WHERE state='removed'")
        self.assertEqual(len(removed), 2)
        self.assertTrue(all(Path(r["trash_path"]).is_file() for r in removed))
        self.assertTrue(self.execute("restore", "undo", undo_id="crash")["ok"])

    def test_metadata_refresh_between_intent_and_rename_is_reconciled_in_place(self):
        self.adopt("a", "1", b"X")
        other = self.adopt("b", "1", b"Y")
        target = self.target("a")
        resume = work_actions._resume

        def concurrent_refresh(*args):
            with db.connect(self.db) as connection:
                connection.execute("UPDATE media_items SET author_name='updated'")
            return resume(*args)

        with patch.object(work_actions, "_resume", concurrent_refresh):
            result = self.execute("refresh", "remove", target)
        self.assertTrue(result["ok"])
        self.assertEqual(result["results"][0]["revision"], target["expected_revision"] + 1)
        self.assertEqual([r[0] for r in self.rows("SELECT asset_id FROM work_pending")], [other["asset_id"]])
        self.assertTrue(self.execute("back", "undo", undo_id="refresh")["ok"])

    def test_new_revision_after_intent_finishes_failed_without_moving_files(self):
        self.adopt("a", "1", b"X")
        target = self.target("a")
        resume = work_actions._resume

        def concurrent_edit(*args):
            with db.connect(self.db) as connection:
                connection.execute("UPDATE assets SET metadata_json=json_set(metadata_json,'$.tags',json_array('new'))")
            return resume(*args)

        with patch.object(work_actions, "_resume", concurrent_edit), patch.object(
            library_content, "_move_file", side_effect=AssertionError("unexpected move")
        ):
            result = self.execute("conflicted", "remove", target)
        self.assertEqual(result["code"], "revision_conflict")
        self.assertEqual(result, self.execute("conflicted", "remove", target))
        self.assertFalse(self.rows("SELECT 1 FROM work_operations WHERE result_json IS NULL"))
        self.assertEqual(json.loads(self.rows("SELECT tags_json FROM works")[0][0]), ["new"])
        self.assertEqual(self.members("a")[0]["state"], "active")
        self.assertTrue(self.execute("retry", "remove", self.target("a"))["ok"])

    def interrupt_move(self, action, target):
        moved = []
        move = library_content._move_file

        def crash(source, destination):
            move(source, destination)
            moved.append((source, destination))
            raise KeyboardInterrupt

        with patch.object(library_content, "_move_file", crash), self.assertRaises(KeyboardInterrupt):
            self.execute("interrupted", action, target)
        return moved[0]

    def test_legacy_digest_journal_replays_after_crash_with_queued_metadata(self):
        self.adopt("a", "1", b"X")
        target = self.target("a")
        original, trash = self.interrupt_move("remove", target)
        with db.connect(self.db) as connection:
            connection.execute("UPDATE work_operations SET manifest=json_extract(manifest,'$.digest')")
            connection.execute("UPDATE media_items SET author_name='updated'")
        work_actions.recover(self.db, library_root=self.root)
        self.assertFalse(original.exists())
        self.assertEqual(trash.read_bytes(), b"X")
        self.assertTrue(self.execute("interrupted", "remove", target)["ok"])
        self.assertFalse(self.rows("SELECT 1 FROM work_pending"))

    def test_changed_membership_after_crash_reverts_only_original_moves(self):
        self.overlap()
        target = self.target("a")
        original, trash = self.interrupt_move("remove", target)
        shared = Path(self.rows("SELECT local_path FROM library_entries WHERE id IN ("
                                "SELECT entry_id FROM member_entries GROUP BY entry_id HAVING COUNT(*)=2)")[0][0])
        with db.connect(self.db) as connection:
            connection.execute("UPDATE member_entries SET role='retired' WHERE entry_id IN ("
                               "SELECT id FROM library_entries WHERE local_path=?)", (str(original),))
            connection.execute("UPDATE works SET revision=revision+1")
        original.write_bytes(b"occupied")
        with self.assertRaisesRegex(ValueError, "operation_pending"):
            work_actions.recover(self.db, library_root=self.root)
        self.assertEqual(original.read_bytes(), b"occupied")
        self.assertEqual(trash.read_bytes(), b"X")
        self.assertEqual(shared.read_bytes(), b"Y")
        self.assertTrue(self.rows("SELECT 1 FROM work_operations WHERE result_json IS NULL"))
        original.unlink()
        work_actions.recover(self.db, library_root=self.root)
        self.assertEqual(original.read_bytes(), b"X")
        self.assertFalse(trash.exists())
        self.assertEqual(shared.read_bytes(), b"Y")
        failed = self.execute("interrupted", "remove", target)
        self.assertEqual(failed["code"], "revision_conflict")
        self.assertFalse(failed["ok"])
        self.assertTrue(self.execute("new", "tag", self.target("b"), add_tags=["local"])["ok"])

    def test_stale_restore_never_moves_an_unverified_replacement(self):
        self.adopt("a", "1", b"X")
        self.execute("remove", "remove", self.target("a"))
        target = self.target("a")
        trash, restored = self.interrupt_move("restore", target)
        with db.connect(self.db) as connection:
            connection.execute("UPDATE works SET revision=revision+1")
        restored.write_bytes(b"replacement")
        with self.assertRaisesRegex(ValueError, "operation_pending"):
            work_actions.recover(self.db, library_root=self.root)
        self.assertFalse(trash.exists())
        self.assertEqual(restored.read_bytes(), b"replacement")
        restored.write_bytes(b"X")
        work_actions.recover(self.db, library_root=self.root)
        self.assertFalse(restored.exists())
        self.assertEqual(trash.read_bytes(), b"X")
        self.assertEqual(self.execute("interrupted", "restore", target)["code"], "revision_conflict")
        self.assertEqual(self.members("a")[0]["state"], "removed")

    def test_batch_moves_shared_bytes_once_and_restores_only_one_reference(self):
        shared = self.overlap()
        result = self.execute("both", "remove", self.target("a", 1), self.target("b", 0))
        self.assertEqual(result["paths_moved"], 1)
        self.assertEqual(result["members_changed"], 2)
        with self.assertRaisesRegex(ValueError, "scope_conflict"):
            lifecycle.restore_asset(self.db, asset_id=shared["asset_id"], library_root=self.root)
        self.assertEqual(self.execute("one", "restore", self.target("a", 1))["paths_moved"], 1)
        self.assertEqual(self.members("a")[1]["state"], "active")
        self.assertEqual(self.members("b")[0]["state"], "removed")
        self.assertEqual(self.execute("two", "restore", self.target("b", 0))["shared_entries"], 1)

    def test_older_detachment_expires_while_younger_trash_reference_is_recoverable(self):
        self.overlap()
        self.execute("first", "remove", self.target("a", 1))
        with db.connect(self.db) as connection:
            connection.execute(
                "UPDATE work_members SET removed_at=? WHERE state='removed'",
                ((datetime.now(UTC) - timedelta(days=7)).isoformat(),),
            )
        self.execute("second", "remove", self.target("b", 0))
        purged = lifecycle.purge_trash(self.db, library_root=self.root, retention_days=2, dry_run=False)
        self.assertEqual(purged["paths_unlinked"], 0)
        self.assertEqual(purged["members_expired"], 1)
        self.assertEqual(self.members("a")[1]["state"], "purged")
        self.assertEqual(self.members("b")[0]["state"], "removed")
        self.assertEqual(self.execute("undo", "undo", undo_id="second")["paths_moved"], 1)
        self.assertEqual(self.members("a")[1]["state"], "purged")

    def test_revalidate_scope_when_writer_advances_revision_during_checksum(self):
        self.adopt("a", "1", b"X")
        checksum = library_content.sha256_checksum

        def concurrent_change(path):
            with db.connect(self.db) as connection:
                connection.execute("PRAGMA busy_timeout=100")
                connection.execute("UPDATE works SET revision=revision+1")
            return checksum(path)

        with patch.object(library_content, "sha256_checksum", concurrent_change):
            with self.assertRaisesRegex(ValueError, "revision_conflict"):
                self.execute("changed", "remove", self.target("a"))
        self.assertEqual(self.members("a")[0]["state"], "active")
        self.assertFalse(self.rows("SELECT 1 FROM work_operations"))

    def test_database_failure_after_rename_restores_original(self):
        self.adopt("a", "1", b"X")
        path = Path(self.rows("SELECT local_path FROM library_entries")[0][0])
        with db.connect(self.db) as connection:
            connection.execute(
                """CREATE TRIGGER refuse_update BEFORE UPDATE OF state ON work_members
                   BEGIN SELECT RAISE(ABORT,'injected failure'); END"""
            )
        target = self.target("a")
        result = self.execute("fail", "remove", target)
        self.assertFalse(result["ok"])
        self.assertEqual(result, self.execute("fail", "remove", target))
        self.assertEqual(path.read_bytes(), b"X")
        self.assertEqual(self.members("a")[0]["state"], "active")

    def test_changed_file_causes_rollback_without_partial_comic(self):
        self.adopt("comic", "1", b"X", comic=True)
        self.adopt("comic", "2", b"Y", comic=True)
        paths = self.rows("SELECT local_path FROM library_entries ORDER BY id")
        Path(paths[1][0]).write_bytes(b"changed")
        result = self.execute("bad", "remove", self.target("comic"))
        self.assertFalse(result["ok"])
        self.assertEqual(self.members("comic")[0]["state"], "active")
        self.assertTrue(all(Path(r[0]).is_file() for r in paths))

    def test_removed_work_blocks_new_positions_without_blocking_shared_neighbor(self):
        self.overlap()
        self.execute("hide", "remove", self.target("a"))
        suppressed = self.adopt("a", "new", b"new attachment")
        self.assertTrue(suppressed["suppressed"])
        self.assertEqual(len(self.members("a")), 2)
        self.assertTrue(all(m["state"] == "removed" for m in self.members("a")))
        self.assertTrue(all(m["state"] == "active" for m in self.members("b")))
        self.assertFalse((self.root / "pictures" / "a-new.jpg").exists())

    def test_redownload_keeps_the_original_recoverable_entry_and_restore_path(self):
        entry = self.adopt("a", "1", b"original")
        self.execute("remove-first", "remove", self.target("a", 0))
        suppressed = self.adopt("a", "1", b"changed on upstream")
        self.assertTrue(suppressed["suppressed"])
        self.assertEqual(suppressed["entry_id"], entry["entry_id"])
        path = self.root / "pictures" / "a-1.jpg"
        self.assertFalse(path.exists())
        record = self.rows("SELECT f.local_path, f.checksum, b.checksum AS original FROM media_files f "
                           "JOIN library_entries e ON f.library_entry_id=e.id "
                           "JOIN content_blobs b ON b.id=e.content_blob_id")[0]
        self.assertEqual(Path(record["local_path"]).read_bytes(), b"original")
        self.assertEqual(record["checksum"], record["original"])
        self.assertTrue(self.execute("restore-first", "restore", self.target("a", 0))["ok"])
        self.assertEqual(path.read_bytes(), b"original")

    def test_removed_shared_slot_cannot_be_revived_by_a_resync(self):
        self.overlap()
        self.execute("remove-y", "remove", self.target("a", 1))
        suppressed = self.adopt("a", "2", b"Y")
        self.assertTrue(suppressed["suppressed"])
        self.assertEqual(self.members("a")[1]["state"], "removed")
        self.assertEqual(self.members("b")[0]["state"], "active")
