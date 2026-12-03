from __future__ import annotations

import asyncio
import base64
import importlib.util
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from mediagent.core import db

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
                client.post("/api/jobs", json={"urls": [str(sample)]})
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

            outside = root / "secret.png"
            outside.write_bytes(PNG_1X1)
            symlink_path = comic_dir / "escape.png"
            symlink_path.symlink_to(outside)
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
                self.assertEqual(cover.content, PNG_1X1)
                # Thumbnail cached inside data_dir/thumbnails, never library_dir
                self.assertTrue(list((data_dir / "thumbnails").glob("asset_comic_1_*")))

                # Symlink escape strictly rejected with 403
                self.assertEqual(client.get("/api/assets/asset_escape_1/thumbnail").status_code, 403)
                self.assertEqual(client.get("/api/assets/asset_escape_1/media").status_code, 403)


if __name__ == "__main__":
    unittest.main()
