from __future__ import annotations

import asyncio
import io
import os
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from mediagent.core import db
from mediagent.server import asset_media, thumbnails
from tests.fs_helpers import link_directory
from tests.test_asset_media_api import HAS_SERVER_TEST_DEPS, PNG_1X1, _seed_custom_asset


class ThumbnailTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "db.sqlite3"
        self.library = self.root / "library"
        self.data = self.root / "data"
        self.library.mkdir()
        self.data.mkdir()
        self.roots = self.db, self.library, self.data
        db.initialize_database(self.db)

    def seed(self, name="asset_a", content=PNG_1X1) -> Path:
        path = self.library / (name + ".png")
        path.write_bytes(content)
        _seed_custom_asset(
            self.db, asset_id=name, media_type="image", file_path=path, library_dir=self.library,
            mime_type="image/png", platform="local", role="original",
        )
        return path

    def test_photo_and_comic_cover_strip_private_metadata_and_apply_orientation(self) -> None:
        jpeg = self.root / "private.jpg"
        exif = Image.Exif()
        exif[274] = 6
        exif[315] = "test-author-private"
        with Image.new("RGB", (1200, 800), "blue") as image:
            image.save(jpeg, exif=exif)
        cbz = self.root / "book.cbz"
        with zipfile.ZipFile(cbz, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(jpeg, "01.jpg")
            archive.writestr("02.png", PNG_1X1)
        for name, kind in ((jpeg, "image"), (cbz, "comic")):
            data = thumbnails.render(name, kind, name.stat().st_size)
            self.assertTrue(thumbnails.valid(data))
            self.assertNotIn(b"test-author-private", data)
            with Image.open(io.BytesIO(data)) as derivative:
                self.assertEqual(derivative.size, (320, 480))
                self.assertFalse(derivative.getexif())
        with patch.object(thumbnails, "MAX_ARCHIVE_INDEX", 4):
            with self.assertRaises(thumbnails.ThumbnailUnavailable):
                thumbnails.render(cbz, "comic", cbz.stat().st_size)
        with patch.object(thumbnails, "MAX_ARCHIVE_ENTRIES", 1):
            with self.assertRaises(thumbnails.ThumbnailUnavailable):
                thumbnails.render(cbz, "comic", cbz.stat().st_size)

    def test_unsupported_content_is_never_sent_as_a_thumbnail(self) -> None:
        raw = self.seed(content=b"private invalid image")
        with self.assertRaises(asset_media.AssetMediaError) as error:
            asset_media.get_or_create_thumbnail(*self.roots, "asset_a")
        self.assertEqual(error.exception.status_code, 404)
        self.assertFalse((self.data / "thumbnails").exists())
        self.assertEqual(raw.read_bytes(), b"private invalid image")
        with patch.object(thumbnails, "MAX_PIXELS", 0):
            raw.write_bytes(PNG_1X1)
            with self.assertRaises(thumbnails.ThumbnailUnavailable):
                thumbnails.render(raw, "image", len(PNG_1X1))

    def test_video_has_fixed_limits_and_no_network_access_or_external_playlist_input(self) -> None:
        with (
            patch("shutil.which", return_value="ffmpeg"),
            patch("subprocess.run", side_effect=subprocess.TimeoutExpired("ffmpeg", 5)) as run,
        ):
            with self.assertRaises(thumbnails.ThumbnailUnavailable):
                thumbnails.render(self.root / "movie.mp4", "video", 123)
        self.assertEqual(run.call_count, 1)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file")
        self.assertNotIn("hls", args[args.index("-format_whitelist") + 1])
        self.assertEqual(args[args.index("-threads") + 1], "1")
        self.assertEqual(args[args.index("-frames:v") + 1], "1")
        self.assertEqual(run.call_args.kwargs["timeout"], 5)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_corrupt_cache_regenerates_and_replaced_file_uses_a_new_key(self) -> None:
        path = self.seed()
        cached, mime = asset_media.get_or_create_thumbnail(*self.roots, "asset_a")
        self.assertEqual(mime, "image/webp")
        cached.write_bytes(b"broken")
        with patch.object(thumbnails, "render", wraps=thumbnails.render) as render:
            restored, _ = asset_media.get_or_create_thumbnail(*self.roots, "asset_a")
            self.assertTrue(thumbnails.valid(restored.read_bytes()))
            asset_media.get_or_create_thumbnail(*self.roots, "asset_a")
            self.assertEqual(render.call_count, 1)
        old_time = path.stat().st_mtime_ns
        replacement = path.with_suffix(".new")
        replacement.write_bytes(PNG_1X1)
        os.utime(replacement, ns=(old_time, old_time))
        os.replace(replacement, path)
        refreshed, _ = asset_media.get_or_create_thumbnail(*self.roots, "asset_a")
        self.assertNotEqual(refreshed, cached)

    def test_external_source_is_never_opened_and_relocated_library_still_works(self) -> None:
        path = self.seed()
        external = self.root / "external.png"
        with db.connect(self.db) as conn:
            conn.execute(
                "UPDATE library_entries SET local_path = ?, library_relative_path = ?",
                (str(external), path.name),
            )
        real_resolve = Path.resolve

        def resolve(candidate, *args, **kwargs):
            self.assertNotEqual(candidate, external)
            return real_resolve(candidate, *args, **kwargs)

        with patch.object(Path, "resolve", resolve):
            info = asset_media.resolve_safe_asset_file(self.db, self.library, "asset_a")
            self.assertEqual(info["path"], path.resolve())
            with db.connect(self.db) as conn:
                conn.execute("UPDATE library_entries SET library_relative_path = ?", ("../external.png",))
            with self.assertRaises(asset_media.AssetMediaError) as error:
                asset_media.resolve_safe_asset_file(self.db, self.library, "asset_a")
            self.assertEqual(error.exception.status_code, 403)

    def test_removed_during_render_is_not_published_or_cached(self) -> None:
        self.seed()
        original = thumbnails.render

        def render(*args):
            result = original(*args)
            with db.connect(self.db) as conn:
                conn.execute("UPDATE asset_representations SET active = 0")
            return result

        with patch.object(thumbnails, "render", side_effect=render):
            with self.assertRaises(asset_media.AssetMediaError) as error:
                asset_media.get_or_create_thumbnail(*self.roots, "asset_a")
            self.assertEqual(error.exception.status_code, 404)
        self.assertFalse((self.data / "thumbnails").exists())

    def test_cleanup_uses_only_database_and_cache_and_keeps_unrelated_files(self) -> None:
        self.seed()
        cached, _ = asset_media.get_or_create_thumbnail(*self.roots, "asset_a")
        unrelated = cached.parent / "personal_0123456789abcdef.webp"
        unrelated.write_bytes(b"not a thumbnail")
        with patch.object(asset_media, "_resolve_entry_candidate", side_effect=AssertionError("media accessed")):
            kept = asset_media.cleanup_thumbnail_cache(*self.roots, grace_seconds=0)
            self.assertEqual(kept, {"scanned": 1, "kept": 1, "removed": 0})
            with db.connect(self.db) as conn:
                conn.execute("UPDATE asset_representations SET active = 0")
            deleted = asset_media.cleanup_thumbnail_cache(*self.roots, grace_seconds=0)
            self.assertEqual(deleted["removed"], 1)
        self.assertFalse(cached.exists())
        self.assertTrue(unrelated.exists())

    def test_cache_link_cannot_read_or_delete_outside_its_root(self) -> None:
        self.seed()
        protected = self.root / "protected"
        protected.mkdir()
        sentinel = protected / "asset_a_0123456789abcdef.webp"
        sentinel.write_bytes(b"must stay private")
        link_directory(self.data / "thumbnails", protected)
        with self.assertRaises(asset_media.AssetMediaError) as error:
            asset_media.get_or_create_thumbnail(*self.roots, "asset_a")
        self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(asset_media.cleanup_thumbnail_cache(*self.roots, grace_seconds=0)["scanned"], 0)
        self.assertEqual(list(protected.iterdir()), [sentinel])

    def test_resource_limits_parse_before_service_creation(self):
        self.assertEqual(asset_media.thumbnail_limits({}), (None, 256))
        self.assertEqual(asset_media.thumbnail_limits(
            {"MEDIAGENT_RESOURCE_MODE": "LOW", "MEDIAGENT_THUMBNAIL_CACHE_MIB": "0"}
        ), (True, 0))
        self.assertEqual(asset_media.thumbnail_limits({"MEDIAGENT_RESOURCE_MODE": "standard"}), (False, 256))
        for env in ({"MEDIAGENT_RESOURCE_MODE": "unknown"}, {"MEDIAGENT_THUMBNAIL_CACHE_MIB": "-1"},
                    {"MEDIAGENT_THUMBNAIL_CACHE_MIB": "oops"}):
            with self.assertRaisesRegex(ValueError, "MEDIAGENT_"):
                asset_media.thumbnail_limits(env)

    def test_low_power_shares_one_decoder_across_image_comic_and_video(self) -> None:
        async def exercise(cpu_count, override, shared):
            with patch.object(os, "cpu_count", return_value=cpu_count):
                service = asset_media.ThumbnailService(*self.roots, low_power=override)
            async with service._videos:
                self.assertTrue(service._videos.locked())
                self.assertEqual(service._images.locked(), shared)
            await service.close()

        for cores, mode, shared in [(2, None, True), (8, None, False), (2, False, False), (8, True, True)]:
            with self.subTest(cores=cores, low_power=mode):
                asyncio.run(exercise(cores, mode, shared))

    @unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server dependencies are not installed")
    def test_cache_admission_counts_grace_files_once_and_bounds_concurrent_writes(self) -> None:
        original = self.seed()
        self.seed("asset_b")
        data = thumbnails.render(original, "image", original.stat().st_size)
        cache = self.data / "thumbnails"
        cache.mkdir()
        recent = cache / "asset_recent_0123456789abcdef.webp"
        recent.write_bytes(bytes(1024 * 1024 - len(data)))
        unrelated = cache / "notes.txt"
        unrelated.write_bytes(b"private")

        async def exercise():
            service = asset_media.ThumbnailService(*self.roots, low_power=False, cache_mib=1)
            with patch.object(asset_media, "cleanup_thumbnail_cache", wraps=asset_media.cleanup_thumbnail_cache) as sweep:
                service.start()
                await service._cleanup
                first, second = await asyncio.gather(service.response("asset_a"), service.response("asset_b"))
                self.assertEqual(first.body, data)
                self.assertEqual(second.body, data)
                files = list(cache.glob("*_v2_*.webp"))
                self.assertEqual(len(files), 1)
                self.assertEqual(files[0].stat().st_size + recent.stat().st_size, 1024 * 1024)
                cached_key = files[0].name.split("_v2_")[0]
                with patch.object(thumbnails, "render", side_effect=AssertionError("cache miss")):
                    hit = await service.response(cached_key, if_none_match=first.headers["etag"])
                    self.assertEqual(hit.status_code, 304)
                self.assertEqual(sweep.call_count, 1)
                await service.close()

        asyncio.run(exercise())
        self.assertEqual(unrelated.read_bytes(), b"private")

    @unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server dependencies are not installed")
    def test_pressure_sweep_respects_grace_and_never_removes_unrelated_files(self) -> None:
        self.seed()
        self.seed("asset_b")
        old, _ = asset_media.get_or_create_thumbnail(*self.roots, "asset_a")
        recent, _ = asset_media.get_or_create_thumbnail(*self.roots, "asset_b")
        unrelated = old.parent / "my_vacation.webp"
        unrelated.write_bytes(b"personal")
        timestamp = time.time() - 120
        for path in (old, unrelated):
            os.utime(path, (timestamp, timestamp))

        async def exercise():
            service = asset_media.ThumbnailService(*self.roots, cache_mib=0)
            service.start()
            await service._cleanup
            self.assertFalse(old.exists())
            self.assertTrue(recent.exists())
            self.assertEqual(unrelated.read_bytes(), b"personal")
            response = await service.response("asset_a")
            self.assertTrue(thumbnails.valid(response.body))
            self.assertFalse(old.exists())
            await service.close()

        asyncio.run(exercise())

    @unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server dependencies are not installed")
    def test_cache_write_failure_does_not_drop_response_or_spend_budget(self) -> None:
        original = self.seed()
        data = thumbnails.render(original, "image", original.stat().st_size)
        cache = self.data / "thumbnails"
        cache.mkdir()
        (cache / "asset_recent_0123456789abcdef.webp").write_bytes(bytes(1024 * 1024 - len(data)))

        async def exercise():
            service = asset_media.ThumbnailService(*self.roots, cache_mib=1)
            service.start()
            await service._cleanup
            with patch.object(asset_media, "_atomic_write_bytes", side_effect=OSError("full disk")):
                first = await service.response("asset_a")
            self.assertTrue(thumbnails.valid(first.body))
            second = await service.response("asset_a")
            self.assertEqual(first.body, second.body)
            self.assertEqual(len(list(cache.glob("*_v2_*.webp"))), 1)
            await service.close()

        asyncio.run(exercise())

    @unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server dependencies are not installed")
    def test_background_sweep_neither_blocks_responses_nor_allows_unaccounted_writes(self) -> None:
        self.seed()
        resume = threading.Event()
        cleanup = asset_media.cleanup_thumbnail_cache

        def delayed(*args, **kwargs):
            self.assertTrue(resume.wait(5))
            return cleanup(*args, **kwargs)

        async def exercise():
            service = asset_media.ThumbnailService(*self.roots)
            with patch.object(asset_media, "cleanup_thumbnail_cache", side_effect=delayed):
                service.start()
                try:
                    response = await asyncio.wait_for(service.response("asset_a"), 4)
                    self.assertTrue(thumbnails.valid(response.body))
                    self.assertFalse((self.data / "thumbnails").exists())
                finally:
                    resume.set()
                await service._cleanup
            await service.response("asset_a")
            self.assertEqual(len(list((self.data / "thumbnails").iterdir())), 1)
            await service.close()

        asyncio.run(exercise())

    @unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server dependencies are not installed")
    def test_shared_request_survives_aborted_waiter_and_honors_lifecycle_before_304(self) -> None:
        self.seed()
        started = threading.Event()
        resume = threading.Event()
        original = thumbnails.render

        def blocking(*args):
            started.set()
            self.assertTrue(resume.wait(5))
            return original(*args)

        async def exercise():
            service = asset_media.ThumbnailService(*self.roots)
            with patch.object(thumbnails, "render", side_effect=blocking) as render:
                first = asyncio.create_task(service.response("asset_a"))
                try:
                    self.assertTrue(await asyncio.to_thread(started.wait, 5))
                    second = asyncio.create_task(service.response("asset_a"))
                    first.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await first
                finally:
                    resume.set()
                body = await second
                self.assertEqual(render.call_count, 1)
                self.assertEqual(body.status_code, 200)
                self.assertEqual(body.headers["cache-control"], "private, no-cache")
                etag = body.headers["etag"]
                same = await service.response("asset_a", if_none_match="W/" + etag)
                self.assertEqual(same.status_code, 304)
                self.assertEqual(same.body, b"")
                with db.connect(self.db) as conn:
                    conn.execute("UPDATE assets SET state = 'removed'")
                with self.assertRaises(asset_media.AssetMediaError) as error:
                    await service.response("asset_a", if_none_match=etag)
                self.assertEqual(error.exception.status_code, 404)
                await service.close()
        asyncio.run(exercise())

    @unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server dependencies are not installed")
    def test_concurrent_decoding_is_limited_and_queued_requests_are_bounded(self) -> None:
        names = ["asset_a", "asset_b", "asset_c"]
        for key in names:
            self.seed(key)
        resume = threading.Event()
        started = threading.Event()
        lock = threading.Lock()
        active = peak = 0
        original = thumbnails.render

        def blocking(*args):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
                if active == 2:
                    started.set()
            try:
                self.assertTrue(resume.wait(5))
                return original(*args)
            finally:
                with lock:
                    active -= 1

        async def exercise():
            service = asset_media.ThumbnailService(*self.roots, low_power=False)
            with patch.object(thumbnails, "render", side_effect=blocking), patch.object(asset_media, "_MAX_PENDING", 3):
                tasks = [asyncio.create_task(service.response(key)) for key in names]
                try:
                    self.assertTrue(await asyncio.to_thread(started.wait, 5))
                    with self.assertRaises(asset_media.AssetMediaError) as error:
                        await service.response("asset_d")
                    self.assertEqual(error.exception.status_code, 503)
                finally:
                    resume.set()
                responses = await asyncio.gather(*tasks)
                self.assertEqual([r.status_code for r in responses], [200] * 3)
                self.assertEqual(peak, 2)
                await service.close()
        asyncio.run(exercise())
