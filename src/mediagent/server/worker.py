"""Single-process background worker loop for intake jobs and subscriptions."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mediagent.core import db, intake_jobs, subscriptions
from mediagent.core.tooling import ToolContext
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
        db.initialize_database(self.db_path)
        async with self._writer_lock:
            self.recovered_jobs = intake_jobs.reclaim_stale_running_jobs(self.db_path)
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

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            did_work = await self.run_once()
            if did_work:
                continue
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_seconds)
            except TimeoutError:
                continue

    async def _try_run_due_job(self) -> bool:
        async with self._writer_lock:
            job = intake_jobs.claim_next_due_job(self.db_path)
        if job is None:
            return False
        await self._process_job(job)
        return True

    async def _try_run_due_subscription(self) -> bool:
        async with self._writer_lock:
            due_subs = subscriptions.list_due_subscriptions(self.db_path, limit=1)
        if not due_subs:
            return False
        sub = due_subs[0]
        registry = create_default_registry()
        try:
            await registry.run(
                "subscription.run",
                {"subscription_id": sub["id"]},
                self._context(f"worker-sub-{sub['id'][:8]}"),
            )
        except Exception:
            _logger.exception("Unhandled exception while running subscription %s", sub["id"])
        return True

    async def run_once(self) -> bool:
        """Process at most one due intake job or due subscription without starving either."""

        order = (
            (self._try_run_due_subscription, self._try_run_due_job)
            if self._prefer_subscription
            else (self._try_run_due_job, self._try_run_due_subscription)
        )
        for runner in order:
            if await runner():
                self._prefer_subscription = runner is self._try_run_due_job
                return True
        return False

    async def _process_job(self, job: dict[str, Any]) -> None:
        from mediagent.core import providers

        provider_id = providers.detect_provider_for_url(job["input_url"])
        if provider_id and not providers.default_provider_registry().is_enabled(provider_id, db_path=self.db_path):
            async with self._writer_lock:
                intake_jobs.fail_job(
                    self.db_path,
                    job["id"],
                    error_code="provider_disabled",
                    error_message=f"Provider '{provider_id}' is disabled.",
                    category="validation",
                    details={"provider_id": provider_id, "retryable": False},
                )
            return

        registry = create_default_registry()
        context = self._context(f"worker-job-{job['id'][:8]}")
        try:
            result = await registry.run("media.add", {"input": job["input_url"]}, context)
        except Exception as exc:
            error_code, category, details = _classify_worker_exception(exc)
            async with self._writer_lock:
                intake_jobs.fail_job(
                    self.db_path,
                    job["id"],
                    error_code=error_code,
                    error_message=f"{type(exc).__name__}: {exc}",
                    category=category,
                    details=details,
                )
            return

        async with self._writer_lock:
            if result.is_success:
                asset_ids = [str(aid) for aid in (result.data.get("asset_ids") or [])]
                intake_jobs.complete_job(
                    self.db_path,
                    job["id"],
                    result=dict(result.data),
                    asset_ids=asset_ids,
                )
            else:
                err = result.error
                intake_jobs.fail_job(
                    self.db_path,
                    job["id"],
                    error_code=err.code if err else "media_add_failed",
                    error_message=err.message if err else "Media intake failed.",
                    category=err.category.value if err else "runtime",
                    details=dict(err.details) if err else {},
                )
