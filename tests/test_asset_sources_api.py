import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from mediagent.core import assets, db, library_content, local_import
from tests.test_asset_media_api import HAS_SERVER_TEST_DEPS, PNG_1X1, _seed_custom_asset

if HAS_SERVER_TEST_DEPS:
    from fastapi.testclient import TestClient

    from mediagent.server.app import create_app


@unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server/httpx dependencies are not installed")
class AssetSourcesApiTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.database = root / "data" / "catalog.sqlite3"
        self.library = root / "library"
        self.library.mkdir()
        app = create_app(
            db_path=self.database, data_dir=self.database.parent, library_dir=self.library,
            cwd=root, env={}, enable_worker=False,
        )
        self.client = self.enterContext(TestClient(app))
        self.seed("asset_first", "pixiv")

    def seed(self, asset_id: str, platform: str) -> None:
        path = self.library / f"{asset_id}.png"
        path.write_bytes(PNG_1X1)
        _seed_custom_asset(
            self.database, asset_id=asset_id, media_type="image", file_path=path,
            library_dir=self.library, platform=platform, mime_type="image/png", role="original",
        )

    def add_source(self, platform: str, remote_id: str, author: str) -> None:
        item = db.upsert_media_item(self.database, {
            "platform": platform, "remote_id": remote_id, "media_type": "image",
            "author_name": author, "source_url": f"https://example.test/{remote_id}",
        })
        assets.attach_media_item(self.database, media_item_id=item["id"], asset_id="asset_first")

    def listing(self, **params) -> dict:
        response = self.client.get("/api/assets", params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def import_local(self, name: str = "Zebra 主角.png", *, legacy: bool = False) -> dict:
        sample = self.library.parent / name
        sample.write_bytes(PNG_1X1)
        result = local_import.import_input(
            db_path=self.database, library_root=self.library, input_path=sample,
            configured_library_roots=[self.library], data_dir=self.database.parent, dry_run=False,
        )
        imported = result["results"][0]
        if legacy:
            # Pre-upgrade entries without an override keep the original local name.
            with db.connect(self.database) as connection:
                connection.execute(
                    "UPDATE library_entries SET display_name_override = NULL WHERE local_path = ?",
                    (imported["target_path"],),
                )
        return imported

    def assert_download(self, item: dict, name: str) -> None:
        response = self.client.get(item["media_url"] + "&download=1")
        self.assertEqual(response.content, PNG_1X1)
        self.assertEqual(response.headers["content-disposition"], "attachment; filename*=UTF-8''" + quote(name))

    def test_short_name_drives_listing_and_download_with_searchable_local_aliases(self) -> None:
        imported = self.import_local()
        item, = self.listing(asset_id=imported["asset_id"])["assets"]
        self.assertRegex(item["filename"], r"^photo-[0-9a-f]{6}\.png$")
        self.assertNotIn("Zebra", str(item))
        self.assert_download(item, item["filename"])
        duplicate = self.import_local("Second copy.png")
        self.assertEqual(duplicate["asset_id"], imported["asset_id"])
        for query in (item["filename"], "zebra 主角", "SECOND COPY"):
            with self.subTest(query=query):
                result = self.client.post("/api/assets/search", json={"query": query}).json()
                found, = result["assets"]
                self.assertEqual(found["entry_id"], item["entry_id"])
                self.assertEqual(found["filename"], item["filename"])
        self.assertEqual(self.listing(query=self.library.parent.name)["total"], 0)
        library_content.rename_entry(
            self.database, entry_id=item["entry_id"], name="Chosen", library_root=self.library,
        )
        self.assertEqual(self.listing(query="zebra")["total"], 0)
        self.assertEqual(self.listing(query="Second copy")["total"], 0)

    def test_local_alias_does_not_match_sibling_or_other_platform(self) -> None:
        imported = self.import_local()
        item, = self.listing(asset_id=imported["asset_id"])["assets"]
        with db.connect(self.database) as connection:
            sid = connection.execute(
                "SELECT media_item_id FROM asset_sources WHERE asset_id = ?", (imported["asset_id"],)
            ).fetchone()[0]
        assets.attach_media_item(self.database, media_item_id=sid, asset_id="asset_first")
        self.assertEqual(self.listing()["total"], 2)
        found, = self.listing(query="zebra 主角", platform="local")["assets"]
        self.assertEqual(found["entry_id"], item["entry_id"])
        self.assertEqual(self.listing(query="zebra", platform="pixiv")["total"], 0)

    def test_legacy_original_name_drives_listing_search_sort_and_download_until_renamed(self) -> None:
        imported = self.import_local(legacy=True)
        self.assertNotEqual(Path(imported["target_path"]).name, "Zebra 主角.png")
        names = [item["filename"] for item in self.listing(sort="name")["assets"]]
        self.assertEqual(names, ["asset_first.png", "Zebra 主角.png"])
        item = self.listing(query="zebra 主角")["assets"][0]
        self.assertEqual(item["asset_id"], imported["asset_id"])
        self.assert_download(item, "Zebra 主角.png")
        library_content.rename_entry(
            self.database, entry_id=item["entry_id"], name="Renamed", library_root=self.library,
        )
        self.assertEqual(self.listing(query="zebra")["total"], 0)
        renamed = self.listing(query="renamed")["assets"][0]
        self.assertEqual(renamed["filename"], "Renamed")
        self.assert_download(renamed, "Renamed")

    def test_unsafe_or_missing_original_names_fall_back_to_the_managed_basename(self) -> None:
        imported = self.import_local(legacy=True)
        fallback = Path(imported["target_path"]).name
        for name in (None, "../other.png", r"dir\other.png", "C:other.png", "file\nname", ["other"]):
            with self.subTest(name=name), db.connect(self.database) as connection:
                connection.execute(
                    "UPDATE media_items SET metadata_json = ? WHERE platform = 'local'",
                    (json.dumps({"local": {"original_name": name}}),),
                )
                connection.commit()
                item = self.listing(asset_id=imported["asset_id"])["assets"][0]
                self.assertEqual(item["filename"], fallback)
                self.assert_download(item, fallback)
                self.assertEqual(self.listing(query="other")["total"], 0)

    def test_completed_job_alias_resolves_to_canonical_files_without_widening_unknown_ids(self) -> None:
        self.seed("asset_second", "instagram")
        self.seed("asset_unrelated", "telegram")
        with db.connect(self.database) as connection:
            source = connection.execute(
                "SELECT media_item_id FROM asset_sources WHERE asset_id = 'asset_second'"
            ).fetchone()[0]
        merged = assets.attach_media_item(self.database, media_item_id=source, asset_id="asset_first")
        alias = ({"asset_first", "asset_second"} - {merged["id"]}).pop()

        result = self.listing(asset_id=alias, limit=1)
        self.assertEqual(result["total"], 2)
        self.assertTrue(result["has_more"])
        self.assertEqual(result["assets"][0]["asset_id"], merged["id"])
        self.assertEqual(result["facets"]["platforms"], ["instagram", "pixiv"])
        self.assertEqual(result, self.listing(asset_id=merged["id"], limit=1))
        missing = self.listing(asset_id="asset_missing")
        self.assertEqual(missing["total"], 0)
        self.assertEqual(missing["facets"]["platforms"], [])

    def test_secondary_sources_match_platform_author_and_remote_id_without_duplicate_rows(self) -> None:
        self.add_source("instagram", "mirror-01", "Alice")
        self.add_source("instagram", "mirror-02", "Émile")
        self.add_source("telegram", "forward-03", "Alice")
        result = self.listing()
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["assets"][0]["platform"], "pixiv")
        self.assertEqual(result["facets"]["platforms"], ["instagram", "pixiv", "telegram"])
        for params in ({"query": "émILE"}, {"query": "mirror-02"}, {"platform": "INSTAGRAM", "query": "émile"}):
            with self.subTest(params=params):
                filtered = self.listing(**params)
                self.assertEqual(filtered["total"], 1)
                item = filtered["assets"][0]
                self.assertEqual(item["platform"], "instagram")
                self.assertEqual(item["author_name"], "Émile")
                self.assertEqual(item["source_url"], "https://example.test/mirror-02")
        self.assertEqual(self.listing(platform="telegram", query="Émile")["total"], 0)
        self.assertEqual(self.listing(platform="local")["total"], 0)
        self.assertEqual(self.listing(platform="telegram")["assets"][0]["author_name"], "Alice")

    def test_facets_and_pages_count_visible_files_independently_of_source_count(self) -> None:
        self.add_source("instagram", "copy-one", "First")
        self.add_source("instagram", "copy-two", "Second")
        self.seed("asset_third", "instagram")
        self.seed("asset_hidden", "telegram")
        with db.connect(self.database) as connection:
            connection.execute("UPDATE assets SET state = 'removed' WHERE id = 'asset_hidden'")
            connection.execute("UPDATE library_entries SET state = 'removed' WHERE id = 'entry_asset_hidden'")
            connection.execute("UPDATE asset_representations SET active = 0 WHERE asset_id = 'asset_hidden'")
        first = self.listing(platform="instagram", limit=1, sort="name")
        second = self.listing(platform="instagram", limit=1, sort="name", offset=1)
        self.assertEqual(first["total"], 2)
        self.assertTrue(first["has_more"])
        self.assertEqual(first["assets"][0]["asset_id"], "asset_first")
        self.assertEqual(second["assets"][0]["asset_id"], "asset_third")
        self.assertFalse(second["has_more"])
        self.assertEqual(first["facets"]["platforms"], ["instagram", "pixiv"])
        self.assertEqual(self.listing(state="removed")["facets"]["platforms"], ["telegram"])
