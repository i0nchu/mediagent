"""Offline HTTP contracts at the WebUI boundary."""

from __future__ import annotations

import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.benchmark_catalog import seed

HAS_SERVER = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
if HAS_SERVER:
    from fastapi.testclient import TestClient

    from mediagent.server import protocol
    from mediagent.server.app import create_app


@unittest.skipUnless(HAS_SERVER, "optional HTTP dependencies are not installed")
class ProtocolTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "catalog.db"
        seed(path, 20)
        app = create_app(
            db_path=path, data_dir=root, library_dir=root / "library",
            env={"MEDIAGENT_API_TOKEN": "fixture"}, enable_worker=False, cwd=root,
        )
        self.client = self.enterContext(TestClient(app))
        self.client.headers["X-API-Key"] = "fixture"

    def test_get_revalidation_is_private_compression_aware_and_conditional(self):
        for url in ("/", "/api/assets"):
            with self.subTest(url=url):
                compressed = self.client.get(url, headers={"Accept-Encoding": "gzip"})
                self.assertEqual(compressed.headers["content-encoding"], "gzip")
                self.assertLess(int(compressed.headers["content-length"]), len(compressed.content))
                self.assertIn("Accept-Encoding", compressed.headers["vary"])
                self.assertIn("private", compressed.headers["cache-control"])
                etag = compressed.headers["etag"]
                plain = self.client.get(url, headers={"Accept-Encoding": "br, gzip;q=0"})
                self.assertNotIn("content-encoding", plain.headers)
                self.assertEqual(plain.headers["etag"], etag)
                self.assertEqual(plain.content, compressed.content)
                headers = {"If-None-Match": '"other", ' + etag}
                cached = self.client.get(url, headers=headers)
                self.assertEqual(cached.status_code, 304)
                self.assertEqual(cached.content, b"")
                self.assertEqual(cached.headers["etag"], etag)
                if url == "/":
                    self.assertIn("sha256-", cached.headers["Content-Security-Policy"])
                else:
                    self.assertIn("no-store", cached.headers["cache-control"])
                    self.assertIn("Cookie", cached.headers["vary"])
                    self.assertEqual(self.client.get(url, headers={**headers, "X-API-Key": "wrong"}).status_code, 401)

    def test_status_and_search_follow_external_commits_and_favorites(self):
        status = self.client.get("/api/status")
        self.assertEqual(set(status.json()), {"revision", "jobs", "worker_running", "auth_required", "works_enabled"})
        headers = {"If-None-Match": status.headers["etag"]}
        self.assertEqual(self.client.get("/api/status", headers=headers).status_code, 304)
        self.assertEqual(self.client.get("/api/status", headers={**headers, "X-API-Key": ""}).status_code, 401)
        url = "/api/assets"
        args = {"query": "owner_2", "limit": 3}
        old = self.client.get(url, params=args)
        search = self.client.post(url + "/search", json=args, headers={"If-None-Match": old.headers["etag"]})
        self.assertTrue(search.json()["assets"])
        self.assertEqual(search.json(), old.json())
        self.assertNotIn("owner_2", str(search.request.url))
        target = old.json()["assets"][0]["asset_id"]
        result = self.client.patch(f"{url}/{target}/tags", json={"add": ["收藏"]}).json()
        self.assertEqual(set(result["metadata"]), {"tags"})
        self.assertIn("收藏", result["metadata"]["tags"])
        self.assertNotIn("local_path", str(result))
        self.assertEqual(self.client.get("/api/status", headers=headers).status_code, 200)
        refreshed = self.client.get(url, params=args, headers={"If-None-Match": old.headers["etag"]})
        self.assertEqual(refreshed.status_code, 200)
        self.assertNotEqual(refreshed.headers["etag"], old.headers["etag"])
        favorites = self.client.post(url + "/search", json={"tag": "收藏"}).json()
        self.assertEqual([item["asset_id"] for item in favorites["assets"]], [target])

    def test_errors_are_bounded_and_do_not_echo_values(self):
        secret = "fixture-should-never-return"
        for url, body in (("/api/auth/session", {"token": secret * 200}),
                          ("/api/assets/search", {"query": secret * 30}),
                          ("/api/jobs", {"urls": [secret] * 101})):
            response = self.client.post(url, json=body)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn(secret, response.text)
        for url in (f"/api/assets/{secret}/media", f"/api/providers/{secret}", f"/api/jobs/{secret}"):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 404)
            self.assertNotIn(secret, response.text)
        for url in ("/api/jobs", "/api/assets"):
            self.assertEqual(self.client.get(url, params={"offset": 2**64}).status_code, 422)
        oversized = self.client.post("/api/assets/search", json={"query": "a" * protocol.MAX_JSON_BYTES})
        self.assertEqual(oversized.status_code, 413)
        self.assertNotIn("aaaa", oversized.text)
        self.assertEqual(self.client.post("/api/assets/search", json={}, headers={
            "Origin": "https://wrong.invalid", "X-API-Key": "",
        }).status_code, 401)
        del self.client.headers["X-API-Key"]
        self.client.post("/api/auth/session", json={"token": "fixture"})
        self.assertEqual(self.client.post("/api/assets/search", json={}, headers={
            "Origin": "https://wrong.invalid",
        }).status_code, 403)

    def test_busy_db_returns_retryable_error(self):
        error = sqlite3.OperationalError("private path")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with patch("mediagent.server.catalog.AssetCatalog.page", side_effect=error):
            response = self.client.get("/api/assets")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["Retry-After"], "1")
        self.assertNotIn("private path", response.text)
        self.assertEqual(self.client.get("/api/assets").status_code, 200)
