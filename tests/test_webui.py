from __future__ import annotations

import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

HAS_SERVER_TEST_DEPS = bool(
    importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx")
)
if HAS_SERVER_TEST_DEPS:
    from fastapi.testclient import TestClient

    from mediagent.server.app import create_app


@unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server/httpx dependencies are not installed")
class WebUITests(unittest.TestCase):
    def test_webui_root_serves_self_contained_clean_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(
                db_path=root / "data" / "mediagent.sqlite3",
                data_dir=root / "data",
                library_dir=root / "library",
                cwd=root,
                env={},
                enable_worker=False,
            )
            with TestClient(app) as client:
                response = client.get("/")
                self.assertEqual(response.status_code, 200)
                self.assertIn("text/html", response.headers["content-type"])
                html = response.text
                # Verify all primary navigation views and API bindings exist
                for token in (
                    "下載佇列",
                    "追蹤訂閱",
                    "媒體庫",
                    "來源模組",
                    "快速設定",
                    "asset-lightbox",
                    "asset-type-seg",
                    "asset-platform-filter",
                    "/api/health",
                    "/api/jobs",
                    "/api/subscriptions",
                    "/api/providers",
                    "/api/assets",
                    "/api/assets/batch",
                    "/api/setup",
                ):
                    self.assertIn(token, html)

                # Every placeholder stays concise (<= 10 characters)
                placeholders = re.findall(r'placeholder="([^"]*)"', html)
                self.assertTrue(placeholders)
                for text in placeholders:
                    self.assertLessEqual(len(text), 10, f"Placeholder too long: {text!r}")

                # Offline-first: zero external CDN scripts/styles
                self.assertNotIn("https://cdn.", html)
                self.assertNotIn("unpkg.com", html)


if __name__ == "__main__":
    unittest.main()
