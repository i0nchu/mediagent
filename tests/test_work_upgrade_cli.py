"""Exercise V1 cutover through the actual CLI and a disposable library."""
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediagent import cli
from mediagent.core import db
from tests.benchmark_catalog import seed
from tests.test_work_migration import legacy


class UpgradeCommandTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "legacy.db"
        self.copy = self.root / "new.db"
        seed(self.path, 3)
        legacy(self.path)
        self.enterContext(patch.dict(os.environ, {"MEDIAGENT_DB_PATH": str(self.path)}))

    def command(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            result = cli.run(["migrate", "--json", *args])
        return result, json.loads(output.getvalue())

    def test_read_only_preflight_then_copy_and_cutover(self):
        code, info = self.command("--dry-run")
        self.assertEqual(code, 0, info)
        self.assertTrue(info["requires_upgrade"])
        self.assertEqual((info["assets"], info["asset_sources"], info["library_entries"]), (3, 6, 3))
        self.assertEqual(db.get_schema_version(self.path), "19")
        self.assertFalse(self.copy.exists())
        code, info = self.command("--output", str(self.copy))
        self.assertEqual(code, 0, info)
        self.assertEqual(info["works"], 3)
        self.assertEqual(info["work_members"], 3)
        # Each fixture has two historical sources but only one has a known file.
        self.assertEqual(info["needs_review"], 3)
        self.assertEqual(db.get_schema_version(self.path), "19")
        self.assertEqual(db.get_schema_version(self.copy), "20")
        self.assertFalse(list(self.root.glob("*.before-v20-*")))

    def test_unrelated_database_and_incomplete_purge_are_rejected_before_copy(self):
        with db.connect(self.path) as c:
            c.execute("""INSERT INTO asset_operations(id,asset_id,operation_type,state,created_at)
                         SELECT 'unfinished',id,'purge','partial','now' FROM assets LIMIT 1""")
        code, _ = self.command("--output", str(self.copy))
        self.assertNotEqual(code, 0)
        self.assertFalse(self.copy.exists())
        self.assertEqual(db.get_schema_version(self.path), "19")
        other = self.root / "other.db"
        with db.connect(other) as c:
            c.execute("CREATE TABLE unrelated(name TEXT)")
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            db.initialize_database(other)
        self.assertFalse(list(self.root.glob("*.before-v20-*")))

    def test_subscription_first_library_can_initialize_without_losing_targets(self):
        from mediagent.core.subscriptions import create_subscription, get_subscription

        path = self.root / "subscriptions.db"
        sub = create_subscription(path, provider="instagram", target_kind="favorites", target="")
        db.initialize_database(path)
        self.assertEqual(db.get_schema_version(path), "20")
        self.assertEqual(get_subscription(path, sub["id"])["target_kind"], "favorites")

    def test_existing_destination_or_journal_is_never_reused(self):
        for suffix in ("-wal", "-journal", "-shm", ""):
            with self.subTest(suffix=suffix):
                existing = self.root / ("new.db" + suffix)
                existing.write_bytes(b"existing data")
                code, info = self.command("--output", str(self.copy))
                self.assertNotEqual(code, 0, info)
                self.assertEqual(existing.read_bytes(), b"existing data")
                self.assertEqual(db.get_schema_version(self.path), "19")
                existing.unlink()
