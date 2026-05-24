"""Safety utilities for scheduled / recurring agent work.

Any system that runs jobs on a clock — cron-like routines, periodic
ingest sweeps, background reconciliation — needs a small, consistent
set of guarantees:

* **Only one tick at a time.** When two processes race the same
  schedule (e.g. an old CLI invocation overlaps the new one) they
  must not double-fire. :class:`FileLock` is a tiny advisory-lock
  wrapper around ``fcntl`` that returns ``False`` when contended
  rather than blocking forever — perfect for ``.tick.lock`` files.
* **Catchup is bounded.** When the system was asleep through three
  fires of a 1-minute job, you do not want to replay all three at
  once. :func:`catchup_window_s` clamps the look-back to a sensible
  multiple of the period, with a hard ceiling.
* **Runaway jobs get killed.** A scheduled agent that hangs in a
  tool call must not monopolise the scheduler.
  :func:`run_with_hard_timeout` wraps a coroutine in
  ``asyncio.wait_for`` semantics with explicit ``Task.cancel`` so
  even uncooperative jobs get the message.

All three helpers are intentionally tiny and dependency-free so any
scheduling layer (routines, cron, RemoteTrigger handlers) can adopt
them piecemeal.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any, Awaitable

logger = logging.getLogger(__name__)


__all__ = [
    "FileLock",
    "FileLockError",
    "catchup_window_s",
    "run_with_hard_timeout",
]


# ---------------------------------------------------------------------------
# FileLock
# ---------------------------------------------------------------------------


class FileLockError(RuntimeError):
    """Raised on filesystem / platform errors that prevent locking."""


class FileLock:
    """Cross-process advisory lock backed by a file.

    Designed for one specific use-case: cron-style tick deduplication.
    You want to say "if this lock is taken, bail — another tick is in
    progress". You do *not* want to wait for it.

    Usage::

        with FileLock("/var/run/sb/cron.tick.lock") as lock:
            if not lock.acquired:
                return  # another tick is running
            do_the_work()

    On non-POSIX systems (no ``fcntl``) acquisition silently
    succeeds and ``acquired`` is always True. The locking path then
    needs to be guarded by some other means; we document this rather
    than fake an emulation that could deadlock or corrupt state.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._fd: int | None = None
        self.acquired: bool = False

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, *_exc) -> None:
        self.release()

    # ------------------------------------------------------------------

    def acquire(self) -> bool:
        """Try once to acquire the lock; return True on success."""

        if self.acquired:
            return True

        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise FileLockError(
                f"failed to ensure parent directory for {self._path}: {exc}"
            ) from exc
        try:
            # O_RDWR | O_CREAT keeps the file across processes; we don't
            # truncate so an existing flock is preserved if some other
            # process still holds it via a different fd.
            self._fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            raise FileLockError(f"failed to open lock file {self._path}: {exc}") from exc

        if sys.platform == "win32":  # pragma: no cover - POSIX-only behaviour
            # No reliable cross-process advisory lock on Windows without
            # extra deps; report acquired=True and let the caller guard
            # against double-firing some other way.
            self.acquired = True
            return True

        try:
            import fcntl

            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.acquired = True
            return True
        except BlockingIOError:
            # Someone else holds the lock — release the fd so we don't
            # leak file descriptors on tight retry loops.
            self._safe_close()
            self.acquired = False
            return False
        except OSError as exc:
            self._safe_close()
            raise FileLockError(f"flock failed on {self._path}: {exc}") from exc

    def release(self) -> None:
        if self._fd is None:
            return
        if self.acquired and sys.platform != "win32":  # pragma: no cover
            try:
                import fcntl

                fcntl.flock(self._fd, fcntl.LOCK_UN)
            except OSError:  # silent-ok: best-effort release
                pass
        self._safe_close()
        self.acquired = False

    def _safe_close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


# ---------------------------------------------------------------------------
# Catchup window
# ---------------------------------------------------------------------------


DEFAULT_MIN_CATCHUP_S = 120.0  # 2min
DEFAULT_MAX_CATCHUP_S = 7200.0  # 2h


def catchup_window_s(
    period_s: float,
    *,
    min_s: float = DEFAULT_MIN_CATCHUP_S,
    max_s: float = DEFAULT_MAX_CATCHUP_S,
) -> float:
    """Return the catchup look-back for a job that fires every *period_s*.

    The intent is "if the scheduler was asleep, replay missed fires
    that landed inside this look-back window — but no further". The
    default heuristic is half the period (so fires older than half a
    cycle ago are forfeited) clamped to ``[min_s, max_s]``.

    Edge cases:
        * ``period_s <= 0`` returns ``min_s`` — degenerate periods
          shouldn't cause unbounded catchup.
        * ``min_s > max_s`` raises ``ValueError`` to catch caller
          configuration mistakes early.
    """

    if min_s > max_s:
        raise ValueError(f"min_s ({min_s}) must be <= max_s ({max_s}) for catchup window")
    if period_s <= 0:
        return float(min_s)
    candidate = float(period_s) / 2.0
    return max(min_s, min(max_s, candidate))


# ---------------------------------------------------------------------------
# Hard timeout
# ---------------------------------------------------------------------------


class _TimeoutSentinel:
    """Singleton-style marker for timeout returns."""


_TIMEOUT_DEFAULT = _TimeoutSentinel()


async def run_with_hard_timeout(
    coro: Awaitable[Any],
    seconds: float,
    *,
    default: Any = _TIMEOUT_DEFAULT,
    cancel_on_timeout: bool = True,
) -> Any:
    """Await *coro* with a hard cancellation after *seconds*.

    On timeout the running task is cancelled (so even uncooperative
    coroutines see a ``CancelledError``) and *default* is returned.
    If no *default* is supplied, :class:`TimeoutError` is raised.

    Args:
        coro: Any awaitable. Bare coroutines and ``asyncio.Task``s
            are both accepted.
        seconds: Maximum time to wait before pulling the plug.
        default: Sentinel return when timeout fires; raises
            ``TimeoutError`` when omitted.
        cancel_on_timeout: Whether to actively cancel the underlying
            task on timeout (default True). Disable if the caller is
            handling cancellation separately.
    """

    if seconds <= 0:
        # Treat non-positive timeouts as "fire immediately" — match
        # asyncio.wait_for's behaviour rather than block forever.
        if isinstance(coro, asyncio.Task):
            if cancel_on_timeout:
                coro.cancel()
        else:
            # Close the raw coroutine so asyncio doesn't emit a
            # "coroutine was never awaited" warning at GC time.
            try:
                coro.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001  # silent-ok: best-effort
                pass
        if isinstance(default, _TimeoutSentinel):
            raise TimeoutError("non-positive timeout fires immediately")
        return default

    task: asyncio.Task[Any]
    if isinstance(coro, asyncio.Task):
        task = coro
    else:
        task = asyncio.ensure_future(coro)

    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=seconds)
    except asyncio.TimeoutError:
        if cancel_on_timeout and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, BaseException):  # noqa: BLE001
                pass
        if isinstance(default, _TimeoutSentinel):
            raise TimeoutError(f"coroutine exceeded {seconds:.3f}s hard timeout")
        return default
