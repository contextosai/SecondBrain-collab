"""Daemon worker abstractions and three built-in workers.

Each worker implements a single ``tick()`` method that runs once per
supervisor pass. Workers are isolated: an exception in one never stops
the supervisor from running the next worker on the same tick. Each
worker produces a short ``dict`` of telemetry that the supervisor folds
into :class:`WorkerStats` and surfaces via the heartbeat file.

Built-in workers (ship on by default):

* :class:`SweeperWorker` — wraps :func:`sweep_orphan_sessions` on a
  fractional schedule (every ``run_every_ticks`` ticks, default 6 →
  once per minute at a 10 s tick).
* :class:`TaskQueueWorker` — drains the :class:`LocalTaskQueue` by
  dispatching each claimed task to a ``handlers`` map keyed on task
  ``kind``. Handlers are plain callables: ``(TaskRecord) -> dict``.
* :class:`HarnessRefreshWorker` — re-probes installed coding-CLI
  harnesses every ``run_every_ticks`` ticks (default 30 → ~5 min) so
  stale registry data doesn't trick the dispatcher.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from brain.daemon.task_queue import LocalTaskQueue, TaskRecord

logger = logging.getLogger(__name__)


@dataclass
class DaemonContext:
    """Per-tick shared state handed to every worker."""

    tick_number: int
    started_at: float
    shutting_down: bool = False


class DaemonWorker(Protocol):
    """Protocol every daemon worker implements."""

    name: str

    def tick(self, ctx: DaemonContext) -> dict[str, Any]:
        """Run one pass; return a small telemetry dict (goes into heartbeat)."""
        ...


# ---------------------------------------------------------------------------
# Shared mixin — "run every N ticks" scheduling
# ---------------------------------------------------------------------------


class _FractionalScheduleMixin:
    """Skip ticks based on ``run_every_ticks`` and a phase offset.

    Built-in workers use this so a 10-second supervisor tick can host
    cheap per-tick workers alongside heavy per-minute ones.
    """

    run_every_ticks: int = 1
    phase: int = 0  # tick number mod run_every_ticks

    def _should_run(self, ctx: DaemonContext) -> bool:
        if self.run_every_ticks <= 1:
            return True
        return (ctx.tick_number % self.run_every_ticks) == (self.phase % self.run_every_ticks)


# ---------------------------------------------------------------------------
# SweeperWorker
# ---------------------------------------------------------------------------


class SweeperWorker(_FractionalScheduleMixin):
    """Run :func:`sweep_orphan_sessions` periodically."""

    name = "sweeper"

    def __init__(
        self,
        *,
        run_every_ticks: int = 6,
        queued_timeout_s: int = 300,
        heartbeat_timeout_s: int = 9000,
        notify: bool = True,
    ) -> None:
        self.run_every_ticks = max(1, run_every_ticks)
        self._queued_timeout_s = queued_timeout_s
        self._heartbeat_timeout_s = heartbeat_timeout_s
        self._notify = notify

    def tick(self, ctx: DaemonContext) -> dict[str, Any]:
        if not self._should_run(ctx):
            return {"skipped": True, "reason": "not scheduled this tick"}
        try:
            from brain.background_sessions.store import BackgroundSessionStore
            from brain.background_sessions.sweeper import sweep_orphan_sessions
            from brain.config import get_settings

            settings = get_settings()
            store = BackgroundSessionStore(settings.paths.db_path)
            report = sweep_orphan_sessions(
                store,
                queued_timeout_s=self._queued_timeout_s,
                heartbeat_timeout_s=self._heartbeat_timeout_s,
                notify=self._notify,
            )
            return {
                "scanned": report.scanned,
                "swept": report.swept_count,
                "skipped_alive": len(report.skipped_alive),
            }
        except Exception as exc:  # noqa: BLE001 — isolated; supervisor catches above too
            logger.exception("SweeperWorker tick failed")
            return {"error": str(exc)}


# ---------------------------------------------------------------------------
# TaskQueueWorker
# ---------------------------------------------------------------------------


TaskHandler = Callable[[TaskRecord], dict[str, Any]]


class TaskQueueWorker:
    """Drain the local task queue by dispatching tasks to registered handlers.

    ``handlers`` maps ``kind`` strings → callables. On each tick the
    worker claims up to ``max_per_tick`` eligible tasks (in priority
    order), runs the matching handler, and marks the task
    ``completed`` or ``failed``.

    Handlers that raise have their exception caught and captured in the
    task's ``last_error`` — the failed task is retried if ``attempts <
    max_attempts`` (default backoff 30 s).
    """

    name = "task_queue"

    def __init__(
        self,
        *,
        handlers: dict[str, TaskHandler] | None = None,
        queue: LocalTaskQueue | None = None,
        max_per_tick: int = 5,
        retry_backoff_seconds: float = 30.0,
        worker_id: str = "daemon",
    ) -> None:
        self._handlers = dict(handlers or {})
        self._queue = queue
        self._max_per_tick = max(1, max_per_tick)
        self._retry_backoff_seconds = retry_backoff_seconds
        self._worker_id = worker_id

    @property
    def queue(self) -> LocalTaskQueue:
        if self._queue is None:
            self._queue = LocalTaskQueue()
        return self._queue

    def register(self, kind: str, handler: TaskHandler) -> None:
        """Register a handler at runtime."""
        self._handlers[kind] = handler

    def tick(self, ctx: DaemonContext) -> dict[str, Any]:
        claimed = 0
        completed = 0
        failed = 0
        unknown = 0

        q = self.queue
        # Reclaim anything stuck in 'claimed' on startup — handles crashes
        if ctx.tick_number == 0:
            q.reclaim_stuck()

        kinds = list(self._handlers.keys()) if self._handlers else None

        for _ in range(self._max_per_tick):
            if ctx.shutting_down:
                break
            task = q.claim_next(self._worker_id, kinds=kinds)
            if task is None:
                break
            claimed += 1
            handler = self._handlers.get(task.kind)
            if handler is None:
                unknown += 1
                q.fail(
                    task.task_id,
                    error=f"no handler registered for kind={task.kind!r}",
                )
                failed += 1
                continue
            q.mark_running(task.task_id)
            try:
                result = handler(task) or {}
                if not isinstance(result, dict):
                    result = {"value": result}
                q.complete(task.task_id, result=result)
                completed += 1
            except Exception as exc:  # noqa: BLE001
                logger.exception("TaskQueueWorker handler %r failed", task.kind)
                q.fail(
                    task.task_id,
                    error=f"{type(exc).__name__}: {exc}",
                    retry_in_seconds=self._retry_backoff_seconds,
                )
                failed += 1

        return {
            "claimed": claimed,
            "completed": completed,
            "failed": failed,
            "unknown_kind": unknown,
        }


# ---------------------------------------------------------------------------
# HarnessRefreshWorker
# ---------------------------------------------------------------------------


class HarnessRefreshWorker(_FractionalScheduleMixin):
    """Periodically re-probe installed coding-agent CLIs.

    Keeps the in-memory registry snapshot fresh so the dispatcher (and
    ``sb harness list``-like introspection) doesn't hand a stale
    version string to callers.
    """

    name = "harness_refresh"

    def __init__(self, *, run_every_ticks: int = 30) -> None:
        self.run_every_ticks = max(1, run_every_ticks)
        self._last_snapshot: list[dict[str, Any]] = []

    def tick(self, ctx: DaemonContext) -> dict[str, Any]:
        if not self._should_run(ctx):
            return {"skipped": True, "reason": "not scheduled this tick"}
        try:
            from brain.superpowers.harness_router import probe_extended

            start = time.time()
            infos = probe_extended(include_probe_only=True)
            self._last_snapshot = [info.to_dict() for info in infos]
            installed = [info.id for info in infos if info.installed]
            return {
                "scanned": len(infos),
                "installed": installed,
                "probe_ms": round((time.time() - start) * 1000, 2),
            }
        except Exception as exc:  # noqa: BLE001
            logger.exception("HarnessRefreshWorker tick failed")
            return {"error": str(exc)}

    @property
    def last_snapshot(self) -> list[dict[str, Any]]:
        return list(self._last_snapshot)
