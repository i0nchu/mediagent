from __future__ import annotations

import base64
import hashlib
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
                    "unit-switch",
                    "work-back",
                    "show-members",
                    "/api/health",
                    "/api/jobs",
                    "/api/subscriptions",
                    "/api/providers",
                    "/api/assets",
                    "/api/assets/batch",
                    "/api/works/query",
                    "/api/works/actions",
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

    def test_bundled_workspace_matches_script_policy_and_navigation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(db_path=root / "library.db", data_dir=root, library_dir=root / "media", enable_worker=False)
            with TestClient(app) as client:
                page = client.get("/")
                html = page.text
                script, = re.findall(r"<script>(.*?)</script>", html, re.S)
                digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
                self.assertIn(f"script-src 'sha256-{digest}'", page.headers["content-security-policy"])
                self.assertIn("font-src data:", page.headers["content-security-policy"])
                font, = re.findall(r"data:font/woff2;base64,([a-zA-Z0-9+/=]+)", html)
                self.assertEqual(base64.b64decode(font, validate=True)[:4], b"wOF2")
                marks = re.findall(r"data:image/svg\+xml;base64,([a-zA-Z0-9+/=]+)", html)
                self.assertEqual(len(marks), 2)
                self.assertEqual(marks[0], marks[1])
                self.assertIn(b"<svg ", base64.b64decode(marks[0], validate=True))
                self.assertNotIn("onerror=", html)
                markup = html.split("<script>")[0]
                identifiers = re.findall(r' id="([\w-]+)"', markup)
                self.assertEqual(len(identifiers), len(set(identifiers)))
                for target in re.findall(r'data-open="([\w-]+)"', markup):
                    self.assertIn(f'<dialog id="{target}"', markup)
                for name in ("#library", "#trash", "#queue", "#subscriptions", "#providers"):
                    self.assertIn(f'href="{name}"', markup)
                self.assertEqual(app.version, "2.0.0")

    def test_responsive_controls_share_layout_choices_and_accessible_targets(self) -> None:
        from mediagent.server.webui import render_webui_html

        html = render_webui_html()
        markup = html.split("<script>")[0].split("</style>")[-1]
        identifiers = set(re.findall(r' id="([\w-]+)"', markup))
        for target in re.findall(r'(?:aria-controls|aria-labelledby|popovertarget)="([^"]+)"', markup):
            self.assertIn(target, identifiers)
        for group in ("views", "layout"):
            buttons = markup.split(f'id="{group}"')[1].split("</div>")[0]
            self.assertEqual(re.findall(r'data-layout="(\w+)"', buttons), ["mosaic", "grid", "compact", "list"])
        for button in re.findall(r"<button[^>]*></button>", markup):
            # Confirmation and batch labels depend on the current operation.
            if 'value="ok"' not in button and 'id="batch-change"' not in button:
                self.assertRegex(button, r'aria-label="[^"]+"')
        self.assertIn("viewport-fit=cover", html)
        self.assertNotIn("user-scalable=no", html)
        self.assertNotIn("maximum-scale=", html)
        self.assertIn("prefers-reduced-motion:reduce", html)

    def test_component_bundle_keeps_form_semantics_without_native_control_chrome(self) -> None:
        from mediagent.server.webui import render_webui_html

        page = render_webui_html()
        markup, script = page.split("</style>")[-1].split("<script>")
        self.assertNotRegex(markup, r'\stitle="')
        self.assertNotRegex(script, r"<(?:audio|video)\b[^>]*\bcontrols\b")
        self.assertIn('role="tooltip"', markup)
        self.assertIn('role="switch" id="shield"', markup)
        self.assertIn('type="password" autocomplete="current-password"', markup)
        self.assertEqual(
            re.findall(r'<select\b[^>]*\bid="([\w-]+)"', markup),
            ["sort", "asset-platform-filter", "source", "interval"],
        )
        for field in ("source", "interval"):
            self.assertRegex(markup, rf'<select\b[^>]*name="{field}"')
        for label in ("播放進度", "音量"):
            self.assertRegex(script, rf'<input type="range"[^>]*aria-label="{label}"')

    def test_setup_is_atomic_and_provider_responses_do_not_include_env_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(
                db_path=root / "library.db", data_dir=root, library_dir=root / "media",
                env={"INSTAGRAM_ACCOUNT": "private-profile"}, enable_worker=False,
            )
            with TestClient(app) as client:
                before = client.get("/api/providers")
                self.assertNotIn("private-profile", before.text)
                failed = client.post("/api/setup", json={
                    "enabled_providers": [],
                    "provider_settings": {"jmcomic": {"nested": [{"api_key": "fixture"}]}},
                })
                self.assertEqual(failed.status_code, 400)
                self.assertFalse(client.get("/api/setup").json()["completed"])
                self.assertEqual(client.get("/api/providers").json(), before.json())
                self.assertEqual(client.post("/api/setup", json={"enabled_providers": ["typo"]}).status_code, 400)
                self.assertEqual(client.get("/api/providers/instagram").json()["provider"]["subscription_targets"],
                                 ["account", "favorites"])
                self.assertEqual(client.get("/api/providers/jmcomic").json()["provider"]["subscription_targets"],
                                 ["work"])
                self.assertEqual(client.post("/api/jobs", json={"urls": ["https://example.test"] * 101}).status_code, 422)
                rejected = client.post("/api/jobs", json={"urls": [
                    "https://example.test/photo.jpg", "http://example.test/other.jpg",
                ]})
                self.assertEqual(rejected.status_code, 400)
                self.assertEqual(rejected.json()["detail"]["index"], 2)
                self.assertEqual(client.get("/api/jobs").json()["jobs"], [])



if __name__ == "__main__":
    unittest.main()
