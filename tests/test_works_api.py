"""Offline, end-to-end management scope and media authorization."""
import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote
from zipfile import ZipFile

from mediagent.core import db, library_content
from tests import test_asset_identity

SERVER = importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx")
if SERVER:
    from fastapi.testclient import TestClient

    from mediagent.server.app import create_app


@unittest.skipUnless(SERVER, "Requires server extra")
class WorksApiTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "fixture.db"
        for source, items in (("first", [b"x", b"shared"]), ("second", [b"shared", b"z"])):
            for i, data in enumerate(items):
                file = root / f"{source}-{i}.jpg"
                file.write_bytes(data)
                test_asset_identity.AssetIdentityTests()._adopt(
                    self.path, file, platform="test", remote_id=source, file_key=str(i), relative_path=file.name,
                )
        app = create_app(db_path=self.path, data_dir=root / "data", library_dir=root,
                         env={"MEDIAGENT_API_TOKEN": "sample"}, cwd=root, enable_worker=False)
        self.client = self.enterContext(TestClient(app))
        self.client.headers["X-API-Key"] = "sample"

    def query(self, **kwargs):
        response = self.client.post("/api/works/query", json=kwargs)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_scoped_preview_detach_and_undo(self):
        page = self.query()
        self.assertEqual(page["total"], 2)
        members = self.query(view="members")["assets"]
        self.assertEqual(len(members), 4)
        shared = [m for m in members if self.client.get(m["media_url"]).content == b"shared"]
        self.assertEqual(len(shared), 2)
        self.assertEqual(sorted(m["references"] for m in members), [1, 1, 2, 2])
        a, b = shared
        self.assertEqual(a["entry_id"], b["entry_id"])
        url = a["media_url"]
        self.assertEqual(self.client.get(url.replace(a["work_id"], b["work_id"])).status_code, 404)
        self.assertEqual(self.client.get(url, headers={"range": "bytes=2-3"}).content, b"ar")
        command = {
            "operation_id": "scoped", "action": "remove",
            "targets": [{"work_id": a["work_id"], "expected_revision": a["revision"],
                         "scope": "members", "member_ids": [a["member_id"]]}],
        }
        route = "/api/works/actions"
        preview = self.client.post(route, json={**command, "dry_run": True}).json()
        self.assertEqual((preview["paths_moved"], preview["shared_entries"]), (0, 1))
        self.assertEqual(self.client.get(url).content, b"shared")
        result = self.client.post(route, json=command)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.client.post(route, json=command).json(), result.json())
        self.assertNotIn("local_path", result.text)
        self.assertEqual(self.client.post(route, json={**command, "operation_id": "stale"}).status_code, 409)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(a["thumbnail_url"]).status_code, 404)
        self.assertEqual(self.client.get(b["media_url"]).content, b"shared")
        self.assertEqual(self.query(view="members", state="removed")["total"], 1)
        survivor = next(m for m in self.query(view="members")["assets"] if m["member_id"] == b["member_id"])
        self.assertEqual(survivor["references"], 2)
        undo = self.client.post(route, json={"operation_id": "undo", "action": "undo", "undo_id": "scoped"})
        self.assertEqual(undo.status_code, 200, undo.text)
        self.assertEqual(self.client.get(url).content, b"shared")

    def test_private_compression_and_identity(self):
        route = "/api/works/query"
        compressed = self.client.post(route, json={"view": "members"}, headers={"accept-encoding": "gzip"})
        raw = self.client.post(route, json={"view": "members"}, headers={"accept-encoding": "gzip;q=0"})
        self.assertEqual(compressed.headers.get("content-encoding"), "gzip")
        self.assertIn("no-store", compressed.headers["cache-control"])
        self.assertNotIn("content-encoding", raw.headers)
        self.assertEqual(raw.json(), compressed.json())

    def rename(self, item, name, **params):
        return self.client.post(item["media_url"].removesuffix("media") + "rename", json={
            "entry_id": item["entry_id"], "expected_revision": item["revision"], "name": name, **params,
        })

    def test_preview_rename_and_download_shared_member(self):
        shared = [m for m in self.query(view="members")["assets"] if self.client.get(m["media_url"]).content == b"shared"]
        a, b = shared
        name = "兩張共用.jpg"
        preview = self.rename(a, name, dry_run=True)
        self.assertEqual(preview.json(), {"references": 2, "filename": name})
        self.assertFalse((self.path.parent / name).exists())
        for params in ({}, {"expected_references": 1}):
            self.assertEqual(self.rename(a, name, **params).json()["detail"]["code"], "references_conflict")
        self.assertFalse((self.path.parent / name).exists())
        result = self.rename(a, name, expected_references=2)
        self.assertEqual(result.json(), {
            "references": 2, "filename": name, "revision": a["revision"]+1,
            "revisions": {m["work_id"]: m["revision"]+1 for m in shared},
        })
        self.assertEqual((self.path.parent / name).read_bytes(), b"shared")
        changed = self.query(view="members", query="兩張共用")["assets"]
        self.assertEqual({m["member_id"] for m in changed}, {a["member_id"], b["member_id"]})
        for item in changed:
            old = a if item["member_id"] == a["member_id"] else b
            self.assertEqual(item["revision"], old["revision"]+1)
            self.assertEqual(item["filename"], name)
            response = self.client.get(item["media_url"] + "?download=1")
            self.assertEqual(response.content, b"shared")
            self.assertEqual(response.headers["Content-Disposition"], "attachment; filename*=UTF-8''" + quote(name))
        self.assertEqual(self.rename(b, "stale.jpg", expected_references=2).json()["detail"]["code"], "revision_conflict")

    def test_rename_scope_filename_conflicts_and_authorization(self):
        a, b = [m for m in self.query(view="members")["assets"] if self.client.get(m["media_url"]).content != b"shared"]
        name = "valid.jpg"
        for bad in ("../bad.jpg", r"..\bad.jpg", "C:bad.jpg", ".hidden.jpg", "abc.exe", "abc", "NUL.jpg",
                    "file\u202e.jpg", "bad\n.jpg", "界"*90 + ".jpg"):
            with self.subTest(bad=bad):
                response = self.rename(a, bad, dry_run=True)
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(response.json(), {"detail": {"code": "invalid_filename"}})
        self.assertEqual(self.rename(a, b["filename"], dry_run=True).json()["detail"]["code"], "filename_conflict")
        self.assertEqual(self.rename(a, name, dry_run=True, entry_id=b["entry_id"]).status_code, 409)
        foreign = {**a, "media_url": a["media_url"].replace(a["work_id"], b["work_id"])}
        self.assertEqual(self.rename(foreign, name, expected_references=1).status_code, 404)
        with db.connect(self.path) as con:
            con.execute("UPDATE works SET review=1 WHERE id=?", (a["work_id"],))
        self.assertEqual(self.rename(a, name, dry_run=True).json()["detail"]["code"], "needs_review")
        self.client.headers.pop("X-API-Key")
        self.assertEqual(self.rename(a, name, expected_references=1).status_code, 401)
        self.assertFalse((self.path.parent / name).exists())

    def test_rename_revalidates_after_hash_and_cannot_overwrite_late_arrivals(self):
        item = next(m for m in self.query(view="members")["assets"] if self.client.get(m["media_url"]).content == b"x")
        target = self.path.parent / "later.jpg"
        source = self.path.parent / "first-0.jpg"
        self.assertRegex(item["filename"], r"^photo-[0-9a-f]{6}\.jpg$")
        original = library_content._rename_exclusive

        def occupy(src, dest):
            dest.write_bytes(b"outside")
            original(src, dest)

        with patch.object(library_content, "_rename_exclusive", side_effect=occupy):
            result = self.rename(item, target.name, expected_references=1)
        self.assertEqual(result.json(), {"detail": {"code": "filename_conflict"}})
        self.assertEqual(target.read_bytes(), b"outside")
        self.assertEqual(source.read_bytes(), b"x")
        check = library_content._require_safe_regular_content

        def replace_after_hash(*args):
            check(*args)
            source.write_bytes(b"changed by another process")

        with patch.object(library_content, "_require_safe_regular_content", side_effect=replace_after_hash):
            result = self.rename(item, "else.jpg", expected_references=1)
        self.assertEqual(result.json(), {"detail": {"code": "content_unavailable"}})
        self.assertEqual(source.read_bytes(), b"changed by another process")
        source.write_bytes(b"x")

        def race(*args):
            check(*args)
            with db.connect(self.path) as con:
                con.execute("UPDATE works SET revision=revision+1 WHERE id=?", (item["work_id"],))

        with patch.object(library_content, "_require_safe_regular_content", side_effect=race):
            result = self.rename(item, "else.jpg", expected_references=1)
        self.assertEqual(result.json(), {"detail": {"code": "revision_conflict"}})
        self.assertEqual(source.read_bytes(), b"x")

    def test_rename_preserves_imported_suffix_and_pending_guards(self):
        root = self.path.parent
        source = root / "managed.jpg"
        source.write_bytes(b"local")
        test_asset_identity.AssetIdentityTests()._adopt(
            self.path, source, platform="local", remote_id="local-name", relative_path=source.name,
        )
        with db.connect(self.path) as con:
            con.execute("""UPDATE media_items SET metadata_json='{"local":{"original_name":"Original.JPEG"}}'
                           WHERE remote_id='local-name'""")
        item = self.query(view="members", query="original.jpeg")["assets"][0]
        self.assertEqual(self.rename(item, "New.v2.jpg", dry_run=True).status_code, 400)
        name = "New.v2.JPEG"
        result = self.rename(item, name, expected_references=1)
        self.assertEqual(result.json()["filename"], name)
        self.assertEqual((root / "New.v2.jpg").read_bytes(), b"local")
        renamed = self.query(view="members", query=name)["assets"][0]
        self.assertEqual(renamed["filename"], name)
        download = self.client.get(renamed["media_url"] + "?download=1")
        self.assertEqual(download.headers["Content-Disposition"], "attachment; filename*=UTF-8''New.v2.JPEG")
        with db.connect(self.path) as con:
            con.execute("""INSERT INTO library_operations(id,operation_type,library_entry_id,state,created_at)
                         VALUES('pending','remove',?,'planned','now')""", (item["entry_id"],))
        result = self.rename(renamed, "Again.JPEG", expected_references=1)
        self.assertEqual(result.json(), {"detail": {"code": "operation_pending"}})
        self.assertTrue((root / "New.v2.jpg").exists())

    def test_rename_whole_comic_archive_never_accepts_raw_page(self):
        root = self.path.parent
        archive = root / "book.cbz"
        with ZipFile(archive, "w") as comic:
            comic.writestr("ComicInfo.xml", "<ComicInfo><Title>Original</Title></ComicInfo>")
            comic.writestr("01.jpg", b"page")
        page = root / "01.jpg"
        page.write_bytes(b"page")
        for path, mime in ((page, "image/jpeg"), (archive, "application/vnd.comicbook+zip")):
            test_asset_identity.AssetIdentityTests()._adopt(
                self.path, path, platform="jmcomic", remote_id="photo:book", file_key=path.name,
                mime_type=mime, relative_path=path.name,
            )
        book, = self.query(view="members", media_type="comic")["assets"]
        self.assertRegex(book["filename"], r"^comic-[0-9a-f]{6}\.cbz$")
        self.assertEqual(book["mode"], "whole")
        with db.connect(self.path) as con:
            page_id = con.execute("SELECT id FROM library_entries WHERE local_path=?", (str(page),)).fetchone()[0]
        name = "改名.cbz"
        refused = self.rename(book, name, expected_references=1, entry_id=page_id)
        self.assertEqual(refused.json(), {"detail": {"code": "scope_conflict"}})
        result = self.rename(book, name, expected_references=1)
        self.assertEqual(result.status_code, 200, result.text)
        with ZipFile(root / name) as comic:
            self.assertIn("<Title>改名</Title>", comic.read("ComicInfo.xml").decode())
        self.assertEqual(page.read_bytes(), b"page")

    def test_auth_cursor_and_no_query_in_errors(self):
        page = self.query(limit=1)
        self.assertTrue(page["next_cursor"])
        self.assertEqual(len(self.query(cursor=page["next_cursor"], limit=1)["assets"]), 1)
        private = "personal search phrase"
        r = self.client.post("/api/works/query", json={"query": private, "cursor": page["next_cursor"]})
        self.assertEqual(r.status_code, 409)
        self.assertNotIn(private, r.text)
        self.assertEqual(self.client.post("/api/works/query", json={"limit": 201}).status_code, 422)
        self.assertEqual(self.client.post("/api/works/actions", json={"action": "remove"}).status_code, 422)
        self.client.headers.pop("X-API-Key")
        for route in ("/api/works/query", "/api/works/actions"):
            self.assertEqual(self.client.post(route, json={}).status_code, 401)
        self.assertEqual(self.client.get(page["assets"][0]["media_url"]).status_code, 401)
