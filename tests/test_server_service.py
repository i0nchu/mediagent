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
    def _make_app(self, root: Path, *, enable_worker: bool = False, env: dict[str, str] | None = None):
        data_dir = root / "data"
        library_dir = root / "library"
        db_path = data_dir / "mediagent.sqlite3"
        app = create_app(
            db_path=db_path,
            data_dir=data_dir,
            library_dir=library_dir,
            cwd=root,
            env=env or {},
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
                # HTTP API rejects local filesystem paths.
                rejected = client.post("/api/jobs", json={"urls": [str(sample)]})
                self.assertEqual(rejected.status_code, 400)
                self.assertEqual(rejected.json()["detail"]["code"], "invalid_url")

                # Internal queue still supports local media import for worker lifecycle test.
                job_id = intake_jobs.enqueue_job(db_path, str(sample))["id"]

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
            job = intake_jobs.enqueue_job(db_path, "https://example.invalid/video.mp4", max_attempts=2)
            claimed = intake_jobs.claim_next_due_job(db_path)
            self.assertEqual(claimed["status"], "running")

            # Simulate restart reclaiming stale running job
            recovered = intake_jobs.reclaim_stale_running_jobs(db_path)
            self.assertEqual(recovered, 1)
            self.assertEqual(intake_jobs.get_job(db_path, job["id"])["status"], "pending")

            # Fail and manually retry, then cancel via API
            reclaimed = intake_jobs.claim_next_due_job(db_path)
            intake_jobs.fail_job(
                db_path,
                job["id"],
                attempt=reclaimed["attempts"],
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

    def test_paginated_queue_and_manual_subscription_failure_are_visible_in_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _, _, _ = self._make_app(Path(tmp))
            with TestClient(app) as client:
                urls = [f"https://example.invalid/{i}.png" for i in range(3)]
                created = client.post("/api/jobs", json={"urls": urls})
                self.assertEqual(created.status_code, 201)
                page = client.get("/api/jobs?status=pending&offset=1&limit=1").json()
                self.assertEqual([job["input_url"] for job in page["jobs"]], [urls[1]])
                self.assertEqual(page["summary"]["pending"], 3)
                self.assertEqual(client.get("/api/jobs?offset=-1").status_code, 422)

                created = client.post("/api/subscriptions", json={
                    "provider": "instagram", "target_kind": "account", "target": "demo",
                })
                sub_id = created.json()["subscription"]["id"]
                failed = client.post(f"/api/subscriptions/{sub_id}/run")
                self.assertEqual(failed.status_code, 400)
                self.assertEqual(failed.json()["detail"]["code"], "instagram_session_missing")
                self.assertEqual(client.get("/api/subscriptions").json()["subscriptions"][0]["last_status"], "failed")

    def test_api_jobs_atomic_url_validation_and_disabled_provider_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, db_path, _data_dir, _library_dir = self._make_app(Path(tmp), enable_worker=False)
            with TestClient(app) as client:
                # Mixed valid + credentialed URL must fail atomically with zero enqueued jobs.
                mixed = client.post(
                    "/api/jobs",
                    json={"urls": ["https://example.invalid/ok.png", "https://user:pass@example.invalid/secret.png"]},
                )
                self.assertEqual(mixed.status_code, 400)
                self.assertEqual(mixed.json()["detail"]["code"], "invalid_url")
                self.assertEqual(client.get("/api/jobs").json()["jobs"], [])

                # Disabling a provider blocks new jobs via HTTP API with 409.
                client.patch("/api/providers/x", json={"enabled": False})
                blocked = client.post("/api/jobs", json={"urls": ["https://x.com/demo/status/123"]})
                self.assertEqual(blocked.status_code, 409)
                self.assertEqual(blocked.json()["detail"]["code"], "provider_disabled")

                # Worker also guards already-queued jobs if a provider is disabled afterwards.
                queued_id = intake_jobs.enqueue_job(db_path, "https://x.com/demo/status/456")["id"]
                did_work = asyncio.run(app.state.worker.run_once())
                self.assertTrue(did_work)
                job = intake_jobs.get_job(db_path, queued_id)
                self.assertEqual(job["status"], "failed")
                self.assertEqual(job["error_code"], "provider_disabled")
                self.assertFalse(job["retryable"])

    def test_api_token_auth_cookie_csrf_and_security_headers(self) -> None:
        from mediagent.server import auth as server_auth

        self.assertFalse(server_auth.is_non_loopback_host("127.0.0.1"))
        self.assertFalse(server_auth.is_non_loopback_host("localhost"))
        self.assertTrue(server_auth.is_non_loopback_host("0.0.0.0"))
        self.assertTrue(server_auth.is_non_loopback_host("100.99.8.94"))

        token = "test-secret-token-value"
        with tempfile.TemporaryDirectory() as tmp:
            app, _db_path, _data_dir, _library_dir = self._make_app(
                Path(tmp),
                enable_worker=False,
                env={"MEDIAGENT_API_TOKEN": token},
            )
            with TestClient(app) as client:
                # Security headers present on HTML and API responses.
                index = client.get("/")
                self.assertEqual(index.status_code, 200)
                self.assertEqual(index.headers["x-content-type-options"], "nosniff")
                self.assertEqual(index.headers["x-frame-options"], "DENY")
                self.assertIn("default-src 'self'", index.headers["content-security-policy"])

                # Health stays reachable but redacts filesystem paths when unauthenticated.
                health = client.get("/api/health")
                self.assertEqual(health.status_code, 200)
                hbody = health.json()
                self.assertTrue(hbody["auth_required"])
                self.assertFalse(hbody["authenticated"])
                self.assertNotIn("data_dir", hbody["setup"])
                self.assertNotIn("library_dir", hbody["setup"])

                # Protected routes reject unauthenticated access.
                self.assertEqual(client.get("/api/assets").status_code, 401)
                self.assertEqual(client.get("/api/providers").status_code, 401)

                # Bearer and X-API-Key succeed.
                self.assertEqual(
                    client.get("/api/providers", headers={"Authorization": f"Bearer {token}"}).status_code,
                    200,
                )
                self.assertEqual(
                    client.get("/api/providers", headers={"X-API-Key": token}).status_code,
                    200,
                )

                # Wrong token rejected.
                self.assertEqual(client.post("/api/auth/session", json={"token": "wrong"}).status_code, 401)

                # Valid login sets HttpOnly SameSite=Strict cookie and unlocks /api/* + health paths.
                login = client.post("/api/auth/session", json={"token": token})
                self.assertEqual(login.status_code, 200)
                set_cookie = login.headers.get("set-cookie", "").lower()
                self.assertIn("httponly", set_cookie)
                self.assertIn("samesite=strict", set_cookie)
                self.assertEqual(client.get("/api/assets").status_code, 200)
                self.assertIn("data_dir", client.get("/api/health").json()["setup"])

                # Cross-origin cookie write is rejected for CSRF protection.
                csrf = client.post(
                    "/api/jobs",
                    json={"urls": ["https://example.invalid/a.png"]},
                    headers={"Origin": "https://evil.example"},
                )
                self.assertEqual(csrf.status_code, 403)
                self.assertEqual(csrf.json()["detail"]["code"], "csrf_rejected")

                # Logout clears session cookie.
                logout = client.delete("/api/auth/session")
                self.assertEqual(logout.status_code, 200)
                self.assertEqual(client.get("/api/assets").status_code, 401)

    def test_db_wal_mode_and_worker_reliability(self) -> None:
        from unittest.mock import patch

        from mediagent.server.worker import BackgroundWorker, _classify_worker_exception

        self.assertEqual(_classify_worker_exception(TimeoutError("t"))[:2], ("worker_network_error", "network"))
        self.assertEqual(_classify_worker_exception(ConnectionError("c"))[2]["retryable"], True)
        self.assertEqual(_classify_worker_exception(ValueError("v"))[:2], ("worker_validation_error", "validation"))
        self.assertEqual(_classify_worker_exception(ValueError("v"))[2]["retryable"], False)
        self.assertEqual(_classify_worker_exception(OSError("io"))[:2], ("worker_io_error", "runtime"))
        self.assertEqual(_classify_worker_exception(OSError("io"))[2]["retryable"], False)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            library_dir = root / "library"
            data_dir.mkdir()
            library_dir.mkdir()
            db_path = data_dir / "mediagent.db"
            db.initialize_database(db_path)

            with db.connect(db_path) as conn:
                journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
                synchronous = int(conn.execute("PRAGMA synchronous").fetchone()[0])
            self.assertEqual(journal_mode, "wal")
            self.assertEqual(synchronous, 1)  # NORMAL

            worker = BackgroundWorker(
                db_path=db_path,
                data_dir=data_dir,
                library_dir=library_dir,
                cwd=root,
                env={},
                shutdown_timeout_seconds=0.1,
            )

            # Subscription runs outside _writer_lock and exceptions do not crash worker.
            lock_was_free = False
            events: list[str] = []

            class FakeRegistry:
                async def run(self, name, args, ctx):
                    nonlocal lock_was_free
                    events.append(name)
                    if name == "subscription.run":
                        lock_was_free = not worker._writer_lock.locked()
                        raise RuntimeError("boom")
                    return None

            async def exercise_alternation() -> None:
                intake_jobs.enqueue_job(db_path, "https://example.invalid/one.png")
                intake_jobs.enqueue_job(db_path, "https://example.invalid/two.png")

                async def _fake_process_job(_job: dict) -> None:
                    events.append("job")

                with (
                    patch("mediagent.server.worker.subscriptions.list_due_subscriptions", return_value=[{"id": "sub_12345678"}]),
                    patch("mediagent.server.worker.create_default_registry", return_value=FakeRegistry()),
                    patch.object(worker, "_process_job", new=_fake_process_job),
                ):
                    await worker.run_once()
                    await worker.run_once()

                # Stop cancels a stuck background task after shutdown_timeout_seconds.
                async def _stuck() -> None:
                    await asyncio.sleep(30)

                worker._task = asyncio.create_task(_stuck())
                await worker.stop()
                self.assertIsNone(worker._task)

            asyncio.run(exercise_alternation())
            self.assertEqual(events, ["job", "subscription.run"])
            self.assertTrue(lock_was_free)


if __name__ == "__main__":
    unittest.main()
