"""Read-only, app-scoped cache of validated media library pages."""

from __future__ import annotations

import gzip
import hashlib
import json
import secrets
import sqlite3
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mediagent.server import asset_media


@dataclass(frozen=True, slots=True)
class CatalogPage:
    body: bytes
    gzip_body: bytes
    etag: str

    @property
    def size(self) -> int:
        return len(self.body) + len(self.gzip_body)


class AssetCatalog:
    """Cache JSON responses only while the SQLite database is unchanged.

    PRAGMA data_version must be compared on the *same* connection. This
    read-only observer never holds a transaction across requests. A separate
    connection for each cold read keeps hits independent of a slow scan.
    """

    def __init__(self, db_path: Path, *, max_pages: int = 64, max_bytes: int = 4 * 1024 * 1024):
        self._path = db_path.absolute()
        self._max_pages = max_pages
        self._max_bytes = max_bytes
        self._pages: OrderedDict[bytes, CatalogPage] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self._load = threading.Lock()
        self._reader: sqlite3.Connection | None = None
        self._identity: tuple[int, int] | None = None
        self._version: int | None = None
        self._revision = ""

    def _clear(self) -> None:
        self._pages.clear()
        self._bytes = 0

    def close(self) -> None:
        """Release the observer, including the SQLite WAL file handle."""
        with self._load, self._lock:
            self._clear()
            if self._reader is not None:
                self._reader.close()
                self._reader = None

    def _check_version(self) -> str:
        stat = self._path.stat()
        identity = stat.st_dev, stat.st_ino
        if self._reader is None or self._identity != identity:
            if self._reader is not None:
                self._reader.close()
                self._reader = None
            self._reader = sqlite3.connect(
                self._path.as_uri() + "?mode=ro", uri=True, check_same_thread=False,
            )
            self._identity = identity
            self._version = None
        version = self._reader.execute("PRAGMA data_version").fetchone()[0]
        if self._version != version:
            self._version = version
            self._clear()
            self._revision = secrets.token_hex(12)
        return self._revision

    def revision(self) -> str:
        """An opaque change token. No file identity or modification time is exposed."""
        with self._lock:
            return self._check_version()

    def _lookup(self, key: bytes) -> tuple[str, CatalogPage | None]:
        with self._lock:
            revision = self._check_version()
            page = self._pages.get(key)
            if page is not None:
                self._pages.move_to_end(key)
            return revision, page

    def page(self, **filters: Any) -> CatalogPage:
        # Bound the key size and avoid retaining raw search terms in the cache.
        key = hashlib.sha256(json.dumps(filters, sort_keys=True).encode()).digest()
        _, cached = self._lookup(key)
        if cached is not None:
            return cached
        # Coalesce concurrent misses and cap expensive library scans at one.
        with self._load:
            revision, cached = self._lookup(key)
            if cached is not None:
                return cached
            result = asset_media.query_assets(self._path, **filters)
            body = json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            page = CatalogPage(body, gzip.compress(body, compresslevel=3, mtime=0), '"' + hashlib.sha256(body).hexdigest() + '"')
            with self._lock:
                # A writer may have committed during the scan. Never associate
                # that snapshot with the new database version.
                if revision == self._check_version() and self._max_pages > 0 and page.size <= self._max_bytes:
                    while len(self._pages) >= self._max_pages or self._bytes + page.size > self._max_bytes:
                        _, oldest = self._pages.popitem(last=False)
                        self._bytes -= oldest.size
                    self._pages[key] = page
                    self._bytes += page.size
            return page

    def query(self, **filters: Any) -> dict[str, Any]:
        """Get an independent, mutable copy for Python callers."""
        return json.loads(self.page(**filters).body)
