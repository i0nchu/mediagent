"""Offline, end-to-end management scope and media authorization."""
import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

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
