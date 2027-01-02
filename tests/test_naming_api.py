"""Control plane for the optional local model. No real network, weights, or processes."""

from __future__ import annotations

import importlib.util
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediagent.core import auto_naming, db, naming_pack

SERVER = importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx")
if SERVER:
    from fastapi.testclient import TestClient

    from mediagent.server.app import create_app


@unittest.skipUnless(SERVER, "Requires server extra")
class NamingAPITests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "catalog.db"
        db.initialize_database(self.path)
        self.support = self.enterContext(patch.object(naming_pack, "supported", return_value=True))
        self.install = self.enterContext(patch.object(naming_pack, "install"))
        self.paths = self.enterContext(patch.object(naming_pack, "paths"))
        self.process = self.enterContext(patch.object(auto_naming, "process_one", return_value=False))

    def open(self):
        app = create_app(
            db_path=self.path, data_dir=self.root / "data", library_dir=self.root / "library",
            env={"MEDIAGENT_API_TOKEN": "testing"}, enable_worker=False,
        )
        self.client = self.enterContext(TestClient(app))
        self.client.headers["X-API-Key"] = "testing"

    def post(self, on):
        reply = self.client.post("/api/naming", json={"enabled": on})
        self.assertEqual(reply.status_code, 200)
        return reply.json()

    def wait(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = self.client.get("/api/naming").json()
            if predicate(state):
                return state
            time.sleep(.02)
        self.fail("Naming did not reach the expected state")

    def test_disabled_by_default_authenticated_and_idempotent(self):
        self.open()
        self.assertFalse(self.client.get("/api/naming").json()["enabled"])
        self.client.headers.pop("X-API-Key")
        self.assertEqual(self.client.get("/api/naming").status_code, 401)
        self.assertEqual(self.client.post("/api/naming", json={"enabled": True}).status_code, 401)
        self.client.headers["X-API-Key"] = "testing"
        self.assertEqual(self.client.post("/api/naming", json={"enabled": "true"}).status_code, 422)
        self.install.assert_not_called()
        self.paths.assert_not_called()
        self.process.assert_not_called()
        self.post(True)
        self.wait(lambda data: data["enabled"] and self.process.called)
        self.post(True)
        self.install.assert_called_once()
        self.assertEqual(self.install.call_args.args, (self.root / "data",))
        self.assertFalse(self.post(False)["enabled"])

    def test_shutdown_of_slow_install_does_not_activate_it(self):
        started, release = threading.Event(), threading.Event()

        def install(_, *, cancel):
            started.set()
            if cancel.wait(5):
                release.set()

        self.install.side_effect = install
        self.open()
        self.assertTrue(self.post(True)["installing"])
        self.assertTrue(started.wait(3))
        self.assertTrue(self.post(True)["installing"])
        self.assertFalse(self.post(False)["enabled"])
        self.assertTrue(release.wait(3))
        self.install.assert_called_once()
        self.assertFalse(self.client.get("/api/naming").json()["enabled"])
        self.paths.assert_not_called()
        self.process.assert_not_called()

    def test_failed_install_does_not_enable_or_leak_and_can_retry(self):
        self.install.side_effect = RuntimeError("private-location?secret=private-token")
        self.open()
        self.post(True)
        state = self.wait(lambda data: data["error"])
        self.assertEqual(state["error"], "pack_unavailable")
        self.assertFalse(state["enabled"])
        self.assertNotIn("private", str(state))
        self.process.assert_not_called()
        self.install.side_effect = None
        self.post(True)
        self.wait(lambda data: data["enabled"])

    def test_startup_reuses_local_pack_and_never_downloads_even_on_failure(self):
        auto_naming.configure(self.path, True)
        self.paths.side_effect = FileNotFoundError
        self.open()
        self.wait(lambda data: data["error"] == "pack_unavailable")
        self.install.assert_not_called()
        self.process.assert_not_called()
        self.assertFalse(self.post(False)["enabled"])

    def test_enabled_startup_consumes_queue_offline(self):
        auto_naming.configure(self.path, True)
        self.open()
        self.wait(lambda data: data["enabled"] and self.process.called)
        self.install.assert_not_called()
        self.paths.assert_called_once()
        self.process.assert_called_once_with(self.path, self.root / "data", self.root / "library")

    def test_unsupported_platform_can_still_disable(self):
        self.support.return_value = False
        self.open()
        self.assertFalse(self.post(True)["enabled"])
        self.assertFalse(self.post(False)["enabled"])
        self.install.assert_not_called()
