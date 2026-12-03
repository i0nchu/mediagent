from __future__ import annotations

import asyncio
import base64
import importlib.util
import tempfile
import unittest
from pathlib import Path

from mediagent.core import db, intake_jobs
from mediagent.core.intake_policy import GIB

HAS_SERVER_TEST_DEPS = bool(
    importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx")
)
if HAS_SERVER_TEST_DEPS:
    from fastapi.testclient import TestClient

    from mediagent.server.app import create_app

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


@unittest.skipUnless(HAS_SERVER_TEST_DEPS, "optional server/httpx dependencies are not installed")
class ServerServiceTests(unittest.TestCase):
    def _make_app(self, root: Path, *, enable_worker: bool = False):
        data_dir = root / "data"
        library_dir = root / "library"
        db_path = data_dir / "mediagent.sqlite3"
        app = create_app(
            db_path=db_path,
            data_dir=data_dir,
            library_dir=library_dir,
            cwd=root,
            env={},
            enable_worker=enable_worker,
        )
        return app, db_path, data_dir, library_dir

    def test_health_and_setup_wizard_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, db_path, _data_dir, _library_dir = self._make_app(Path(tmp))
            with TestClient(app) as client:
                health = client.get("/api/health")
                self.assertEqual(health.status_code, 200)
                body = health.json()
                self.assertEqual(body["status"], "ok")
                self.assertEqual(body["schema_version"], db.SCHEMA_VERSION)
                self.assertEqual(body["download_policy"]["video_max_bytes"], 16 * GIB)
                self.assertFalse(body["setup"]["completed"])

                setup = client.post(
                    "/api/setup",
                    json={
                        "enabled_providers": ["instagram", "jmcomic", "x"],
                        "provider_settings": {"instagram": {"poll_interval_seconds": 900}},
                    },
                )
                self.assertEqual(setup.status_code, 200)
                self.assertTrue(setup.json()["setup"]["completed"])

                health2 = client.get("/api/health").json()
                self.assertTrue(health2["setup"]["completed"])

                ig = client.get("/api/providers/instagram").json()["provider"]
                self.assertTrue(ig["enabled"])
                self.assertEqual(ig["settings"]["poll_interval_seconds"], 900)
                reddit = client.get("/api/providers/reddit").json()["provider"]
                self.assertFalse(reddit["enabled"])

    def test_job_queue_worker_ingest_and_asset_tombstone_remove_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "clip.png"
            sample.write_bytes(PNG_1X1)

            app, db_path, _data_dir, _library_dir = self._make_app(root, enable_worker=False)
            with TestClient(app) as client:
                created = client.post("/api/jobs", json={"urls": [str(sample)]})
                self.assertEqual(created.status_code, 201)
                job_id = created.json()["jobs"][0]["id"]

                # Process deterministically via single-process worker
                did_work = asyncio.run(app.state.worker.run_once())
                self.assertTrue(did_work)

                job = client.get(f"/api/jobs/{job_id}").json()["job"]
                self.assertEqual(job["status"], "succeeded")
                self.assertEqual(len(job["asset_ids"]), 1)
                asset_id = job["asset_ids"][0]

                assets_resp = client.get("/api/assets").json()
                self.assertEqual(len(assets_resp["assets"]), 1)
                self.assertEqual(assets_resp["assets"][0]["asset_id"], asset_id)

                # Explicit tombstone removal via API
                removed = client.post(f"/api/assets/{asset_id}/remove", json={"reason": "webui_delete"})
                self.assertEqual(removed.status_code, 200)
                self.assertEqual(client.get("/api/assets").json()["assets"], [])

                # Restore via API
                restored = client.post(f"/api/assets/{asset_id}/restore")
                self.assertEqual(restored.status_code, 200)
                self.assertEqual(len(client.get("/api/assets").json()["assets"]), 1)

    def test_crash_recovery_retry_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app, db_path, _data_dir, _library_dir = self._make_app(root, enable_worker=False)
            job = intake_jobs.enqueue_job(db_path, "https://example.invalid/video.mp4", max_attempts=1)
            claimed = intake_jobs.claim_next_due_job(db_path)
            self.assertEqual(claimed["status"], "running")

            # Simulate restart reclaiming stale running job
            recovered = intake_jobs.reclaim_stale_running_jobs(db_path)
            self.assertEqual(recovered, 1)
            self.assertEqual(intake_jobs.get_job(db_path, job["id"])["status"], "pending")

            # Fail and manually retry, then cancel via API
            intake_jobs.fail_job(
                db_path,
                job["id"],
                error_code="http_timeout",
                error_message="timed out",
                category="network",
            )
            with TestClient(app) as client:
                retried = client.post(f"/api/jobs/{job['id']}/retry")
                self.assertEqual(retried.status_code, 200)
                self.assertEqual(retried.json()["job"]["status"], "pending")

                cancelled = client.post(f"/api/jobs/{job['id']}/cancel")
                self.assertEqual(cancelled.status_code, 200)
                self.assertEqual(cancelled.json()["job"]["status"], "cancelled")

    def test_subscriptions_and_providers_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _db_path, _data_dir, _library_dir = self._make_app(Path(tmp), enable_worker=False)
            with TestClient(app) as client:
                created = client.post(
                    "/api/subscriptions",
                    json={
                        "provider": "instagram",
                        "target_kind": "account",
                        "target": "@Demo_Creator",
                        "interval_seconds": 1800,
                    },
                )
                self.assertEqual(created.status_code, 201)
                sub_id = created.json()["subscription"]["id"]
                self.assertEqual(created.json()["subscription"]["target_id"], "demo_creator")

                dup = client.post(
                    "/api/subscriptions",
                    json={
                        "provider": "instagram",
                        "target_kind": "account",
                        "target": "https://www.instagram.com/demo_creator/",
                    },
                )
                self.assertEqual(dup.status_code, 409)

                patched = client.patch(f"/api/subscriptions/{sub_id}", json={"enabled": False})
                self.assertEqual(patched.status_code, 200)
                self.assertFalse(patched.json()["subscription"]["enabled"])

                deleted = client.delete(f"/api/subscriptions/{sub_id}")
                self.assertEqual(deleted.status_code, 200)

                secret_reject = client.patch(
                    "/api/providers/instagram",
                    json={"settings": {"session_cookie": "secret"}},
                )
                self.assertEqual(secret_reject.status_code, 400)


if __name__ == "__main__":
    unittest.main()
