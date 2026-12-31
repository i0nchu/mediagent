"""Single-process background worker loop for intake jobs and subscriptions."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mediagent.core import db, intake_jobs, providers, subscriptions
from mediagent.core.tooling import ToolContext, ToolResult
from mediagent.tools.defaults import create_default_registry

_logger = logging.getLogger("mediagent.worker")


def _classify_worker_exception(exc: Exception) -> tuple[str, str, dict[str, Any]]:
    """Map an uncaught worker exception to (error_code, category, details)."""

    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "worker_network_error", "network", {"retryable": True}
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return "worker_validation_error", "validation", {"retryable": False}
    if isinstance(exc, OSError):
        return "worker_io_error", "runtime", {"retryable": False}
    return "worker_exception", "runtime", {"retryable": False}


class BackgroundWorker:
    """Processes intake jobs and due subscriptions serially over one SQLite writer."""

    def __init__(
        self,
        *,
        db_path: Path,
        data_dir: Path,
        library_dir: Path,
        cwd: Path,
        env: Mapping[str, str],
        http_client: Any | None = None,
        poll_interval_seconds: float = 2.0,
        shutdown_timeout_seconds: float = 10.0,
    ) -> None:
        self.db_path = db_path
        self.data_dir = data_dir
        self.library_dir = library_dir
        self.cwd = cwd
        self.env = dict(env)
        self.http_client = http_client
        self.poll_interval_seconds = max(0.1, float(poll_interval_seconds))
        self.shutdown_timeout_seconds = max(0.1, float(shutdown_timeout_seconds))
        self._writer_lock = asyncio.Lock()
        self._active: asyncio.Task[bool | ToolResult] | None = None
        self._subscription_retry_at = 0.0
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._prefer_subscription = False
        self.running = False
        self.recovered_jobs = 0

    def _context(self, run_id: str) -> ToolContext:
        return ToolContext(
            cwd=self.cwd,
            env=self.env,
            dry_run=False,
            run_id=run_id,
            data_dir=self.data_dir,
            library_dir=self.library_dir,
            db_path=self.db_path,
            http_client=self.http_client,
        )

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        if self._busy():
            await asyncio.shield(self._active)
        db.initialize_database(self.db_path)
        async with self._writer_lock:
            self.recovered_jobs = intake_jobs.reclaim_stale_running_jobs(self.db_path)
            subscriptions.recover_interrupted_runs(self.db_path)
        self._stop_event.clear()
        self.running = True
        self._task = asyncio.create_task(self._loop(), name="mediagent-background-worker")

    async def stop(self) -> None:
        self.running = False
        self._stop_event.set()
        if self._task is not None:
            task = self._task
            self._task = None
            try:
                await asyncio.wait_for(task, timeout=self.shutdown_timeout_seconds)
            except TimeoutError:
                _logger.warning("Background worker did not stop within %.1fs; cancelling.", self.shutdown_timeout_seconds)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            except asyncio.CancelledError:
                pass

    def _busy(self) -> bool:
        return self._active is not None and not self._active.done()

    async def _loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                try:
                    if await self.run_once():
                        # Even a queue of immediately rejected jobs must yield to the API.
                        await asyncio.sleep(0)
                        continue
                except Exception as exc:
                    _logger.error("Worker poll failed (%s). Retrying after interval.", type(exc).__name__)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_seconds)
                except TimeoutError:
                    continue
        finally:
            self.running = False

    def _run_tool(self, name: str, args: dict[str, Any], run_id: str) -> ToolResult:
        # Providers include synchronous network and filesystem clients. Run
        # their entire call off the HTTP event loop, with one caller at a time.
        return asyncio.run(create_default_registry().run(name, args, self._context(run_id)))

    async def run_subscription(self, subscription_id: str) -> ToolResult:
        """Serialize manual runs with scheduled jobs and refuse overlapping runs."""
        if self._busy() or self._stop_event.is_set():
            return ToolResult.failure("worker_busy", "Another job or subscription is running.")
        self._active = asyncio.create_task(self._execute_subscription(subscription_id))
        return await asyncio.shield(self._active)

    async def _execute_subscription(self, subscription_id: str, *, due_only: bool = False) -> ToolResult:
        return await asyncio.to_thread(
            self._run_tool, "subscription.run", {"subscription_id": subscription_id, "due_only": due_only},
            f"worker-sub-{subscription_id[:8]}",
        )

    async def _try_run_due_job(self) -> bool:
        async with self._writer_lock:
            job = intake_jobs.claim_next_due_job(self.db_path)
        if job is None:
            return False
        try:
            await self._process_job(job)
        except Exception as exc:
            error_code, category, details = _classify_worker_exception(exc)
            async with self._writer_lock:
                intake_jobs.fail_job(
                    self.db_path,
                    job["id"],
                    attempt=job["attempts"],
                    error_code=error_code,
                    error_message="The worker could not process this input.",
                    category=category,
                    details=details,
                )
        return True

    async def _try_run_due_subscription(self) -> bool:
        if time.monotonic() < self._subscription_retry_at:
            return False
        async with self._writer_lock:
            due_subs = subscriptions.list_due_subscriptions(self.db_path, limit=1)
        if not due_subs:
            return False
        sub = due_subs[0]
        try:
            result = await self._execute_subscription(sub["id"], due_only=True)
            # Successful and recorded failed runs have both advanced the
            # scheduler. A failure before a run is recorded needs a pause.
            if result.is_success or result.data.get("runs"):
                return True
        except Exception as exc:
            _logger.error("Could not run subscription (%s).", type(exc).__name__)
        self._subscription_retry_at = time.monotonic() + self.poll_interval_seconds
        return True

    async def run_once(self) -> bool:
        """Process at most one due intake job or due subscription without starving either."""

        if self._busy() or self._stop_event.is_set():
            return False
        # Cancelling a waiter cannot stop synchronous provider I/O. Keep the
        # dispatch alive through its database transition and wait on restart.
        self._active = asyncio.create_task(self._dispatch())
        return await asyncio.shield(self._active)

    async def _dispatch(self) -> bool:
        if self._prefer_subscription and await self._try_run_due_subscription():
            self._prefer_subscription = False
            return True
        if await self._try_run_due_job():
            self._prefer_subscription = True
            return True
        return not self._prefer_subscription and await self._try_run_due_subscription()

    async def _process_job(self, job: dict[str, Any]) -> None:
        provider_id = providers.detect_provider_for_url(job["input_url"])
        if provider_id and not providers.default_provider_registry().is_enabled(provider_id, db_path=self.db_path):
            async with self._writer_lock:
                intake_jobs.fail_job(
                    self.db_path,
                    job["id"],
                    attempt=job["attempts"],
                    error_code="provider_disabled",
                    error_message=f"Provider '{provider_id}' is disabled.",
                    category="validation",
                    details={"provider_id": provider_id, "retryable": False},
                )
            return

        result = await asyncio.to_thread(
            self._run_tool, "media.add", {"input": job["input_url"]}, f"worker-job-{job['id'][:8]}",
        )

        async with self._writer_lock:
            if result.is_success:
                asset_ids = [str(aid) for aid in (result.data.get("asset_ids") or [])]
                intake_jobs.complete_job(
                    self.db_path,
                    job["id"],
                    attempt=job["attempts"],
                    result=dict(result.data),
                    asset_ids=asset_ids,
                )
            else:
                err = result.error
                intake_jobs.fail_job(
                    self.db_path,
                    job["id"],
                    attempt=job["attempts"],
                    error_code=err.code if err else "media_add_failed",
                    error_message=err.message if err else "Media intake failed.",
                    category=err.category.value if err else "runtime",
                    details=dict(err.details) if err else {},
                )
