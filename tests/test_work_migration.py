"""Upgrade tests against the actual schema 19 ownership graph."""

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediagent.core import db, library_content, work_migration, works
from tests import test_asset_identity
from tests.benchmark_catalog import seed


def legacy(path: Path):
    """Leave only V1 tables and triggers, including any aliases and tombstones."""
    with db.connect(path) as c:
        for (name,) in c.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name GLOB '*work*'"
        ).fetchall():
            c.execute(f'DROP TRIGGER "{name}"')
        for name in (
            "member_files",
            "member_entries",
            "work_members",
            "work_sources",
            "work_assets",
            "work_operations",
            "work_pending",
            "work_dirty",
            "works",
        ):
            c.execute(f"DROP TABLE {name}")
        c.execute("UPDATE schema_meta SET value='19' WHERE key='schema_version'")


class WorkMigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "catalog.sqlite3"
        db.initialize_database(self.path)

    def add(self, source, key, content):
        path = self.root / f"{source}-{key}.jpg"
        path.write_bytes(content)
        return test_asset_identity.AssetIdentityTests()._adopt(
            self.path,
            path,
            platform="test",
            remote_id=source,
            file_key=key,
            relative_path=path.name,
        )

    def rows(self, sql):
        with db.connect(self.path) as c:
            return [tuple(r) for r in c.execute(sql)]

    def test_backup_and_retry_migration_do_not_move_media_or_change_ids(self):
        for i in range(3):
            self.add(f"s{i}", "photo", str(i).encode())
        legacy(self.path)
        before = self.rows("SELECT id,local_path,state FROM library_entries ORDER BY id")
        self.assertTrue(work_migration.inspect(self.path)["requires_upgrade"])
        self.assertEqual(db.get_schema_version(self.path), "19")
        with patch.object(work_migration, "verify", side_effect=ValueError("stop")):
            with self.assertRaisesRegex(ValueError, "stop"):
                db.initialize_database(self.path)
        self.assertEqual(db.get_schema_version(self.path), "19")
        saved = next(self.root.glob("*.before-v20-*.sqlite3"))
        self.assertEqual(db.get_schema_version(saved), "19")
        mapped = self.rows("SELECT id,work_id FROM work_members ORDER BY id")
        self.assertEqual(len(mapped), 3)
        self.assertTrue(db.initialize_database(self.path)["migrated"])
        self.assertFalse(db.initialize_database(self.path)["migrated"])
        self.assertEqual(works.sync_pending(self.path), 0)
        self.assertEqual(mapped, self.rows("SELECT id,work_id FROM work_members ORDER BY id"))
        self.assertEqual(before, self.rows("SELECT id,local_path,state FROM library_entries ORDER BY id"))
        self.assertTrue(all(Path(row[1]).is_file() for row in before))

    def test_ambiguous_union_is_preserved_with_exact_edges(self):
        self.add("A", "first", b"x")
        self.add("A", "second", b"y")
        self.add("B", "first", b"y")
        self.add("B", "second", b"z")
        legacy(self.path)
        db.initialize_database(self.path)
        self.assertEqual(self.rows("SELECT mode,review FROM works"), [("parts", 1)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM work_members"), [(3,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM work_sources"), [(2,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM member_files"), [(4,)])
        self.assertFalse(
            self.rows("""
            SELECT 1 FROM member_files r JOIN media_files f ON r.media_file_id=f.id
            JOIN member_entries e ON r.member_id=e.member_id WHERE f.library_entry_id!=e.entry_id
        """)
        )

    def test_removed_asset_keeps_history_and_no_new_files(self):
        original = self.add("A", "first", b"private")
        library_content.remove_entry(self.path, entry_id=original["entry_id"], library_root=self.root)
        legacy(self.path)
        history = self.rows("SELECT id,state FROM library_operations")
        db.initialize_database(self.path)
        self.assertEqual(self.rows("SELECT state FROM work_members"), [("removed",)])
        self.assertEqual(history, self.rows("SELECT id,state FROM library_operations"))
        self.assertFalse((self.root / "A-first.jpg").exists())

    def test_pending_legacy_operation_and_future_schema_are_refused_before_writing(self):
        self.add("A", "first", b"x")
        legacy(self.path)
        with db.connect(self.path) as c:
            c.execute("""INSERT INTO asset_operations(id,asset_id,operation_type,state,created_at)
                         SELECT 'unresolved',id,'remove','planned','now' FROM assets""")
        with self.assertRaisesRegex(ValueError, "unfinished"):
            db.initialize_database(self.path)
        self.assertEqual(db.get_schema_version(self.path), "19")
        with db.connect(self.path) as c:
            c.execute("UPDATE schema_meta SET value='21' WHERE key='schema_version'")
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            db.initialize_database(self.path)
        self.assertEqual(db.get_schema_version(self.path), "21")
        self.assertFalse(self.rows("SELECT 1 FROM sqlite_master WHERE name='works'"))

    def test_snapshot_never_overwrites_a_file(self):
        target = self.root / "protected.db"
        target.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            work_migration.snapshot(self.path, target)
        self.assertEqual(target.read_bytes(), b"existing")

    def test_batched_recovery_keeps_committed_ids(self):
        for i in range(3):
            self.add(f"s{i}", "first", str(i).encode())
        with db.connect(self.path) as c:
            original = works._reconcile
            count = 0

            def interrupt(*args):
                nonlocal count
                original(*args)
                count += 1
                if count == 2:
                    raise sqlite3.OperationalError("simulated interruption")

            with patch.object(works, "_reconcile", side_effect=interrupt):
                with self.assertRaises(sqlite3.OperationalError):
                    works.drain(c, batch_size=1)
        self.assertEqual(len(self.rows("SELECT id FROM works")), 1)
        self.assertEqual(works.sync_pending(self.path), 2)
        self.assertEqual(len(self.rows("SELECT id FROM works")), 3)

    def test_bulk_seed_preserves_origin_mapping_and_skips_unproven_groups(self):
        seed(self.path, 150)
        with db.connect(self.path) as c:
            c.execute("UPDATE media_items SET media_type='carousel' WHERE id=2")
        self.assertEqual(works.sync_pending(self.path), 150)
        self.assertEqual(
            self.rows("SELECT mode,COUNT(*) FROM works GROUP BY mode ORDER BY mode"),
            [("parts", 1), ("whole", 149)],
        )
        self.assertEqual(self.rows("SELECT COUNT(*) FROM member_files"), [(150,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM work_sources"), [(300,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM work_members"), [(150,)])
        self.assertEqual(works.sync_pending(self.path), 0)
