"""A size-capped disk cache for what cold start fetches.

Cold start keeps filings, submissions lists and Wikipedia summaries on disk so
a company asked about once is answered with no round trip afterwards. Left
alone that folder only grows. :class:`DiskCache` writes atomically, serves a
copy only while it is younger than its TTL, marks every read as a use, and
trims the folder to ``FINGRAPH_CACHE_MAX_MB`` by deleting the entries used
longest ago. A filed document never changes, so it has no TTL and goes only
when space is needed; a summary that can change expires.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from pathlib import Path
from typing import Optional

from . import env_settings

log = logging.getLogger(__name__)

#: Upper bound for one cache folder, in bytes. ``FINGRAPH_CACHE_MAX_MB``.
DEFAULT_MAX_BYTES = int(env_settings.number("FINGRAPH_CACHE_MAX_MB", 512.0) * 1024 * 1024)
#: A trim walks the folder, so a burst of writes trims once per interval.
TRIM_INTERVAL_SECONDS = 30.0


def trim(directory: Path, max_bytes: int) -> int:
    """Delete least-recently-used files until *directory* fits *max_bytes*. Returns bytes freed."""
    entries: list[tuple[float, int, Path]] = []
    total = 0
    try:
        for path in directory.glob("*.bin"):
            try:
                st = path.stat()
            except OSError:
                continue
            entries.append((max(st.st_atime, st.st_mtime), st.st_size, path))
            total += st.st_size
    except OSError:
        return 0
    freed = 0
    for _used, size, path in sorted(entries):
        if total <= max_bytes:
            break
        try:
            path.unlink()
        except OSError:
            continue
        total -= size
        freed += size
    if freed:
        log.info("cache %s trimmed by %d bytes to fit %d", directory, freed, max_bytes)
    return freed


class DiskCache:
    """Atomic, TTL'd, size-capped files under one folder. Thread-safe."""

    def __init__(self, directory: "str | os.PathLike[str]", max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.directory = Path(directory)
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._last_trim = 0.0

    def path(self, kind: str, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self.directory / f"{kind}-{digest}.bin"

    def get(self, kind: str, key: str, ttl: Optional[float] = None) -> Optional[bytes]:
        path = self.path(kind, key)
        try:
            if ttl is not None and time.time() - path.stat().st_mtime > ttl:
                return None
            data = path.read_bytes()
            os.utime(path)  # a read is a use: the least-used entry is the one evicted
            return data
        except OSError:
            return None

    def put(self, kind: str, key: str, data: bytes) -> None:
        path = self.path(kind, key)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            os.replace(tmp, path)
        except OSError as exc:
            log.warning("cache write failed for %s: %s", path.name, exc)
            try:
                tmp.unlink()
            except OSError:
                pass
            return
        self.enforce()

    def enforce(self, force: bool = False) -> int:
        """Trim to the cap, at most once per :data:`TRIM_INTERVAL_SECONDS` unless *force*."""
        with self._lock:
            now = time.monotonic()
            if not force and now - self._last_trim < TRIM_INTERVAL_SECONDS:
                return 0
            self._last_trim = now
        return trim(self.directory, self.max_bytes)
