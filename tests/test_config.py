from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from mediagent.core.config import load_env_file


class EnvFileTests(unittest.TestCase):
    def test_windows_paths_preserve_unquoted_separators_and_placeholders(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(
                "DATA=C:\\Users\\Test Name\\data # comment\n"
                "LIB=${DATA}\\library\n"
                "SHARE=\\\\server\\media#1\\images\n"
                "REL=.\\credentials\\test.json\n"
                "ESCAPED=one\\ two\n",
                encoding="utf-8",
            )
            values = load_env_file(path, env={})
        self.assertEqual(values["DATA"], r"C:\Users\Test Name\data")
        self.assertEqual(values["LIB"], r"C:\Users\Test Name\data\library")
        self.assertEqual(values["SHARE"], r"\\server\media#1\images")
        self.assertEqual(values["REL"], r".\credentials\test.json")
        self.assertEqual(values["ESCAPED"], "one two")

    def test_loads_quotes_comments_and_sequential_placeholders(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(
                "DATA=/tmp/from-file\n"
                "LIB=${DATA}/library\n"
                "SCOPES=\"one two\" # comment\n",
                encoding="utf-8",
            )
            env = {"DATA": "/tmp/from-environment"}

            loaded = load_env_file(path, env=env)

        self.assertEqual(env["DATA"], "/tmp/from-environment")
        self.assertEqual(env["LIB"], "/tmp/from-environment/library")
        self.assertEqual(env["SCOPES"], "one two")
        self.assertEqual(loaded["DATA"], "/tmp/from-environment")

    def test_shell_syntax_is_never_executed(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            marker = Path(directory) / "not-executed"
            path.write_text(f"BAD=$(touch {marker})\n", encoding="utf-8")

            env: dict[str, str] = {}
            load_env_file(path, env=env)

        self.assertIn("$(touch", env["BAD"])
        self.assertFalse(marker.exists())

    def test_missing_file_is_a_noop(self) -> None:
        self.assertEqual(load_env_file(Path("/missing/mediagent/.env"), env={}), {})


if __name__ == "__main__":
    unittest.main()
