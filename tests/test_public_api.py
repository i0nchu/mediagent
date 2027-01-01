"""Browser projections, worker scheduling and revocable login sessions."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import tempfile
import threading
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from mediagent.core import db, intake_jobs, providers, subscriptions
from mediagent.core.tooling import ToolError, ToolResult
from mediagent.server import public_api
from mediagent.server.worker import BackgroundWorker


class PublicApiTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "jobs.sqlite3"
        db.initialize_database(self.path)

    def test_metadata_heavy_history_keeps_only_counts_and_ids(self) -> None:
        # A batch of 30 legacy jobs, each with one asset and 500 page records.
        urls = [f"https://example.invalid/{n}" for n in range(30)]
        jobs = intake_jobs.enqueue_jobs(self.path, urls, now=datetime(2026, 1, 1, tzinfo=UTC))
        counts = {"files_downloaded": 500, "files_deduplicated": 0, "downloaded": 1, "bytes_written": 50000000}
        with db.connect(self.path) as conn:
            for n, job in enumerate(jobs):
                ids = [f"asset_{n:032x}"]
                files = [
                    {
                        "filename": f"page-{i:03}.png",
                        "path": f"/private/library/album-{n:02}/page-{i:03}.png",
                        "mime_type": "image/png", "size_bytes": 100000, "sha256": f"{n * 500 + i:064x}",
                    }
                    for i in range(500)
                ]
                result = {"summary": counts, "asset_ids": ids, "items": [{"status": "downloaded", "files": files}]}
                conn.execute(
                    "UPDATE intake_jobs SET result_json=?, asset_ids_json=?, status='succeeded' WHERE id=?",
                    (json.dumps(result), json.dumps(ids), job["id"]),
                )

        legacy = {"jobs": intake_jobs.list_jobs(self.path, limit=30), "summary": intake_jobs.summary(self.path)}
        with patch("mediagent.server.public_api.json.loads", wraps=json.loads) as decode:
            page = public_api.list_jobs(self.path, limit=30)
            self.assertTrue(all(len(call.args[0]) < 1024 for call in decode.call_args_list))
        self.assertEqual(page["summary"], legacy["summary"])
        self.assertEqual([row["id"] for row in page["jobs"]], [job["id"] for job in reversed(jobs)])
        self.assertEqual(page["jobs"][0]["result"], {"summary": counts})
        self.assertEqual(page["jobs"][0]["asset_ids"], ids)
        self.assertEqual(page["jobs"][0], public_api.get_job(self.path, jobs[-1]["id"]))
        self.assertEqual(public_api.list_jobs(self.path, limit=1, offset=3)["jobs"], page["jobs"][3:4])
        self.assertEqual(public_api.list_jobs(self.path, status="pending")["jobs"], [])

        def payload_size(data):
            return len(json.dumps(data, separators=(",", ":")).encode())

        self.assertNotIn("/private/", json.dumps(page))
        self.assertGreater(payload_size(legacy), 100 * payload_size(page))

    def test_job_projection_handles_private_and_damaged_legacy_records(self) -> None:
        first, second = intake_jobs.enqueue_jobs(
            self.path, ["https://example.invalid/photo?tracking=private-data", "/private-data/photo.png"],
        )
        with db.connect(self.path) as conn:
            conn.execute(
                """UPDATE intake_jobs SET result_json=?, error_code='timeout', error_message='/private-data',
                   failure_kind='transient_network', asset_ids_json=? WHERE id=?""",
                (
                    json.dumps({"summary": {"failed": 1, "skipped": True, "downloaded": "/private-data"}}),
                    json.dumps(["asset_ok", "/private-data", {}]), first["id"],
                ),
            )
            conn.execute("UPDATE intake_jobs SET result_json='{', asset_ids_json='[' WHERE id=?", (second["id"],))
        page = public_api.list_jobs(self.path)
        self.assertNotIn("private-data", json.dumps(page))
        local, remote = page["jobs"]
        self.assertEqual(remote["result"], {"summary": {"failed": 1}})
        self.assertEqual(remote["asset_ids"], ["asset_ok"])
        self.assertEqual(remote["input_url"], "https://example.invalid/photo")
        self.assertIn("Retry", remote["error_message"])
        self.assertEqual(local["asset_ids"], [])
        self.assertEqual(local["result"], {})
        self.assertEqual(local["input_url"], "[private]")
        self.assertEqual(intake_jobs.get_job(self.path, first["id"])["input_url"], first["input_url"])
        with self.assertRaises(intake_jobs.IntakeJobError):
            public_api.get_job(self.path, "unknown")

    def test_hidden_runtime_fields_on_providers_subscriptions_and_errors(self) -> None:
        provider = providers.default_provider_registry().get_provider_status(
            "instagram", db_path=self.path,
            env={"INSTAGRAM_ACCOUNT": "private-data", "INSTAGRAM_SESSION_FILE": "/private-data"},
        )
        provider["settings"] = {"poll_interval_seconds": 120, "unrecognized": "private-data"}
        provider["unrecognized"] = "private-data"
        safe_provider = public_api.provider(provider)
        self.assertNotIn("private-data", json.dumps(safe_provider))
        self.assertEqual(safe_provider["settings"], {"poll_interval_seconds": 120})
        self.assertIn("account", safe_provider["subscription_targets"])
        sub = subscriptions.create_subscription(
            self.path, provider="instagram", target_kind="account", target="@sample", options={"path": "private-data"},
        )
        run = {
            "id": "run", "subscription_id": sub["id"], "status": "succeeded",
            "items_discovered": 2, "items_downloaded": 1, "items_skipped": 1,
            "items_suppressed": 0, "error_code": None, "error_message": "private-data",
            "summary": {"downloaded": 1, "items": ["private-data"]}, "started_at": None, "ended_at": None,
        }
        safe = public_api.subscription_result({"runs": [{"subscription": sub, "run": run}], "history_sample": [run]})
        self.assertNotIn("private-data", json.dumps(safe))
        self.assertEqual(safe["history_sample"][0]["summary"], {"downloaded": 1})
        # Neither polling endpoint should load options or cursor JSON.
        with db.connect(self.path) as conn:
            conn.execute("UPDATE subscriptions SET options_json='{', cursor_meta_json='[', cursor_value='private-data'")
        page = public_api.list_subscriptions(self.path, provider="instagram", enabled_only=True)
        self.assertEqual(page["subscriptions"], [safe["runs"][0]["subscription"]])
        self.assertEqual(public_api.list_subscriptions(self.path, provider="pixiv")["count"], 0)
        self.assertEqual(public_api.health_counts(self.path)["subscriptions"], 1)
        err = ToolError("worker_busy", "private-data", details={"detail": "/private-data"})
        self.assertNotIn("private-data", json.dumps(public_api.tool_error(err)))
        self.assertEqual(public_api.error_detail("/private-data")["code"], "operation_failed")

    def _worker(self) -> BackgroundWorker:
        return BackgroundWorker(
            db_path=self.path, data_dir=self.root, library_dir=self.root, cwd=self.root, env={},
            poll_interval_seconds=120,
        )

    def test_worker_stores_counters_and_ids_without_download_context(self) -> None:
        first, second = intake_jobs.enqueue_jobs(self.path, ["https://example.invalid/1", "https://example.invalid/2"])
        worker = self._worker()
        results = [
            ToolResult.success({
                "summary": {"files_downloaded": 1, "path": "/private-data"},
                "asset_ids": ["asset_1", "/private-data"], "items": [{"file": "/private-data"}],
            }),
            ToolResult.failure("network_timeout", "/private-data", category="network"),
        ]
        with patch.object(worker, "_run_tool", side_effect=results):
            self.assertTrue(asyncio.run(worker.run_once()))
            self.assertTrue(asyncio.run(worker.run_once()))
        job = intake_jobs.get_job(self.path, first["id"])
        self.assertEqual(job["result"], {"summary": {"files_downloaded": 1}})
        self.assertEqual(job["asset_ids"], ["asset_1"])
        failed = intake_jobs.get_job(self.path, second["id"])
        self.assertTrue(failed["retryable"])
        self.assertNotIn("private-data", json.dumps(failed))

    def test_idle_worker_waits_without_writer_lock_and_wakes_from_request_thread(self) -> None:
        statements = []
        connect = db.connect

        def trace(path):
            connection = connect(path)
            connection.set_trace_callback(statements.append)
            return connection

        with patch.object(db, "connect", side_effect=trace):
            self.assertIsNone(intake_jobs.claim_next_due_job(self.path))
        self.assertFalse(any("BEGIN IMMEDIATE" in sql for sql in statements))

        async def scenario():
            worker = self._worker()
            loop = asyncio.get_running_loop()
            poll = asyncio.Event()
            threads = []

            def claim(_path):
                threads.append(threading.get_ident())
                loop.call_soon_threadsafe(poll.set)
                return None

            with patch.object(intake_jobs, "claim_next_due_job", side_effect=claim), patch.object(
                db, "initialize_database", side_effect=AssertionError("repeated initialization"),
            ):
                await worker.start(database_ready=True)
                try:
                    await asyncio.wait_for(poll.wait(), timeout=3)
                    poll.clear()
                    await asyncio.to_thread(worker.notify)
                    await asyncio.wait_for(poll.wait(), timeout=3)
                finally:
                    await worker.stop()
                self.assertEqual(len(threads), 2)
                self.assertNotIn(threading.get_ident(), threads)

        asyncio.run(scenario())

    def test_manual_completion_wakes_a_queue_that_polled_while_busy(self) -> None:
        async def scenario():
            worker = self._worker()
            idle = asyncio.Event()
            busy = asyncio.Event()
            entered = asyncio.Event()
            release = asyncio.Event()
            finished = asyncio.Event()
            run_once = worker.run_once

            async def observe():
                if worker._busy():
                    busy.set()
                did_work = await run_once()
                (finished if did_work else idle).set()
                return did_work

            async def manual(_subscription_id):
                entered.set()
                await release.wait()
                return ToolResult.success()

            with (
                patch.object(worker, "run_once", side_effect=observe),
                patch.object(worker, "_execute_subscription", side_effect=manual),
                patch.object(worker, "_run_tool", return_value=ToolResult.success()),
            ):
                await worker.start(database_ready=True)
                try:
                    await asyncio.wait_for(idle.wait(), 3)
                    call = asyncio.create_task(worker.run_subscription("manual"))
                    await asyncio.wait_for(entered.wait(), 3)
                    job = await asyncio.to_thread(intake_jobs.enqueue_job, self.path, "https://example.invalid/1")
                    await asyncio.to_thread(worker.notify)
                    await asyncio.wait_for(busy.wait(), 3)
                    release.set()
                    await call
                    await asyncio.wait_for(finished.wait(), 3)
                    self.assertEqual(public_api.get_job(self.path, job["id"])["status"], "succeeded")
                finally:
                    release.set()
                    await worker.stop()

        asyncio.run(scenario())

    def test_shutdown_waits_for_disconnected_manual_request(self) -> None:
        async def scenario():
            worker = self._worker()
            entered = asyncio.Event()
            release = asyncio.Event()

            async def manual(_subscription_id):
                entered.set()
                await release.wait()
                return ToolResult.success()

            with patch.object(worker, "_execute_subscription", side_effect=manual):
                call = asyncio.create_task(worker.run_subscription("manual"))
                await asyncio.wait_for(entered.wait(), 3)
                call.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await call
                stop = asyncio.create_task(worker.stop())
                await asyncio.sleep(0)
                self.assertFalse(stop.done())
                self.assertEqual((await worker.run_subscription("second")).error.code, "worker_busy")
                release.set()
                await asyncio.wait_for(stop, 3)
                self.assertFalse(worker._busy())

        asyncio.run(scenario())


@unittest.skipUnless(importlib.util.find_spec("fastapi"), "optional server dependencies are not installed")
class SessionTests(unittest.TestCase):
    def test_independent_expiring_and_bounded_sessions(self) -> None:
        from mediagent.server import auth

        policy = auth.AuthConfig("private-data")
        with patch.object(auth.time, "monotonic", return_value=100.0) as clock:
            first = policy.session_cookie_value()
            second = policy.session_cookie_value()
            self.assertNotIn("private-data", repr(policy))
            self.assertNotEqual(first, second)
            policy.revoke_session(first)
            self.assertFalse(policy.verify_session_cookie(first))
            self.assertTrue(policy.verify_session_cookie(second))
            self.assertFalse(auth.AuthConfig("private-data").verify_session_cookie(second))
            clock.return_value += auth.SESSION_MAX_AGE_SECONDS
            self.assertFalse(policy.verify_session_cookie(second))
            sessions = [policy.session_cookie_value() for _ in range(auth.MAX_SESSIONS + 1)]
            self.assertFalse(policy.verify_session_cookie(sessions[0]))
            self.assertTrue(policy.verify_session_cookie(sessions[-1]))

    @unittest.skipUnless(importlib.util.find_spec("httpx"), "httpx is not installed")
    def test_logged_out_cookie_is_no_longer_accepted(self) -> None:
        from fastapi.testclient import TestClient

        from mediagent.server import auth
        from mediagent.server.app import create_app

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(
                db_path=root / "jobs.sqlite3", data_dir=root, library_dir=root / "media",
                cwd=root, env={auth.API_TOKEN_ENV: "private-data"}, enable_worker=False,
            )
            with TestClient(app, base_url="https://testserver") as client:
                self.assertNotIn("jobs", client.get("/api/health").json())
                response = client.post("/api/auth/session", json={"token": "private-data"})
                self.assertEqual(response.status_code, 200)
                cookie = client.cookies.get(auth.SESSION_COOKIE_NAME)
                self.assertTrue(cookie)
                self.assertEqual(client.get("/api/jobs").status_code, 200)
                self.assertEqual(client.delete("/api/auth/session").status_code, 200)
                old = {"cookie": f"{auth.SESSION_COOKIE_NAME}={cookie}"}
                self.assertEqual(client.get("/api/jobs", headers=old).status_code, 401)
