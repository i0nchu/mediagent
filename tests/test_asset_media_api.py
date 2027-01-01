from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image

from mediagent.core import db, intake_jobs
from tests.fs_helpers import link_file

HAS_SERVER_TEST_DEPS = bool(
    importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx")
)
if HAS_SERVER_TEST_DEPS:
    from fastapi.testclient import TestClient

    from mediagent.server.app import create_app

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


def _seed_custom_asset(
    db_path: Path,
    *,
    asset_id: str,
    media_type: str,
    file_path: Path,
    library_dir: Path,
    platform: str = "jmcomic",
    mime_type: str = "application/vnd.comicbook+zip",
    role: str = "comic_archive",
) -> None:
    now = datetime.now(UTC).isoformat()
    try:
        rel = str(file_path.relative_to(library_dir))
    except ValueError:
        rel = file_path.name
    entry_id = f"entry_{asset_id}"
    blob_id = f"blob_{asset_id}"
    size = file_path.stat().st_size if file_path.exists() else 0
    with db.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO content_blobs (id, checksum, size_bytes, mime_type, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (blob_id, f"sha256:{asset_id}", size, mime_type, now, now),
        )
        conn.execute(
            """
            INSERT INTO library_entries (
                id, content_blob_id, presentation_key, library_relative_path, local_path,
                display_name_override, state, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (entry_id, blob_id, f"custom:{asset_id}", rel, str(file_path), file_path.name, now, now),
        )
        conn.execute(
            """
            INSERT INTO assets (
                id, media_type, state, metadata_json, primary_library_entry_id,
                created_at, updated_at
            ) VALUES (?, ?, 'active', '{"tags": []}', ?, ?, ?)
            """,
            (asset_id, media_type, entry_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO asset_representations (
                asset_id, library_entry_id, representation_role, active, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, 1, ?, ?)
            """,
            (asset_id, entry_id, role, now, now),
        )
        cur = conn.execute(
            """
            INSERT INTO media_items (
                platform, remote_id, source_url, media_type, status, author_name,
                metadata_json, created_at, updated_at
            ) VALUES (?, ?, 'https://example.test/item', ?, 'downloaded', 'demo_author', '{}', ?, ?)
            """,
            (platform, asset_id, mime_type, now, now),
        )
        conn.execute(
            """
            INSERT INTO asset_sources (asset_id, media_item_id, source_role, first_seen_at, last_seen_at)
            VALUES (?, ?, 'source', ?, ?)
            """,
            (asset_id, cur.lastrowid, now, now),
        )


@unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server/httpx dependencies are not installed")
class AssetMediaApiTests(unittest.TestCase):
    def test_image_preview_range_tags_and_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "sunset.png"
            sample.write_bytes(PNG_1X1)
            data_dir = root / "data"
            library_dir = root / "library"
            db_path = data_dir / "mediagent.sqlite3"
            app = create_app(
                db_path=db_path,
                data_dir=data_dir,
                library_dir=library_dir,
                cwd=root,
                env={},
                enable_worker=False,
            )
            with TestClient(app) as client:
                rejected = client.post("/api/jobs", json={"urls": [str(sample)]})
                self.assertEqual(rejected.status_code, 400)
                intake_jobs.enqueue_job(db_path, str(sample))
                self.assertTrue(asyncio.run(app.state.worker.run_once()))

                listed = client.get("/api/assets?media_type=image").json()
                self.assertEqual(listed["total"], 1)
                asset = listed["assets"][0]
                asset_id = asset["asset_id"]
                self.assertEqual(asset["media_type"], "image")
                self.assertTrue(asset["has_thumbnail"])

                thumb = client.get(f"/api/assets/{asset_id}/thumbnail")
                self.assertEqual(thumb.status_code, 200)
                self.assertTrue(thumb.headers["content-type"].startswith("image/"))

                partial = client.get(
                    f"/api/assets/{asset_id}/media",
                    headers={"Range": "bytes=0-15"},
                )
                self.assertEqual(partial.status_code, 206)
                self.assertEqual(len(partial.content), 16)
                self.assertTrue(partial.headers["content-range"].startswith("bytes 0-15/"))

                tagged = client.patch(f"/api/assets/{asset_id}/tags", json={"add": ["favorite", "sky"]})
                self.assertEqual(tagged.status_code, 200)
                by_tag = client.get("/api/assets?tag=favorite").json()
                self.assertEqual(by_tag["total"], 1)

                batch_rm = client.post(
                    "/api/assets/batch",
                    json={"action": "remove", "asset_ids": [asset_id], "reason": "batch_clean"},
                )
                self.assertEqual(batch_rm.status_code, 200)
                self.assertEqual(batch_rm.json()["succeeded"], [asset_id])

                # Removed asset refuses thumbnail generation
                self.assertEqual(client.get(f"/api/assets/{asset_id}/thumbnail").status_code, 404)
                removed_list = client.get("/api/assets?state=removed").json()
                self.assertEqual(removed_list["total"], 1)

    def test_comic_cbz_cover_thumbnail_and_symlink_escape_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            library_dir = root / "library"
            db_path = data_dir / "mediagent.sqlite3"
            app = create_app(
                db_path=db_path,
                data_dir=data_dir,
                library_dir=library_dir,
                cwd=root,
                env={},
                enable_worker=False,
            )

            comic_dir = library_dir / "comics"
            comic_dir.mkdir(parents=True, exist_ok=True)
            cbz_path = comic_dir / "volume_01.cbz"
            with zipfile.ZipFile(cbz_path, "w") as zf:
                zf.writestr("001_cover.png", PNG_1X1)
                zf.writestr("002_page.png", PNG_1X1)

            _seed_custom_asset(
                db_path,
                asset_id="asset_comic_1",
                media_type="comic",
                file_path=cbz_path,
                library_dir=library_dir,
                platform="jmcomic",
            )

            outside = root / "private" / "secret.png"
            outside.parent.mkdir()
            outside.write_bytes(PNG_1X1)
            symlink_path = comic_dir / "escape" / outside.name
            link_file(symlink_path, outside)
            _seed_custom_asset(
                db_path,
                asset_id="asset_escape_1",
                media_type="image",
                file_path=symlink_path,
                library_dir=library_dir,
                platform="local",
                mime_type="image/png",
                role="primary",
            )

            with TestClient(app) as client:
                comics = client.get("/api/assets?media_type=comic").json()
                self.assertEqual(comics["total"], 1)
                self.assertEqual(comics["assets"][0]["preview_kind"], "comic")

                cover = client.get("/api/assets/asset_comic_1/thumbnail")
                self.assertEqual(cover.status_code, 200)
                self.assertEqual(cover.headers["content-type"], "image/webp")
                self.assertNotEqual(cover.content, PNG_1X1)
                with Image.open(io.BytesIO(cover.content)) as thumbnail:
                    self.assertEqual(thumbnail.size, (1, 1))
                    thumbnail.load()
                # Thumbnail cached inside data_dir/thumbnails, never library_dir
                self.assertTrue(list((data_dir / "thumbnails").glob("asset_comic_1_*")))

                # Symlink escape strictly rejected with 403
                self.assertEqual(client.get("/api/assets/asset_escape_1/thumbnail").status_code, 403)
                self.assertEqual(client.get("/api/assets/asset_escape_1/media").status_code, 403)

    def test_multifile_asset_expands_entries_and_relative_path_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            library_dir = root / "library"
            db_path = data_dir / "mediagent.sqlite3"
            app = create_app(
                db_path=db_path,
                data_dir=data_dir,
                library_dir=library_dir,
                cwd=root,
                env={},
                enable_worker=False,
            )

            ig_dir = library_dir / "instagram"
            ig_dir.mkdir(parents=True, exist_ok=True)
            img_a = ig_dir / "carousel_01.png"
            img_b = ig_dir / "carousel_02.png"
            vid_c = ig_dir / "carousel_03.mp4"
            img_a.write_bytes(PNG_1X1)
            img_b.write_bytes(PNG_1X1 + b"\x00")
            vid_c.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")

            now = datetime.now(UTC).isoformat()
            with db.connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO assets (id, media_type, state, metadata_json, primary_library_entry_id, created_at, updated_at)
                    VALUES ('asset_ig_multi', 'image', 'active', '{"tags": ["ig"]}', 'entry_ig_1', ?, ?)
                    """,
                    (now, now),
                )
                cur = conn.execute(
                    """
                    INSERT INTO media_items (platform, remote_id, source_url, media_type, status, author_name, metadata_json, created_at, updated_at)
                    VALUES ('instagram', 'DJbyGiqSu8F', 'https://www.instagram.com/p/DJbyGiqSu8F/', 'image/png', 'downloaded', 'creator', '{}', ?, ?)
                    """,
                    (now, now),
                )
                conn.execute(
                    """
                    INSERT INTO asset_sources (asset_id, media_item_id, source_role, first_seen_at, last_seen_at)
                    VALUES ('asset_ig_multi', ?, 'source', ?, ?)
                    """,
                    (cur.lastrowid, now, now),
                )
                for idx, (eid, fpath, mime, stale_local) in enumerate(
                    (
                        ("entry_ig_1", img_a, "image/png", "/old-host/library/instagram/carousel_01.png"),
                        ("entry_ig_2", img_b, "image/png", str(img_b)),
                        ("entry_ig_3", vid_c, "video/mp4", str(vid_c)),
                    ),
                    start=1,
                ):
                    bid = f"blob_{eid}"
                    conn.execute(
                        "INSERT INTO content_blobs (id, checksum, size_bytes, mime_type, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (bid, f"sha256:{eid}", fpath.stat().st_size, mime, now, now),
                    )
                    conn.execute(
                        """
                        INSERT INTO library_entries (id, content_blob_id, presentation_key, library_relative_path, local_path, display_name_override, state, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)
                        """,
                        (eid, bid, f"instagram:DJbyGiqSu8F:{idx}", f"instagram/{fpath.name}", stale_local, fpath.name, now, now),
                    )
                    conn.execute(
                        """
                        INSERT INTO asset_representations (asset_id, library_entry_id, representation_role, active, first_seen_at, last_seen_at)
                        VALUES ('asset_ig_multi', ?, 'primary', 1, ?, ?)
                        """,
                        (eid, now, now),
                    )

            with TestClient(app) as client:
                listing = client.get("/api/assets?sort=name").json()
                self.assertEqual(listing["total"], 3)
                items = listing["assets"]
                self.assertEqual([i["filename"] for i in items], ["carousel_01.png", "carousel_02.png", "carousel_03.mp4"])
                self.assertEqual([i["media_type"] for i in items], ["image", "image", "video"])
                self.assertTrue(all(i["sibling_count"] == 3 for i in items))

                # Stale host local_path falls back safely to library_dir / library_relative_path
                r1 = client.get(items[0]["media_url"])
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1.content, PNG_1X1)
                self.assertEqual(client.get(items[0]["thumbnail_url"]).status_code, 200)

                # Second entry serves its own distinct bytes
                r2 = client.get(items[1]["media_url"])
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.content, PNG_1X1 + b"\x00")

    def test_per_entry_remove_restore_and_batch_preserve_siblings(self) -> None:
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            library_dir = root / "library"
            db_path = data_dir / "mediagent.sqlite3"
            app = create_app(
                db_path=db_path,
                data_dir=data_dir,
                library_dir=library_dir,
                cwd=root,
                env={},
                enable_worker=False,
            )

            ig_dir = library_dir / "instagram"
            ig_dir.mkdir(parents=True, exist_ok=True)
            img_1 = ig_dir / "post_01.png"
            img_2 = ig_dir / "post_02.png"
            img_3 = ig_dir / "post_03.png"
            img_1.write_bytes(PNG_1X1 + b"\x01")
            img_2.write_bytes(PNG_1X1 + b"\x02")
            img_3.write_bytes(PNG_1X1 + b"\x03")

            now = datetime.now(UTC).isoformat()
            with db.connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO assets (id, media_type, state, metadata_json, primary_library_entry_id, created_at, updated_at)
                    VALUES ('asset_multi_rm', 'image', 'active', '{"tags": ["ig"]}', 'entry_rm_1', ?, ?)
                    """,
                    (now, now),
                )
                cur = conn.execute(
                    """
                    INSERT INTO media_items (platform, remote_id, source_url, media_type, status, author_name, metadata_json, created_at, updated_at)
                    VALUES ('instagram', 'POST123', 'https://www.instagram.com/p/POST123/', 'image/png', 'downloaded', 'creator', '{}', ?, ?)
                    """,
                    (now, now),
                )
                conn.execute(
                    """
                    INSERT INTO asset_sources (asset_id, media_item_id, source_role, first_seen_at, last_seen_at)
                    VALUES ('asset_multi_rm', ?, 'source', ?, ?)
                    """,
                    (cur.lastrowid, now, now),
                )
                for idx, (eid, fpath) in enumerate(
                    (("entry_rm_1", img_1), ("entry_rm_2", img_2), ("entry_rm_3", img_3)),
                    start=1,
                ):
                    digest = f"sha256:{hashlib.sha256(fpath.read_bytes()).hexdigest()}"
                    bid = f"blob_{eid}"
                    conn.execute(
                        "INSERT INTO content_blobs (id, checksum, size_bytes, mime_type, created_at, updated_at) VALUES (?, ?, ?, 'image/png', ?, ?)",
                        (bid, digest, fpath.stat().st_size, now, now),
                    )
                    conn.execute(
                        """
                        INSERT INTO library_entries (id, content_blob_id, presentation_key, library_relative_path, local_path, display_name_override, state, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)
                        """,
                        (eid, bid, f"instagram:POST123:{idx}", f"instagram/{fpath.name}", str(fpath), fpath.name, now, now),
                    )
                    conn.execute(
                        """
                        INSERT INTO asset_representations (asset_id, library_entry_id, representation_role, active, first_seen_at, last_seen_at)
                        VALUES ('asset_multi_rm', ?, 'primary', 1, ?, ?)
                        """,
                        (eid, now, now),
                    )

            with TestClient(app) as client:
                # 1. Remove only entry_rm_1; siblings entry_rm_2 and entry_rm_3 stay active
                rm = client.post(
                    "/api/assets/asset_multi_rm/remove",
                    json={"reason": "webui_remove", "entry_id": "entry_rm_1"},
                )
                self.assertEqual(rm.status_code, 200, rm.text)

                active_list = client.get("/api/assets?state=active&sort=name").json()
                self.assertEqual(active_list["total"], 2)
                self.assertEqual([i["entry_id"] for i in active_list["assets"]], ["entry_rm_2", "entry_rm_3"])

                # Removed entry refuses thumbnail/media, while sibling remains accessible
                self.assertEqual(client.get("/api/assets/asset_multi_rm/thumbnail?entry_id=entry_rm_1").status_code, 404)
                self.assertEqual(client.get("/api/assets/asset_multi_rm/media?entry_id=entry_rm_1").status_code, 404)
                self.assertEqual(client.get("/api/assets/asset_multi_rm/media?entry_id=entry_rm_2").status_code, 200)

                # Removed entry is visible in state=removed even though parent asset is still active
                removed_list = client.get("/api/assets?state=removed").json()
                self.assertEqual(removed_list["total"], 1)
                self.assertEqual(removed_list["assets"][0]["entry_id"], "entry_rm_1")
                self.assertEqual(removed_list["assets"][0]["lifecycle_state"], "removed")

                # 2. Restore only entry_rm_1
                rst = client.post(
                    "/api/assets/asset_multi_rm/restore",
                    json={"entry_id": "entry_rm_1"},
                )
                self.assertEqual(rst.status_code, 200, rst.text)
                self.assertEqual(client.get("/api/assets?state=active").json()["total"], 3)
                self.assertEqual(client.get("/api/assets?state=removed").json()["total"], 0)
                self.assertEqual(client.get("/api/assets/asset_multi_rm/media?entry_id=entry_rm_1").status_code, 200)

                # 3. Batch remove single entry_id preserves siblings
                batch = client.post(
                    "/api/assets/batch",
                    json={"action": "remove", "entry_ids": ["entry_rm_2"], "reason": "webui_batch_remove"},
                )
                self.assertEqual(batch.status_code, 200, batch.text)
                self.assertEqual(batch.json()["succeeded"], ["entry_rm_2"])
                remaining = client.get("/api/assets?state=active&sort=name").json()
                self.assertEqual([i["entry_id"] for i in remaining["assets"]], ["entry_rm_1", "entry_rm_3"])

                # 4. Reject entry_id that does not belong to asset
                bad = client.post(
                    "/api/assets/asset_multi_rm/remove",
                    json={"entry_id": "entry_nonexistent"},
                )
                self.assertEqual(bad.status_code, 404)

    def test_range_validation_thumbnail_gc_and_read_only_query_assets(self) -> None:
        import os
        import time
        from unittest.mock import patch

        from mediagent.server import asset_media

        with self.assertRaises(asset_media.AssetMediaError) as ctx:
            asset_media.parse_byte_range("bytes=abc-def", 100)
        self.assertEqual(ctx.exception.status_code, 416)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "gc_sample.png"
            sample.write_bytes(PNG_1X1)
            data_dir = root / "data"
            library_dir = root / "library"
            db_path = data_dir / "mediagent.sqlite3"
            app = create_app(
                db_path=db_path,
                data_dir=data_dir,
                library_dir=library_dir,
                cwd=root,
                env={},
                enable_worker=False,
            )
            with TestClient(app) as client:
                intake_jobs.enqueue_job(db_path, str(sample))
                asyncio.run(app.state.worker.run_once())

                listed = client.get("/api/assets").json()
                self.assertEqual(listed["total"], 1)
                asset_id = listed["assets"][0]["asset_id"]
                self.assertEqual(client.get(f"/api/assets/{asset_id}/thumbnail").status_code, 200)

            thumb_dir = data_dir / "thumbnails"
            thumb_dir.mkdir(parents=True, exist_ok=True)
            orphan_old = thumb_dir / "asset_orphan_0123456789abcdef.webp"
            orphan_old.write_bytes(b"old")
            old_ts = time.time() - 3600
            os.utime(orphan_old, (old_ts, old_ts))

            orphan_recent = thumb_dir / "asset_recent_fedcba9876543210.webp"
            orphan_recent.write_bytes(b"new")

            result = asset_media.cleanup_thumbnail_cache(db_path, library_dir, data_dir, grace_seconds=60.0)
            self.assertEqual(result["removed"], 1)
            self.assertFalse(orphan_old.exists())
            self.assertTrue(orphan_recent.exists())

            # query_assets must stay read-only and never invoke assets.backfill()
            with patch("mediagent.server.asset_media.assets.backfill", side_effect=AssertionError("must not backfill on GET")):
                res = asset_media.query_assets(db_path)
            self.assertEqual(res["total"], 1)

    def test_page_boundaries_unicode_and_partial_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            path = root / "data" / "db.sqlite3"
            app = create_app(db_path=path, data_dir=path.parent, library_dir=library, enable_worker=False)
            with TestClient(app) as client:
                for index, name in enumerate(("風景 1.png", "Straße.png", "A.png")):
                    file = library / name
                    file.write_bytes(PNG_1X1 + bytes(index))
                    _seed_custom_asset(
                        path, asset_id=f"asset_{index}", media_type="photo", file_path=file,
                        library_dir=library, platform="local", mime_type="image/png", role="primary",
                    )
                first = client.get("/api/assets?sort=name&limit=1").json()
                self.assertEqual(first["assets"][0]["filename"], "A.png")
                self.assertTrue(first["has_more"])
                last = client.get("/api/assets?sort=name&limit=2&offset=2").json()
                self.assertEqual((last["count"], last["total"], last["has_more"]), (1, 3, False))
                self.assertEqual(client.get("/api/assets?query=STRASSE").json()["total"], 1)
                self.assertEqual(client.get("/api/assets?sort=largest").json()["assets"][0]["asset_id"], "asset_2")
                empty = client.get("/api/assets?offset=9").json()
                self.assertEqual((empty["total"], empty["assets"]), (3, []))
                self.assertEqual(empty["facets"]["platforms"], ["local"])
                media = last["assets"][0]["media_url"]
                download = client.get(media + "&download=1", headers={"Range": "bytes=-3"})
                self.assertIn("filename*=UTF-8''%E9%A2%A8%E6%99%AF%201.png", download.headers["Content-Disposition"])
                self.assertEqual(download.content, PNG_1X1[-3:])
                for spec in ("bytes=-0", "bytes=0-1,4-5", "bytes=+2-4", "bytes=1000-"):
                    rejected = client.get(media, headers={"Range": spec})
                    self.assertEqual(rejected.status_code, 416)
                    self.assertEqual(rejected.headers["Content-Range"], f"bytes */{len(PNG_1X1)}")
                batch = client.post("/api/assets/batch", json={
                    "action": "tag", "asset_ids": ["asset_0", "asset_0", "missing"], "add_tags": ["夏天"],
                }).json()
                self.assertEqual(batch["succeeded"], ["asset_0"])
                self.assertEqual(batch["failed"][0]["asset_id"], "missing")
                self.assertEqual(client.get("/api/assets", params={"query": "夏天"}).json()["total"], 1)
                self.assertEqual(client.post("/api/assets/batch", json={
                    "action": "tag", "entry_ids": ["entry_asset_0"], "add_tags": ["錯誤"],
                }).status_code, 422)



if __name__ == "__main__":
    unittest.main()
