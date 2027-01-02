"""Downloads from an already open work must follow committed filename changes."""

import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from mediagent.core import auto_naming, db, local_import, works
from mediagent.server import work_catalog
from tests import test_asset_identity

SERVER = importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx")


class MemberDownloadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "catalog.db"
        self.library = self.root / "library"
        self.data = self.root / "data"
        db.initialize_database(self.db)

    def open_shared(self):
        source = self.root / "Original.JPEG"
        Image.new("RGB", (8, 8), "green").save(source)
        local_import.import_input(
            db_path=self.db, library_root=self.library, input_path=source,
            configured_library_roots=[], data_dir=self.data, dry_run=False,
        )
        remote = self.library / "second.jpg"
        remote.write_bytes(source.read_bytes())
        test_asset_identity.AssetIdentityTests()._adopt(
            self.db, remote, platform="example", remote_id="second", relative_path=remote.name,
        )
        cards = work_catalog.query_works(self.db, view="members")["assets"]
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["entry_id"], cards[1]["entry_id"])
        self.assertCountEqual([Path(c["filename"]).suffix for c in cards], [".JPEG", ".jpg"])
        return cards

    def test_read_current_local_metadata_without_rebuilding_cards_or_leaking_sibling_names(self):
        # Existing files from before the short-name policy still use local metadata.
        with patch.object(auto_naming, "name_new_entry"):
            cards = self.open_shared()
        self.assertIn("Original.JPEG", [card["filename"] for card in cards])
        with db.connect(self.db) as con:
            con.execute("""UPDATE media_items SET metadata_json='{"local":{"original_name":"Updated.JPEG"}}'
                           WHERE platform='local'""")
        works.sync_pending(self.db)
        with patch.object(work_catalog, "refresh", side_effect=AssertionError("unexpected refresh")):
            for card in cards:
                name = work_catalog.member_filename(self.db, card["member_id"], card["entry_id"], "fallback")
                self.assertEqual(name, "Updated.JPEG" if card["filename"] == "Original.JPEG" else card["filename"])

    @unittest.skipUnless(SERVER, "Requires server extra")
    def test_no_model_short_name_on_shared_downloads_and_local_search(self):
        from fastapi.testclient import TestClient

        from mediagent.server.app import create_app

        app = create_app(db_path=self.db, data_dir=self.data, library_dir=self.library,
                         cwd=self.root, env={}, enable_worker=False)
        with TestClient(app) as client:
            cards = self.open_shared()
            self.assertEqual(len({Path(card["filename"]).stem for card in cards}), 1)
            for card in cards:
                name = card["filename"]
                self.assertRegex(name, r"^photo-[0-9a-f]{6}\.(?:jpg|JPEG)$")
                reply = client.get(card["media_url"] + "?download=1")
                self.assertEqual(reply.headers["Content-Disposition"], f"attachment; filename*=UTF-8''{name}")
                self.assertEqual(reply.content, (self.root / "Original.JPEG").read_bytes())
            local, = work_catalog.query_works(self.db, view="members", query="Original.JPEG")["assets"]
            self.assertTrue(local["filename"].endswith(".JPEG"))
            self.assertFalse(client.get("/api/naming").json()["enabled"])

    @unittest.skipUnless(SERVER, "Requires server extra")
    def test_auto_label_applies_to_open_download_links_without_a_second_gallery_query(self):
        from fastapi.testclient import TestClient

        from mediagent.server.app import create_app

        app = create_app(db_path=self.db, data_dir=self.data, library_dir=self.library,
                         cwd=self.root, env={}, enable_worker=False)
        with TestClient(app) as client:
            auto_naming.configure(self.db, True)
            cards = self.open_shared()
            with patch("mediagent.core.naming_inference.suggest", return_value="forest-trail"):
                self.assertTrue(auto_naming.process_one(self.db, self.data, self.library))
            self.assertEqual(auto_naming.status(self.db)["named"], 1)
            with patch.object(work_catalog, "refresh", side_effect=AssertionError("unexpected refresh")):
                for card in cards:
                    reply = client.get(card["media_url"] + "?download=1")
                    self.assertEqual(reply.status_code, 200)
                    suffix = Path(card["filename"]).suffix
                    self.assertEqual(reply.headers["Content-Disposition"],
                                     f"attachment; filename*=UTF-8''forest-trail{suffix}")
                    self.assertEqual(reply.content, (self.root / "Original.JPEG").read_bytes())
