"""Registry for long-running background tasks with completion callbacks.

Agents and adapters frequently kick off work that should outlive the
turn that started it: a slow shell command, a deferred ingest, a
background scrape, an experimental retraining job. The kernel needs
a small, opinionated registry for this:

* **Launch** an ``asyncio.Coroutine`` under a stable label, get back
  a :class:`BackgroundTask` handle.
* **Notify on completion** via ``on_complete`` / ``on_error``
  callbacks — fired exactly once when the task settles. Useful for
  sending a chat message back to the user when a long job finishes.
* **Query status** — pending / running / completed / failed /
  cancelled — without awaiting.
* **Cancel** an in-flight task by label.
* **List** active and recently-completed tasks for UI surfaces.

The registry is intentionally minimal — no priority queues, no fancy
scheduling. It owns the bookkeeping (state, started_at, ended_at,
result, exception) and fires callbacks on the loop the task lives on.

Recently-completed tasks are retained in a small ring buffer so the
chat runtime can render a "finished while you were typing" notice
without missing a result that completed between polls.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Coroutine

logger = logging.getLogger(__name__)


__all__ = [
    "BackgroundTask",
    "BackgroundTaskRegistry",
    "DuplicateTaskError",
    "TaskState",
    "TaskUnknown",
]


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------


class TaskState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


# Callback signatures.
OnCompleteFn = Callable[["BackgroundTask"], None | Awaitable[None]]
OnErrorFn = Callable[["BackgroundTask", BaseException], None | Awaitable[None]]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class DuplicateTaskError(RuntimeError):
    """Raised on attempt to launch a task with an in-use label."""


class TaskUnknown(KeyError):
    """Raised on lookup / cancel of a label the registry does not know."""


# ---------------------------------------------------------------------------
# Task handle
# ---------------------------------------------------------------------------


@dataclass
class BackgroundTask:
    """Handle for one launched background task."""

    task_id: str
    label: str
    state: TaskState = TaskState.PENDING
    started_at: float = 0.0
    ended_at: float = 0.0
    result: Any = None
    error: BaseException | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    _asyncio_task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def duration_s(self) -> float:
        if self.ended_at and self.started_at:
            return max(0.0, self.ended_at - self.started_at)
        if self.started_at:
            return max(0.0, time.monotonic() - self.started_at)
        return 0.0

    @property
    def is_settled(self) -> bool:
        return self.state in (
            TaskState.COMPLETED,
            TaskState.FAILED,
            TaskState.CANCELLED,
        )


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class BackgroundTaskRegistry:
    """Manage labelled async tasks with completion callbacks.

    Construct one per process / chat-runtime instance — *not* one
    per request. The registry holds references to in-flight
    :class:`asyncio.Task` objects so they don't get garbage-collected
    out from under the loop.

    Args:
        history_size: How many recently-settled tasks to retain in
            the ring buffer so late pollers can still observe them.
            Older tasks are evicted in FIFO order.
    """

    def __init__(self, *, history_size: int = 32) -> None:
        self._active: dict[str, BackgroundTask] = {}
        self._history: deque[BackgroundTask] = deque(maxlen=max(1, int(history_size)))
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Launch
    # ------------------------------------------------------------------

    def launch(
        self,
        coro: Coroutine[Any, Any, Any],
        *,
        label: str | None = None,
        on_complete: OnCompleteFn | None = None,
        on_error: OnErrorFn | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> BackgroundTask:
        """Schedule *coro* on the running event loop.

        Returns immediately with a :class:`BackgroundTask` handle.
        Callbacks fire exactly once when the task settles. Callbacks
        may be sync or async. Exceptions inside callbacks are logged
        but never propagate out — a buggy notifier must not strand
        the task in an inconsistent state.

        Raises:
            DuplicateTaskError: if *label* is provided and already in use.
            RuntimeError: if no running event loop is available.
        """

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError as exc:
            # We deliberately don't auto-create a loop here — the kernel
            # may be embedded in a host that owns its own loop policy.
            coro.close()
            raise RuntimeError(
                "BackgroundTaskRegistry.launch requires a running event loop"
            ) from exc

        task_id = uuid.uuid4().hex
        label = label or f"task-{task_id[:8]}"

        if label in self._active:
            # Close the coroutine to avoid the "coroutine was never
            # awaited" warning that asyncio emits at GC time.
            coro.close()
            raise DuplicateTaskError(f"task label {label!r} already running")

        task_handle = BackgroundTask(
            task_id=task_id,
            label=label,
            state=TaskState.RUNNING,
            started_at=time.monotonic(),
            metadata=dict(metadata or {}),
        )

        # Schedule the user-supplied coroutine directly. asyncio.Task
        # takes ownership immediately so cancelling before the first
        # loop turn doesn't trigger "coroutine was never awaited"
        # warnings.
        asyncio_task = loop.create_task(coro, name=label)
        task_handle._asyncio_task = asyncio_task

        def _on_done(t: asyncio.Task) -> None:
            self._finalise(task_handle, t, on_complete, on_error, loop)

        asyncio_task.add_done_callback(_on_done)
        self._active[label] = task_handle
        return task_handle

    # ------------------------------------------------------------------
    # Settlement
    # ------------------------------------------------------------------

    def _finalise(
        self,
        handle: BackgroundTask,
        asyncio_task: asyncio.Task,
        on_complete: OnCompleteFn | None,
        on_error: OnErrorFn | None,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        handle.ended_at = time.monotonic()
        if asyncio_task.cancelled():
            handle.state = TaskState.CANCELLED
        else:
            exc = asyncio_task.exception()
            if exc is not None:
                handle.state = TaskState.FAILED
                handle.error = exc
            else:
                handle.state = TaskState.COMPLETED
                try:
                    handle.result = asyncio_task.result()
                except BaseException as result_exc:  # noqa: BLE001
                    # Should be unreachable given the exception() check
                    # above, but guard anyway.
                    handle.state = TaskState.FAILED
                    handle.error = result_exc

        # Move from active to history.
        self._active.pop(handle.label, None)
        self._history.append(handle)

        # Fire callbacks last; their failure must not change task state.
        if handle.state in (TaskState.COMPLETED, TaskState.CANCELLED) and on_complete:
            self._invoke_callback(on_complete, handle, loop)
        if handle.state == TaskState.FAILED and on_error:
            err = handle.error or RuntimeError("unknown")
            self._invoke_callback(on_error, handle, loop, error=err)

    def _invoke_callback(
        self,
        cb: Callable[..., Any],
        handle: BackgroundTask,
        loop: asyncio.AbstractEventLoop,
        *,
        error: BaseException | None = None,
    ) -> None:
        try:
            result = cb(handle, error) if error is not None else cb(handle)
        except Exception:  # noqa: BLE001
            logger.exception(
                "background-task callback raised for label=%s state=%s",
                handle.label,
                handle.state.value,
            )
            return
        if asyncio.iscoroutine(result):
            # Schedule on the loop and protect against unawaited-coroutine.
            schedule_task = loop.create_task(result, name=f"{handle.label}-cb")

            def _swallow(t: asyncio.Task) -> None:
                if t.cancelled() or t.exception() is None:
                    return
                logger.exception(
                    "background-task async callback failed for label=%s",
                    handle.label,
                    exc_info=t.exception(),
                )

            schedule_task.add_done_callback(_swallow)

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------

    def get(self, label: str) -> BackgroundTask | None:
        """Return the handle for *label* — active first, then history."""

        active = self._active.get(label)
        if active is not None:
            return active
        for entry in reversed(self._history):
            if entry.label == label:
                return entry
        return None

    def list_active(self) -> list[BackgroundTask]:
        return list(self._active.values())

    def list_history(self) -> list[BackgroundTask]:
        return list(self._history)

    def __contains__(self, label: object) -> bool:
        if not isinstance(label, str):
            return False
        return label in self._active or any(h.label == label for h in self._history)

    # ------------------------------------------------------------------
    # Cancel
    # ------------------------------------------------------------------

    async def cancel(self, label: str, *, wait: bool = True) -> BackgroundTask:
        """Cancel the task running under *label* (or raise TaskUnknown).

        When *wait* is True (default) this awaits the task's
        cancellation and returns the settled handle. When False, fires
        the cancel and returns the handle in its current (likely still
        ``running``) state — the done-callback will finalise it.
        """

        handle = self._active.get(label)
        if handle is None or handle._asyncio_task is None:
            raise TaskUnknown(label)
        handle._asyncio_task.cancel()
        if wait:
            try:
                await handle._asyncio_task
            except (asyncio.CancelledError, BaseException):  # noqa: BLE001
                # Whatever the task raises on cancel, we're done waiting.
                pass
        return handle
