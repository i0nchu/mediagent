from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from mediagent.server.app import create_app


class WebUITests(unittest.TestCase):
    def test_webui_root_serves_self_contained_dashboard(self) -> None:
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
                # Verify all required Phase 3.5 control center sections are present
                self.assertIn("Mediagent Control Center", html)
                self.assertIn("Submit Links", html)
                self.assertIn("Intake Queue", html)
                self.assertIn("Target Subscriptions", html)
                self.assertIn("Modular Providers", html)
                self.assertIn("Recent Library Items", html)
                self.assertIn("First-Run Setup Wizard", html)
                self.assertIn("/api/jobs", html)
                self.assertIn("/api/subscriptions", html)
                self.assertIn("/api/providers", html)
                self.assertIn("/api/assets", html)
                self.assertIn("/api/setup", html)
                # Offline-first: no external CDN script or stylesheet tags
                self.assertNotIn("https://cdn.", html)
                self.assertNotIn("unpkg.com", html)


if __name__ == "__main__":
    unittest.main()
