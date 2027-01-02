"""Queue transitions and worker behavior, without any external service."""

import asyncio
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediagent.core import db, intake_jobs
from mediagent.core.tooling import ToolResult
from mediagent.server.worker import BackgroundWorker


class IntakeJobTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.path = root / "state.db"
        db.initialize_database(self.path)
        self.worker = BackgroundWorker(
            db_path=self.path, data_dir=root, library_dir=root / "library",
            cwd=root, env={}, poll_interval_seconds=0.1, shutdown_timeout_seconds=0.1,
        )

    def test_batch_rejects_unsafe_inputs_and_rolls_back_database_failure(self) -> None:
        good = "https://example.invalid/ok.png"
        for url in (
            "https://[host/", "https://example.invalid:bad/x", "https://localhost/test",
            "https://127.0.0.1/test", "https://[::1]/test", good + "?access_token=secret",
            good + "?X-Amz-Signature=private", good + "#credential",
        ):
            with self.subTest(url=url), self.assertRaises(intake_jobs.IntakeJobError):
                intake_jobs.enqueue_jobs(self.path, [good, url], require_http_url=True)
        self.assertEqual(intake_jobs.list_jobs(self.path), [])
        with db.connect(self.path) as connection:
            connection.execute("""
                CREATE TRIGGER reject_second BEFORE INSERT ON intake_jobs
                WHEN NEW.input_url LIKE '%second.png'
                BEGIN SELECT RAISE(ABORT, 'write failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            intake_jobs.enqueue_jobs(self.path, [good, "https://example.invalid/second.png"])
        self.assertEqual(intake_jobs.list_jobs(self.path), [])

    def test_pagination_is_stable_with_a_shared_timestamp_and_applies_after_filtering(self) -> None:
        urls = [f"https://example.invalid/{n}" for n in range(5)]
        jobs = intake_jobs.enqueue_jobs(self.path, urls, require_http_url=True)
        self.assertEqual([job["input_url"] for job in jobs], urls)
        intake_jobs.cancel_job(self.path, jobs[3]["id"])
        page = intake_jobs.list_jobs(self.path, limit=2, offset=1)
        self.assertEqual([job["input_url"] for job in page], [urls[3], urls[2]])
        pending = intake_jobs.list_jobs(self.path, status="pending", limit=2, offset=1)
        self.assertEqual([job["input_url"] for job in pending], [urls[2], urls[1]])
        self.assertEqual(intake_jobs.list_jobs(self.path, offset=len(jobs)), [])

    def test_only_one_concurrent_claim_and_late_results_cannot_undo_cancel_or_retry(self) -> None:
        job_id = intake_jobs.enqueue_job(self.path, "https://example.invalid/1")["id"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(intake_jobs.claim_next_due_job, [self.path] * 4))
        self.assertEqual([job["id"] for job in claims if job], [job_id])
        with self.assertRaises(intake_jobs.IntakeJobError):
            intake_jobs.retry_job(self.path, job_id)
        cancelled = intake_jobs.cancel_job(self.path, job_id)
        late = intake_jobs.complete_job(self.path, job_id, attempt=1, result={}, asset_ids=["stale"])
        self.assertEqual(late, cancelled)
        intake_jobs.retry_job(self.path, job_id)
        second = intake_jobs.claim_next_due_job(self.path)
        self.assertEqual(second["attempts"], 2)
        self.assertEqual(intake_jobs.complete_job(self.path, job_id, attempt=1, result={}), second)
        self.assertEqual(
            intake_jobs.fail_job(self.path, job_id, attempt=1, error_code="timeout", error_message="late"),
            second,
        )
        final = intake_jobs.complete_job(
            self.path, job_id, attempt=2,
            result={"nested": [{"download_context": {"url": "private"}, "token": "private"}]},
            asset_ids=["committed"],
        )
        self.assertEqual(final["asset_ids"], ["committed"])
        self.assertNotIn("private", str(final["result"]))
        self.assertEqual(intake_jobs.cancel_job(self.path, job_id), final)
        retried = intake_jobs.retry_job(self.path, job_id)
        self.assertEqual(retried["result"], {})
        self.assertEqual(retried["asset_ids"], [])

    def test_recovery_and_network_backoff_respect_attempt_limit(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        job_id = intake_jobs.enqueue_job(self.path, "https://example.invalid/1", now=now, max_attempts=2)["id"]
        intake_jobs.claim_next_due_job(self.path, now=now)
        retry = intake_jobs.fail_job(
            self.path, job_id, attempt=1, error_code="timeout", error_message="timeout", now=now,
        )
        self.assertTrue(retry["retryable"])
        self.assertIsNone(intake_jobs.claim_next_due_job(self.path, now=now + timedelta(seconds=14)))
        self.assertEqual(intake_jobs.claim_next_due_job(self.path, now=now + timedelta(seconds=15))["attempts"], 2)
        self.assertEqual(intake_jobs.reclaim_stale_running_jobs(self.path), 1)
        self.assertEqual(intake_jobs.reclaim_stale_running_jobs(self.path), 0)
        self.assertIsNone(intake_jobs.claim_next_due_job(self.path))
        exhausted = intake_jobs.get_job(self.path, job_id)
        self.assertEqual(exhausted["status"], "failed")
        self.assertFalse(exhausted["retryable"])
        self.assertIsNone(exhausted["next_attempt_at"])
        self.assertEqual(intake_jobs.retry_job(self.path, job_id)["max_attempts"], 3)

    def test_worker_keeps_serial_ownership_after_waiter_is_cancelled(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        job_id = intake_jobs.enqueue_job(self.path, "https://example.invalid/1")["id"]

        def blocking_tool(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return ToolResult.success({"asset_ids": ["asset"]})

        async def exercise() -> None:
            with patch.object(self.worker, "_run_tool", side_effect=blocking_tool) as call:
                task = asyncio.create_task(self.worker.run_once())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    self.assertFalse(await self.worker.run_once())
                    self.assertEqual((await self.worker.run_subscription("busy")).error.code, "worker_busy")
                finally:
                    release.set()
                await self.worker.start()
                await self.worker.stop()
                self.assertEqual(self.worker.recovered_jobs, 0)
                call.assert_called_once()

        asyncio.run(exercise())
        self.assertEqual(intake_jobs.get_job(self.path, job_id)["status"], "succeeded")

    def test_worker_retries_poll_after_failure_without_exposing_raw_error(self) -> None:
        async def exercise() -> None:
            called = asyncio.Event()

            async def poll() -> bool:
                if not called.is_set():
                    called.set()
                    raise RuntimeError("private")
                self.worker._stop_event.set()
                return False

            with patch.object(self.worker, "run_once", side_effect=poll) as run:
                await self.worker.start()
                await asyncio.wait_for(self.worker._task, 3)
                self.assertEqual(run.await_count, 2)
                self.assertFalse(self.worker.running)
                await self.worker.stop()

        with self.assertLogs("mediagent.worker", level="ERROR") as logs:
            asyncio.run(exercise())
        self.assertNotIn("private", str(logs.output))
