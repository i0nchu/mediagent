import gc
import sqlite3
import unittest
import warnings
from pathlib import Path
from tempfile import TemporaryDirectory

from mediagent.core import db


class DbConnectionClosingTests(unittest.TestCase):
    def test_connect_context_manager_commits_and_closes_without_resource_warning(self) -> None:
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "mediagent.sqlite3"
            db.initialize_database(db_path)

            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", ResourceWarning)
                with db.connect(db_path) as connection:
                    connection.execute(
                        "INSERT INTO schema_meta (key, value) VALUES ('test_key', 'ok')"
                    )
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")
                del connection
                gc.collect()

            self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])

            with db.connect(db_path) as verify_conn:
                row = verify_conn.execute(
                    "SELECT value FROM schema_meta WHERE key = 'test_key'"
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["value"], "ok")

    def test_connect_context_manager_rolls_back_and_closes_on_exception(self) -> None:
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "mediagent.sqlite3"
            db.initialize_database(db_path)

            leaked: sqlite3.Connection | None = None
            with self.assertRaises(RuntimeError):
                with db.connect(db_path) as connection:
                    leaked = connection
                    connection.execute(
                        "INSERT INTO schema_meta (key, value) VALUES ('rolled_back', 'no')"
                    )
                    raise RuntimeError("boom")

            self.assertIsNotNone(leaked)
            with self.assertRaises(sqlite3.ProgrammingError):
                leaked.execute("SELECT 1")

            with db.connect(db_path) as verify_conn:
                row = verify_conn.execute(
                    "SELECT value FROM schema_meta WHERE key = 'rolled_back'"
                ).fetchone()
                self.assertIsNone(row)


if __name__ == "__main__":
    unittest.main()
