"""Offline coverage of future-only automatic labels on the managed ledger."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from mediagent import core
from mediagent.core import asset_tags, auto_naming, db, library_content, local_import
from mediagent.server import work_catalog


class AutoNamingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.library = self.root / "library"
        self.db = self.root / "catalog.sqlite3"
        db.initialize_database(self.db)
        model = self.enterContext(patch.object(core, "naming_inference", create=True))
        self.suggest = model.suggest
        self.suggest.return_value = "misty-mountains"

    def add(self, name, payload=None, *, mime="image/jpeg", folder="pictures", source=None):
        source = source or name
        db.upsert_media_item(self.db, {
            "platform": "example", "remote_id": source, "status": "downloaded",
            "media_type": "comic" if folder.startswith("comic") else (mime or "unknown").split("/")[0],
        })
        path = self.library / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload or name.encode())
        checksum, size = library_content.sha256_checksum(path)
        record = db.upsert_media_file(
            self.db, platform="example", remote_id=source, file_key=name,
            remote_url=None, local_path=str(path), mime_type=mime, size_bytes=size,
            status="downloaded", checksum=checksum, library_relative_path=str(path.relative_to(self.library)),
        )
        return library_content.adopt_media_file(self.db, file_id=record["id"])["entry_id"]

    def entry(self, key):
        with db.connect(self.db) as con:
            return dict(con.execute("SELECT * FROM library_entries WHERE id=?", (key,)).fetchone())

    def process(self):
        return auto_naming.process_one(self.db, self.root, self.library)

    def import_file(self, source):
        local_import.import_input(
            db_path=self.db, library_root=self.library, input_path=source,
            configured_library_roots=[], data_dir=self.root / "data", dry_run=False,
        )

    def legacy_library(self):
        # Simulate a library from before default short names, without a
        # projection or a recorded boundary for existing imports.
        with db.connect(self.db) as con:
            con.execute("UPDATE library_entries SET display_name_override=NULL")
            con.execute("DELETE FROM schema_meta WHERE key='short_names_after_file_id'")
        db.initialize_database(self.db)

    def test_opt_in_is_atomic_idempotent_and_never_queues_dedup_or_resync(self):
        before = self.add("old.jpg", b"old")
        self.legacy_library()
        auto_naming.configure(self.db, False)
        self.assertFalse(self.process())
        self.assertEqual(auto_naming.status(self.db), {"enabled": False, "pending": 0, "named": 0, "failed": 0})
        with db.connect(self.db) as con:
            self.assertFalse(db._table_exists(con, "auto_naming"))
        auto_naming.configure(self.db, True)
        auto_naming.configure(self.db, True)
        self.assertEqual(self.add("other.jpg", b"old"), before)
        self.assertEqual(self.add("old.jpg", b"old"), before)
        self.assertFalse(self.process())
        self.assertIsNone(self.entry(before)["display_name_override"])
        with db.connect(self.db) as con:
            con.execute("""
                INSERT INTO library_entries(id,content_blob_id,presentation_key,local_path,created_at,updated_at)
                SELECT 'test',content_blob_id,'test','test.jpg',created_at,updated_at FROM library_entries
            """)
            self.assertEqual(con.execute("SELECT count(*) FROM auto_naming_queue").fetchone()[0], 1)
            con.rollback()
        self.assertEqual(auto_naming.status(self.db)["pending"], 0)
        self.assertEqual(db.get_schema_version(self.db), "20")
        self.suggest.assert_not_called()

    def test_only_the_display_name_changes_and_search_refreshes(self):
        auto_naming.configure(self.db, True)
        key = self.add("first.jpg")
        self.assertEqual(self.add("duplicate.jpg", b"first.jpg"), key)
        before = self.entry(key)
        original = work_catalog.query_works(self.db)["assets"]
        self.assertEqual(len(original), 2)
        self.assertEqual(auto_naming.status(self.db)["pending"], 1)
        self.assertTrue(self.process())
        self.assertFalse(self.process())
        self.suggest.assert_called_once_with(self.root, Path(before["local_path"]), "image")
        self.assertEqual(self.entry(key), {**before, "display_name_override": "misty-mountains.jpg"})
        self.assertEqual(Path(before["local_path"]).read_bytes(), b"first.jpg")
        results = work_catalog.query_works(self.db, query="misty-mountains")["assets"]
        revisions = {item["work_id"]: item["revision"] for item in original}
        self.assertEqual({item["work_id"] for item in results}, set(revisions))
        for row in results:
            self.assertEqual(row["revision"], revisions[row["work_id"]] + 1)
            self.assertEqual(row["filename"], "misty-mountains.jpg")
        self.assertEqual(asset_tags.search(self.db, terms=["misty-mountains"])["count"], 1)
        self.assertEqual(self.add("third.jpg", b"first.jpg"), key)
        self.assertFalse(self.process())
        self.assertEqual(auto_naming.status(self.db)["named"], 1)

    def test_local_import_keeps_original_name_search_and_manual_rename(self):
        auto_naming.configure(self.db, True)
        source = self.root / "mountain-original.JPEG"
        Image.new("RGB", (8, 8), "green").save(source)
        self.import_file(source)
        entry = self.add("second.jpg", source.read_bytes())
        self.assertTrue(self.process())
        card, = work_catalog.query_works(self.db, query=source.name)["assets"]
        self.assertEqual(card["entry_id"], entry)
        self.assertEqual(card["filename"], "misty-mountains.JPEG")
        self.assertTrue(self.suggest.call_args.args[1].is_relative_to(self.library))
        before = work_catalog.query_works(self.db, view="members")["assets"]
        self.assertCountEqual([m["filename"] for m in before], ["misty-mountains.JPEG", "misty-mountains.jpg"])
        result = work_catalog.rename_member(
            self.db, self.library, card["work_id"], card["cover_member_id"],
            entry_id=entry, name="edited.JPEG", expected_revision=card["revision"],
            dry_run=False, expected_references=2,
        )
        self.assertEqual(result["filename"], "edited.JPEG")
        after = work_catalog.query_works(self.db, view="members")["assets"]
        self.assertCountEqual([m["filename"] for m in after], ["edited.JPEG", "edited.jpg"])
        self.assertTrue(source.exists())
        self.assertFalse(self.process())

    def test_imported_comic_uses_managed_archive_only(self):
        auto_naming.configure(self.db, True)
        source = self.root / "album.cbz"
        with ZipFile(source, "w") as archive:
            archive.writestr("01.jpg", b"image")
        self.import_file(source)
        card, = work_catalog.query_works(self.db)["assets"]
        self.assertEqual(card["media_type"], "comic")
        entry = self.entry(card["entry_id"])
        self.assertTrue(self.process())
        target = Path(entry["local_path"])
        self.assertTrue(target.is_relative_to(self.library))
        self.suggest.assert_called_once_with(self.root, target, "comic")
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(self.entry(card["entry_id"])["display_name_override"], "misty-mountains.cbz")

    def test_incomplete_adoption_does_not_consume_or_block_other_jobs(self):
        auto_naming.configure(self.db, True)
        with db.connect(self.db) as con:
            con.execute("""
                INSERT INTO content_blobs VALUES('blob','digest',10,'image/jpeg','now','now')
            """)
            con.execute("""
                INSERT INTO library_entries(id,content_blob_id,presentation_key,local_path,created_at,updated_at)
                VALUES ('partial','blob','media','partial.jpg','now','now')
            """)
        self.assertFalse(self.process())
        self.add("ready.jpg")
        self.assertTrue(self.process())
        self.assertEqual(auto_naming.status(self.db)["pending"], 1)
        with db.connect(self.db) as con:
            con.execute("UPDATE auto_naming_queue SET queued_at=0")
        self.assertTrue(self.process())
        self.assertEqual(auto_naming.status(self.db)["failed"], 1)
        self.suggest.assert_called_once()

    def start_move(self, con):
        con.execute("""
            INSERT INTO work_operations(id,digest,action,targets_json,manifest,created_at)
            VALUES('move','digest','remove','[]','{}','now')
        """)

    def test_move_after_claim_or_during_inference_defers_without_failure(self):
        auto_naming.configure(self.db, True)
        entry = self.add("photo.jpg")
        claim = auto_naming._claim

        def during_claim(con):
            result = claim(con)
            self.start_move(con)
            return result

        def during_inference(*_):
            with db.connect(self.db) as con:
                self.start_move(con)
            return "interrupted-caption"

        def resume():
            self.assertEqual(auto_naming.status(self.db), {"enabled": True, "pending": 1, "named": 0, "failed": 0})
            self.assertIsNone(self.entry(entry)["display_name_override"])
            with db.connect(self.db) as con:
                task = con.execute("SELECT token,lease_until FROM auto_naming_queue").fetchone()
                self.assertIsNone(task["token"])
                self.assertGreater(task["lease_until"], 0)
                con.execute("DELETE FROM work_operations WHERE id='move'")
                con.execute("UPDATE auto_naming_queue SET lease_until=0")

        with patch.object(auto_naming, "_claim", during_claim):
            self.assertFalse(self.process())
        self.suggest.assert_not_called()
        resume()
        self.suggest.side_effect = during_inference
        self.assertFalse(self.process())
        resume()
        self.suggest.side_effect = None
        self.assertTrue(self.process())
        self.assertEqual(self.entry(entry)["display_name_override"], "misty-mountains.jpg")

    def test_pending_move_cannot_requeue_a_superseded_lease(self):
        auto_naming.configure(self.db, True)
        self.add("photo.jpg")

        def transfer(*_):
            with db.connect(self.db) as con:
                con.execute("UPDATE auto_naming_queue SET token='replacement'")
                self.start_move(con)
            return "stale-caption"

        self.suggest.side_effect = transfer
        self.assertFalse(self.process())
        with db.connect(self.db) as con:
            self.assertEqual(con.execute("SELECT token FROM auto_naming_queue").fetchone()[0], "replacement")

    def test_disable_drops_pending_and_invalidates_an_inflight_result(self):
        auto_naming.configure(self.db, True)
        first = self.add("one.jpg")
        second = self.add("two.jpg")

        def stop(*_):
            auto_naming.configure(self.db, False)
            self.assertEqual(auto_naming.status(self.db)["pending"], 0)
            auto_naming.configure(self.db, True)
            return "late-result"

        self.suggest.side_effect = stop
        self.assertFalse(self.process())
        self.assertFalse(self.process())
        self.assertIsNone(self.entry(first)["display_name_override"])
        self.assertIsNone(self.entry(second)["display_name_override"])
        self.assertEqual(auto_naming.status(self.db), {"enabled": True, "pending": 0, "named": 0, "failed": 0})

    def test_manual_rename_and_retirement_cancel_the_job(self):
        auto_naming.configure(self.db, True)
        entry = self.add("photo.jpg")

        def rename(*_):
            library_content.rename_entry(self.db, entry_id=entry, name="custom.jpg", library_root=self.library)
            return "late-caption"

        self.suggest.side_effect = rename
        self.assertFalse(self.process())
        self.assertEqual(self.entry(entry)["display_name_override"], "custom")
        other = self.add("other.jpg")
        with db.connect(self.db) as con:
            con.execute("UPDATE library_entries SET state='removed' WHERE id=?", (other,))
            con.execute("UPDATE library_entries SET state='active' WHERE id=?", (other,))
        self.assertFalse(self.process())
        self.assertIsNone(self.entry(other)["display_name_override"])
        self.suggest.assert_called_once()

    def test_cancel_replaced_file_changed_revision_and_stale_lease(self):
        auto_naming.configure(self.db, True)

        def replace(_data, path, _kind):
            other = path.with_suffix(".tmp")
            other.write_bytes(b"x" * path.stat().st_size)
            other.replace(path)
            return "old-photo"

        def change(*_):
            with db.connect(self.db) as con:
                con.execute("UPDATE works SET revision=revision+1")
            return "late-photo"

        def expire(*_):
            with db.connect(self.db) as con:
                con.execute("UPDATE auto_naming_queue SET lease_until=0")
            return "stale-lease"

        for fn in (replace, change, expire):
            key = self.add(fn.__name__ + ".jpg")
            self.suggest.side_effect = fn
            self.assertEqual(self.process(), fn is not expire)
            self.assertIsNone(self.entry(key)["display_name_override"])
        self.suggest.side_effect = None
        self.assertTrue(self.process())
        self.assertEqual(auto_naming.status(self.db), {"enabled": True, "pending": 0, "named": 1, "failed": 2})

    def test_unsafe_path_and_failed_model_results_are_aggregated_only(self):
        auto_naming.configure(self.db, True)
        key = self.add("one.jpg")
        self.assertTrue(auto_naming.process_one(self.db, self.root, self.library / "elsewhere"))
        self.suggest.assert_not_called()
        self.assertIsNone(self.entry(key)["display_name_override"])
        self.suggest.side_effect = ["", "../escape", RuntimeError("private error")]
        for i in range(3):
            key = self.add(f"{i}.jpg")
            self.assertTrue(self.process())
            self.assertIsNone(self.entry(key)["display_name_override"])
        self.assertEqual(auto_naming.status(self.db), {"enabled": True, "pending": 0, "named": 0, "failed": 4})

    def test_missing_caption_uses_an_english_label_without_erasing_source(self):
        auto_naming.configure(self.db, True)
        self.suggest.return_value = None
        entry = self.add("山林.jpg")
        self.assertTrue(self.process())
        record = self.entry(entry)
        self.assertRegex(record["display_name_override"], r"^image-[a-f0-9]{6}\.jpg$")
        self.assertEqual(Path(record["local_path"]).name, "山林.jpg")
        self.assertFalse(self.process())

    def test_suffixes_duplicate_titles_and_nonvisual_fallback(self):
        auto_naming.configure(self.db, True)
        image = self.add("one.jpg")
        duplicate = self.add("two.jpg")
        video = self.add("video.mp4", mime="video/mp4")
        audio = self.add("audio.mp3", mime="audio/mpeg")
        for _ in range(4):
            self.assertTrue(self.process())
        self.assertEqual(self.entry(image)["display_name_override"], "misty-mountains.jpg")
        self.assertRegex(self.entry(duplicate)["display_name_override"], r"^misty-mountains-[0-9a-f]{6}\.jpg$")
        self.assertEqual(self.entry(video)["display_name_override"], "misty-mountains.mp4")
        self.assertRegex(self.entry(audio)["display_name_override"], r"^audio-[0-9a-f]{6}\.mp3$")
        self.assertEqual([call.args[2] for call in self.suggest.call_args_list], ["image", "image", "video"])

    def test_local_original_reserves_its_name_before_the_first_gallery_query(self):
        source = self.root / "Misty-Mountains.JPG"
        Image.new("RGB", (8, 8), "blue").save(source)
        self.import_file(source)
        self.legacy_library()
        auto_naming.configure(self.db, True)
        new = self.add("second.jpg")
        self.assertTrue(self.process())
        with db.connect(self.db) as con:
            self.assertFalse(db._table_exists(con, "work_cards"))
        self.assertRegex(self.entry(new)["display_name_override"], r"^misty-mountains-[0-9a-f]{6}\.jpg$")
        self.assertEqual(work_catalog.query_works(self.db, query=source.name)["assets"][0]["filename"], source.name)

    def test_visible_jpeg_suffix_is_checked_even_when_storage_uses_jpg(self):
        first = self.root / "MISTY-mountains.jpeg"
        second = self.root / "second.JPEG"
        Image.new("RGB", (8, 8), "blue").save(first)
        Image.new("RGB", (8, 8), "red").save(second)
        self.import_file(first)
        self.legacy_library()
        work_catalog.refresh(self.db)
        auto_naming.configure(self.db, True)
        self.import_file(second)
        self.assertTrue(self.process())
        item, = work_catalog.query_works(self.db, query=second.name)["assets"]
        self.assertRegex(item["filename"], r"^misty-mountains-[0-9a-f]{6}\.JPEG$")
        self.assertTrue(self.entry(item["entry_id"])["local_path"].endswith(".jpg"))

    def test_cold_managed_names_and_manual_names_reserve_codes_but_not_the_entry_itself(self):
        original = self.add("Misty-Mountains.jpg")
        manual = self.add("manual.jpg")
        self.legacy_library()
        auto_naming.configure(self.db, True)
        new = self.add("second.jpg")
        first_code = auto_naming._code(new + ":1")
        library_content.rename_entry(self.db, entry_id=manual, name=f"misty-mountains-{first_code}.jpg",
                                     library_root=self.library)
        self.assertTrue(self.process())
        expected = "misty-mountains-" + auto_naming._code(new + ":2") + ".jpg"
        self.assertEqual(self.entry(new)["display_name_override"], expected)
        self.assertIsNone(self.entry(original)["display_name_override"])
        self.suggest.return_value = "green-valley"
        own = self.add("green-valley.jpg")
        self.assertTrue(self.process())
        self.assertEqual(self.entry(own)["display_name_override"], "green-valley.jpg")

    def test_existing_queue_upgrades_indexes_and_exhausted_codes_keep_original(self):
        auto_naming.configure(self.db, True)
        first = self.add("first.jpg")
        self.assertTrue(self.process())
        with db.connect(self.db) as con:
            con.execute("DROP INDEX naming_paths")
            con.execute("DROP INDEX naming_originals")
        next_entry = self.add("second.jpg")
        self.assertTrue(self.process())
        with db.connect(self.db) as con:
            self.assertEqual(con.execute("""SELECT count(*) FROM sqlite_master WHERE type='index'
                AND name IN ('naming_paths','naming_originals')""").fetchone()[0], 2)
        last = self.add("third.jpg")
        with patch.object(auto_naming, "_code", return_value=auto_naming._code(next_entry + ":1")) as code:
            self.assertTrue(self.process())
        self.assertEqual(code.call_count, 7)
        self.assertEqual(self.entry(first)["display_name_override"], "misty-mountains.jpg")
        self.assertIsNone(self.entry(last)["display_name_override"])
        self.assertEqual(auto_naming.status(self.db)["failed"], 1)

    def test_disabled_naming_preserves_prior_labels_and_does_not_catch_up(self):
        auto_naming.configure(self.db, True)
        entry = self.add("first.jpg")
        self.assertTrue(self.process())
        auto_naming.configure(self.db, False)
        local = self.root / "假日.JPEG"
        Image.new("RGB", (8, 8), "green").save(local)
        self.import_file(local)
        remote = self.add("20261231__example__42__p1.jpg")
        auto_naming.configure(self.db, True)
        self.assertFalse(self.process())
        self.assertEqual(self.entry(entry)["display_name_override"], "misty-mountains.jpg")
        short = self.entry(remote)["display_name_override"]
        self.assertRegex(short, r"^photo-[0-9a-f]{6}\.jpg$")
        card, = work_catalog.query_works(self.db, query=local.name)["assets"]
        self.assertRegex(card["filename"], r"^photo-[0-9a-f]{6}\.JPEG$")
        self.assertCountEqual([row["filename"] for row in work_catalog.query_works(self.db)["assets"]],
                              ["misty-mountains.jpg", card["filename"], short])
        self.suggest.assert_called_once()

    def test_short_names_are_immediate_without_installing_or_running_the_model(self):
        for name, mime, kind in (
            ("海邊.jpg", "image/jpeg", "photo"), ("影片.mp4", "video/mp4", "video"),
            ("音訊.mp3", "audio/mpeg", "audio"), ("漫畫.cbz", "application/vnd.comicbook+zip", "comic"),
            ("file.bin", "application/octet-stream", "file"), ("missing.png", None, "photo"),
        ):
            with self.subTest(name=name):
                key = self.add(name, mime=mime)
                entry = self.entry(key)
                label = Path(entry["display_name_override"])
                self.assertRegex(label.stem, rf"^{kind}-[0-9a-f]{{6}}$")
                self.assertEqual(label.suffix, Path(name).suffix)
                self.assertEqual(Path(entry["local_path"]).name, name)
        page = self.add("01.jpg", folder="comic-pages")
        subtitle = self.add("subtitles.srt", mime="application/x-subrip")
        self.assertIsNone(self.entry(page)["display_name_override"])
        self.assertIsNone(self.entry(subtitle)["display_name_override"])
        self.assertFalse(self.process())
        with db.connect(self.db) as con:
            self.assertFalse(db._table_exists(con, "auto_naming_queue"))
        self.suggest.assert_not_called()

    def test_short_code_collision_rolls_over_without_growing_or_renaming_duplicates(self):
        self.add("PHOTO-ffffff.JPEG")
        self.legacy_library()
        with patch.object(auto_naming, "_code", return_value="ffffff"):
            a = self.add("one.jpg", b"one")
            b = self.add("two.jpg", b"two")
            self.assertEqual(self.add("another.jpg", b"one"), a)
        self.assertEqual(self.entry(a)["display_name_override"], "photo-000000.jpg")
        self.assertEqual(self.entry(b)["display_name_override"], "photo-000001.jpg")
        library_content.rename_entry(self.db, entry_id=b, name="my-photo.jpg", library_root=self.library)
        db.initialize_database(self.db)
        self.assertEqual(self.add("again.jpg", b"two"), b)
        self.assertEqual(self.entry(b)["display_name_override"], "my-photo")
        self.assertEqual(self.entry(a)["display_name_override"], "photo-000000.jpg")

    def test_upgrade_does_not_name_historical_files_first_adopted_after_restart(self):
        db.upsert_media_item(self.db, {
            "platform": "example", "remote_id": "earlier", "status": "downloaded", "media_type": "photo",
        })
        self.library.mkdir()
        files = []
        for name in ("legacy.jpg", "backfill.jpg"):
            path = self.library / name
            path.write_bytes(name.encode())
            checksum, size = library_content.sha256_checksum(path)
            files.append(db.upsert_media_file(
                self.db, platform="example", remote_id="earlier", file_key=name, remote_url=None,
                local_path=str(path), mime_type="image/jpeg", size_bytes=size, status="downloaded",
                checksum=checksum, library_relative_path=name,
            )["id"])
        self.legacy_library()
        newer = self.add("new.jpg")
        db.initialize_database(self.db)
        for enabled, file_id in enumerate(files):
            auto_naming.configure(self.db, bool(enabled))
            entry = library_content.adopt_media_file(self.db, file_id=file_id)["entry_id"]
            self.assertIsNone(self.entry(entry)["display_name_override"])
        self.assertFalse(self.process())
        self.assertRegex(self.entry(newer)["display_name_override"], r"^photo-[0-9a-f]{6}\.jpg$")
        self.suggest.assert_not_called()

    def test_companions_and_comic_pages_are_not_captioned(self):
        auto_naming.configure(self.db, True)
        page = self.add("p1.jpg", folder="comic-pages", source="series")
        archive = self.add("series.cbz", folder="comic", source="series", mime="application/vnd.comicbook+zip")
        subtitle = self.add("captions.vtt", mime="text/vtt")
        self.assertEqual(auto_naming.status(self.db)["pending"], 1)
        self.assertTrue(self.process())
        self.assertIsNone(self.entry(page)["display_name_override"])
        self.assertIsNone(self.entry(subtitle)["display_name_override"])
        self.assertEqual(self.entry(archive)["display_name_override"], "misty-mountains.cbz")
        self.suggest.assert_called_once_with(self.root, Path(self.entry(archive)["local_path"]), "comic")
