"""Opt-in, local naming. No pack downloads at startup or in the intake path."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from mediagent.core import auto_naming, naming_pack


class NamingService:
    def __init__(self, db_path: Path, data_dir: Path, library_dir: Path, *, low_power: bool):
        self.db = db_path
        self.data = data_dir
        self.library = library_dir
        self._delay = 2.0 if low_power else 0.25
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._installing = False
        self._error: str | None = None

    def status(self) -> dict[str, Any]:
        return {
            **auto_naming.status(self.db),
            "supported": naming_pack.supported(),
            "installed": naming_pack.installed(self.data),
            "installing": self._installing,
            "error": self._error,
        }

    async def start(self) -> None:
        # Reuse an existing verified pack. A missing/corrupt installation needs
        # an explicit retry in Settings, never an implicit network request.
        if (await asyncio.to_thread(auto_naming.status, self.db))["enabled"]:
            self._task = asyncio.create_task(self._run(install=False))

    async def stop(self) -> None:
        async with self._lock:
            await self._stop()

    async def _stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def configure(self, enabled: bool) -> dict[str, Any]:
        async with self._lock:
            if not enabled:
                await self._stop()
                await asyncio.to_thread(auto_naming.configure, self.db, False)
                self._error = None
            elif not naming_pack.supported():
                self._error = "pack_unavailable"
            elif self._task is None or self._task.done():
                self._error = None
                self._installing = True
                self._task = asyncio.create_task(self._run(install=True))
            return await asyncio.to_thread(self.status)

    async def _run(self, *, install: bool) -> None:
        try:
            if install:
                cancel = threading.Event()
                try:
                    await asyncio.to_thread(naming_pack.install, self.data, cancel=cancel)
                finally:
                    cancel.set()
            await asyncio.to_thread(naming_pack.paths, self.data)
            if install:
                # A cancelled to_thread call keeps running. Serialize the activation
                # commit with disable/shutdown, never the lengthy network operation.
                async with self._lock:
                    await asyncio.to_thread(auto_naming.configure, self.db, True)
        except Exception:
            # Never reflect provider URLs, system paths or process output.
            self._error = "pack_unavailable"
            return
        finally:
            self._installing = False

        while True:
            try:
                processed = await asyncio.to_thread(auto_naming.process_one, self.db, self.data, self.library)
            except Exception:
                self._error = "naming_unavailable"
                return
            await asyncio.sleep(self._delay if processed else 5.0)
