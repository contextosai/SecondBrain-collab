"""SQLite connection helpers resilient to networked filesystems.

SecondBrain stores conversation history, execution logs, ledgers, and
caches in local SQLite databases. The default journal mode for these
stores is **WAL** (write-ahead log) — it gives best concurrency for
mixed read/write workloads and is the recommended mode for long-lived
agent processes.

WAL requires shared-memory mapping (the ``-wal`` and ``-shm`` sidecar
files) which is unsupported on many networked filesystems (NFS, SMB,
some FUSE mounts). On those filesystems an ``ATTACH``- or open-time
``PRAGMA journal_mode=WAL`` quietly succeeds but the *first transaction*
fails with ``OperationalError: database is locked`` or ``disk I/O
error: locking protocol``. Users running their vault from a network
share — common when SecondBrain is paired with Obsidian Sync, iCloud
Drive, or a corporate file share — hit this immediately.

:func:`open_sqlite_with_wal_fallback` tries WAL first; if the journal-
mode pragma fails (or returns anything other than ``"wal"``), it
silently falls back to ``DELETE`` journal mode and returns the
connection. Callers get the best mode their filesystem supports without
having to know which one that is.

This helper is *pure* — no kernel state, no global side effects — so it
is safe for any SQLite-backed module to adopt incrementally.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

__all__ = [
    "JournalMode",
    "SQLiteOpenResult",
    "open_sqlite_with_wal_fallback",
]


JournalMode = Literal["wal", "delete", "memory", "truncate", "persist", "off"]


@dataclass(slots=True, frozen=True)
class SQLiteOpenResult:
    """Outcome of :func:`open_sqlite_with_wal_fallback`."""

    connection: sqlite3.Connection
    journal_mode: JournalMode
    fell_back: bool
    """True iff WAL was requested but the helper had to downgrade."""


# Error fragments that indicate a filesystem locking issue rather than a
# logic bug. The set is intentionally broad — false positives just mean
# we open in DELETE mode, which is always correct (if slower).
_LOCKING_SIGNALS = (
    "locking protocol",
    "database is locked",
    "disk i/o error",
    "unable to open database file",
)


def _is_locking_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(signal in msg for signal in _LOCKING_SIGNALS)


def open_sqlite_with_wal_fallback(
    path: str | Path,
    *,
    preferred_mode: JournalMode = "wal",
    fallback_mode: JournalMode = "delete",
    timeout: float = 30.0,
    check_same_thread: bool = True,
    isolation_level: str | None = "",
) -> SQLiteOpenResult:
    """Open *path* with WAL journal mode, falling back to DELETE if needed.

    The connection is returned in :class:`SQLiteOpenResult` along with
    the journal mode that actually took effect and a ``fell_back`` flag
    so callers can surface a one-time warning.

    Args:
        path: Database path. ``":memory:"`` is accepted and short-circuits
            to ``memory`` journal mode.
        preferred_mode: Journal mode to try first. Defaults to ``wal``.
        fallback_mode: Journal mode to apply if the preferred mode fails
            on the host filesystem. Defaults to ``delete``.
        timeout: SQLite busy timeout in seconds.
        check_same_thread: Forwarded to :func:`sqlite3.connect`.
        isolation_level: Forwarded to :func:`sqlite3.connect`. The
            default ``""`` means "leave SQLite's auto-commit default
            alone"; pass ``None`` to opt into Python's autocommit mode.

    Notes:
        * The connection is *not* closed on fallback — fallback is a
          PRAGMA switch on the same connection, no reopen needed.
        * Any persistent ``-wal`` / ``-shm`` sidecar files left behind
          from a previous WAL session are left in place; SQLite will
          ignore them once the journal mode is DELETE.
    """

    path_str = str(path)
    connect_kwargs: dict = {
        "timeout": timeout,
        "check_same_thread": check_same_thread,
    }
    if isolation_level != "":
        connect_kwargs["isolation_level"] = isolation_level

    conn = sqlite3.connect(path_str, **connect_kwargs)

    # In-memory databases ignore journal mode pragmas; short-circuit.
    if path_str == ":memory:":
        return SQLiteOpenResult(conn, "memory", fell_back=False)

    # Try preferred mode first.
    try:
        applied = _set_journal_mode(conn, preferred_mode)
        if applied == preferred_mode:
            return SQLiteOpenResult(conn, applied, fell_back=False)
        logger.info(
            "sqlite_resilience: %s requested journal_mode=%s but engine reported %s; falling back to %s",
            path_str,
            preferred_mode,
            applied,
            fallback_mode,
        )
    except sqlite3.Error as exc:
        if not _is_locking_error(exc):
            raise
        logger.info(
            "sqlite_resilience: %s could not enable journal_mode=%s (%s); falling back to %s",
            path_str,
            preferred_mode,
            exc,
            fallback_mode,
        )

    applied = _set_journal_mode(conn, fallback_mode)
    return SQLiteOpenResult(conn, applied, fell_back=True)


def _set_journal_mode(conn: sqlite3.Connection, mode: JournalMode) -> JournalMode:
    """Apply ``PRAGMA journal_mode`` and return whatever SQLite reports."""

    cursor = conn.execute(f"PRAGMA journal_mode = {mode}")
    row = cursor.fetchone()
    cursor.close()
    if row is None:
        return mode
    # Some engines return the mode name in upper case; normalise.
    reported = str(row[0]).lower()
    return reported  # type: ignore[return-value]
