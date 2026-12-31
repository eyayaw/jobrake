"""SQLite cache of fetched postings as whole ``JobDict`` records."""

import json
import logging
import math
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Iterable
from pathlib import Path

from jobrake.models import JobDict, make_job
from jobrake.utils import site_name

logger = logging.getLogger(__name__)

TTL = 7 * 24 * 3600  # seconds
# Seconds the cache is skipped after a lock that outlasted SQLite's busy timeout. If another
# process keeps the lock, jobrake then waits out that timeout about once a minute, not once per
# posting.
LOCK_PAUSE = 60

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    site TEXT NOT NULL,
    id TEXT NOT NULL,
    -- The JobDict as a JSON object.
    job TEXT NOT NULL,
    -- Unix time in seconds when the row was written.
    stored_at REAL NOT NULL,
    PRIMARY KEY (site, id)
) STRICT"""

# Every write gives its row the highest rowid, so the rows before the first fresh one have expired.
# When a clock moves back, an expired row can follow a fresh one. It stays until that one expires,
# and get() skips it. SQLite reads a row's whole job to reach stored_at, so a scan
# of every row would read the whole file while it locks out other processes.
_PURGE = """
DELETE FROM jobs WHERE rowid < ifnull(
    (SELECT rowid FROM jobs WHERE stored_at >= ? ORDER BY rowid LIMIT 1),
    9223372036854775807
)"""


def _env_seconds(name: str, default: float) -> float:
    """
    Return an environment variable as seconds, or ``default`` when it is unset or empty.

    A value that is not a finite positive number logs a warning and gives ``default`` too.
    """
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        seconds = float(raw)
    except ValueError:
        seconds = 0.0
    # float() also accepts NaN and infinity.
    if not math.isfinite(seconds) or seconds <= 0:
        logger.warning("%s=%r is not a positive number of seconds; using %.0f", name, raw, default)
        return default
    return seconds


def _default_path() -> Path | None:
    try:
        if override := os.environ.get("JOBRAKE_CACHE_PATH"):
            return Path(override).expanduser()
        match sys.platform:
            case "darwin":
                base = Path.home() / "Library" / "Caches"
            case "win32":
                base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            case _:
                base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    except RuntimeError:
        logger.warning(
            "cannot determine the home directory for the cache path; cache disabled. "
            "Set JOBRAKE_CACHE_PATH to an absolute path"
        )
        return None
    return base / "jobrake" / "jobrake.sqlite3"


def _locked(error: Exception) -> bool:
    """Return whether SQLite refused a statement because another connection held a lock too long."""
    # Extended codes such as SQLITE_BUSY_SNAPSHOT carry their primary code in the low byte
    # (https://sqlite.org/rescode.html).
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _record(stored: str) -> JobDict | None:
    """Return a stored record, or None if it no longer fits ``JobDict``."""
    try:
        return make_job(**json.loads(stored))
    except TypeError:
        return None


class Cache:
    """
    Store whole ``JobDict`` records in one SQLite table, keyed by site and posting ID.

    A row stays fresh for ``ttl`` seconds, and opening the cache deletes expired rows.
    Each row read passes through ``make_job``, so a row it rejects (such as one with obsolete
    fields or wrong value types) counts as a miss and is replaced on the next fetch.
    A storage or decoding failure logs one warning with the path and disables this instance,
    so callers see misses and keep fetching. If another connection holds the database locked past
    SQLite's busy timeout, the cache is skipped for ``LOCK_PAUSE`` seconds.
    Threads can share one instance.

    Attributes:
        path: SQLite database path, or ``None`` if no home directory could be resolved.
        ttl: Seconds a row remains fresh.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        """
        Take the row lifetime from ``JOBRAKE_CACHE_TTL``, falling back to ``TTL``.

        An omitted ``path`` selects ``JOBRAKE_CACHE_PATH`` or the platform user-cache directory.
        The database opens on first use.
        """
        self.ttl = _env_seconds("JOBRAKE_CACHE_TTL", TTL)
        self.path = Path(path) if path else _default_path()
        # A program can run one event loop per thread, and they all use one connection. The lock is
        # reentrant because a failed get or put calls close.
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._broken = self.path is None
        self._paused_until = -math.inf  # time.monotonic() before which a lock skips the cache

    def _connect(self) -> sqlite3.Connection | None:
        if self._broken or self.path is None or time.monotonic() < self._paused_until:
            return None
        if self._conn is not None:
            return self._conn
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Allow short commits without blocking the event loop for SQLite's default five seconds.
            self._conn = sqlite3.connect(self.path, timeout=0.05, check_same_thread=False)
            self._conn.execute(_SCHEMA)
            self._conn.execute(_PURGE, (time.time() - self.ttl,))
            self._conn.commit()
        except (sqlite3.Error, OSError) as error:
            self._fail(error)
        return self._conn

    def close(self) -> None:
        """Close the SQLite connection. A working cache reopens it on the next read or write."""
        with self._lock:
            if self._conn is not None:
                conn, self._conn = self._conn, None
                conn.close()

    def _fail(self, error: Exception) -> None:
        if not _locked(error):
            self._give_up(error)
            return
        # Closing rolls back this call's transaction, and the first read or write after the pause
        # opens the database again.
        self.close()
        self._paused_until = time.monotonic() + LOCK_PAUSE
        logger.warning(
            "cache %s is locked by another connection, so jobrake skips it for %d seconds",
            self.path,
            LOCK_PAUSE,
        )

    def _give_up(self, error: Exception) -> None:
        self._broken = True
        self.close()
        logger.warning(
            "cache disabled (%s): %s. Delete that file if it is damaged, or set "
            "JOBRAKE_CACHE_PATH to another path",
            self.path,
            error,
        )

    def get(self, site: str, ids: Iterable[str]) -> dict[str, JobDict]:
        """
        Read the fresh records of one site for the requested posting IDs.

        A row ``make_job`` rejects is left out, and the count of rejected rows logs at DEBUG.
        Returns an empty dict if another connection holds a lock or during the pause after one.
        Any other storage or decoding failure also returns an empty dict and disables the cache.
        """
        ids = list(dict.fromkeys(ids))
        with self._lock:
            conn = self._connect()
            if conn is None or not ids:
                return {}
            try:
                # Pass IDs as one JSON parameter to stay below SQLite's variable limit.
                # json_each is built in since SQLite 3.38.0 (https://sqlite.org/json1.html),
                # and STRICT tables require 3.37.0.
                rows = conn.execute(
                    "SELECT id, job FROM jobs"
                    " WHERE site = ? AND id IN (SELECT value FROM json_each(?)) AND stored_at >= ?",
                    [site, json.dumps(ids), time.time() - self.ttl],
                ).fetchall()
                records = {posting_id: _record(stored) for posting_id, stored in rows}
            except (ValueError, sqlite3.Error) as error:
                self._fail(error)
                return {}
        found = {posting_id: record for posting_id, record in records.items() if record}
        if rejected := len(records) - len(found):
            rows = f"{rejected} {'row' if rejected == 1 else 'rows'}"
            logger.debug(
                "cache: %s for %s did not fit JobDict and will be fetched again",
                rows,
                site_name(site),
            )
        return found

    def put(self, jobs: Iterable[JobDict]) -> None:
        """
        Store records, each under its own site and ID, replacing an older row.

        Skips the write if another connection holds a lock or during the pause after one; any other
        storage or serialization failure disables the cache.
        """
        with self._lock:
            conn = self._connect()
            if conn is None:
                return
            try:
                now = time.time()
                conn.executemany(
                    "INSERT OR REPLACE INTO jobs (site, id, job, stored_at) VALUES (?, ?, ?, ?)",
                    (
                        (job["site"], job["id"], json.dumps(job, ensure_ascii=False), now)
                        for job in jobs
                    ),
                )
                conn.commit()
            except (sqlite3.Error, TypeError, ValueError) as error:
                self._fail(error)


def __getattr__(name: str) -> Cache:
    # One cache per process, built when a fetch first reads ``CACHE``. Its environment settings are
    # read at that moment, so importing jobrake neither reads them nor warns about them.
    if name == "CACHE":
        # setdefault keeps the first cache when several threads get here at once.
        return globals().setdefault("CACHE", Cache())
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
