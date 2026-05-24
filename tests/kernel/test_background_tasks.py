"""Tests for brain.kernel.background_tasks."""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.background_tasks import (
    BackgroundTask,
    BackgroundTaskRegistry,
    DuplicateTaskError,
    TaskState,
    TaskUnknown,
)


async def _settle(reg: BackgroundTaskRegistry, label: str, *, max_iter: int = 50) -> BackgroundTask:
    """Drive the event loop until the named task is settled."""
    for _ in range(max_iter):
        h = reg.get(label)
        if h is not None and h.is_settled:
            return h
        await asyncio.sleep(0)
    raise AssertionError(f"task {label!r} did not settle within {max_iter} iterations")


# ---------------------------------------------------------------------------
# Launch / completion
# ---------------------------------------------------------------------------


class TestLaunchCompletion:
    @pytest.mark.asyncio
    async def test_basic_launch_and_complete(self):
        reg = BackgroundTaskRegistry()
        seen: list[BackgroundTask] = []

        async def work() -> int:
            await asyncio.sleep(0)
            return 42

        handle = reg.launch(
            work(),
            label="job",
            on_complete=lambda h: seen.append(h),
        )
        assert handle.state == TaskState.RUNNING

        settled = await _settle(reg, "job")
        assert settled is handle
        assert handle.state == TaskState.COMPLETED
        assert handle.result == 42
        assert handle.duration_s >= 0.0
        assert handle.is_settled
        # on_complete fired exactly once.
        assert seen == [handle]

    @pytest.mark.asyncio
    async def test_async_callback_is_awaited(self):
        reg = BackgroundTaskRegistry()
        seen: list[str] = []

        async def cb(h: BackgroundTask) -> None:
            await asyncio.sleep(0)
            seen.append(h.label)

        async def work() -> None:
            return None

        reg.launch(work(), label="cbtest", on_complete=cb)
        await _settle(reg, "cbtest")
        # Async callback is scheduled on the loop — drain a few more times.
        for _ in range(5):
            await asyncio.sleep(0)
        assert seen == ["cbtest"]

    @pytest.mark.asyncio
    async def test_on_error_fires_for_failures(self):
        reg = BackgroundTaskRegistry()
        errors: list[BaseException] = []

        async def boom() -> None:
            raise ValueError("nope")

        handle = reg.launch(
            boom(),
            label="boomjob",
            on_error=lambda h, exc: errors.append(exc),
        )
        await _settle(reg, "boomjob")
        assert handle.state == TaskState.FAILED
        assert isinstance(handle.error, ValueError)
        assert len(errors) == 1 and str(errors[0]) == "nope"

    @pytest.mark.asyncio
    async def test_on_complete_not_called_on_error(self):
        reg = BackgroundTaskRegistry()
        completions: list[str] = []

        async def boom() -> None:
            raise RuntimeError("x")

        reg.launch(
            boom(),
            label="boom2",
            on_complete=lambda h: completions.append(h.label),
            on_error=lambda h, exc: None,
        )
        await _settle(reg, "boom2")
        assert completions == []

    @pytest.mark.asyncio
    async def test_callback_exception_is_swallowed(self, caplog):
        reg = BackgroundTaskRegistry()

        def bad_cb(_h: BackgroundTask) -> None:
            raise RuntimeError("buggy notifier")

        async def work() -> str:
            return "ok"

        handle = reg.launch(work(), label="bad-cb", on_complete=bad_cb)
        await _settle(reg, "bad-cb")
        # Task itself still settled cleanly.
        assert handle.state == TaskState.COMPLETED
        assert handle.result == "ok"


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


class TestLabels:
    @pytest.mark.asyncio
    async def test_duplicate_label_rejected(self):
        reg = BackgroundTaskRegistry()

        async def slow() -> None:
            await asyncio.sleep(1.0)

        reg.launch(slow(), label="solo")
        with pytest.raises(DuplicateTaskError):
            reg.launch(slow(), label="solo")

    @pytest.mark.asyncio
    async def test_label_freed_after_settle(self):
        reg = BackgroundTaskRegistry()

        async def quick() -> None:
            return None

        reg.launch(quick(), label="reuse")
        await _settle(reg, "reuse")
        # After settle, label is no longer "active" — relaunch is OK.
        reg.launch(quick(), label="reuse")
        await _settle(reg, "reuse")

    @pytest.mark.asyncio
    async def test_auto_label_when_unspecified(self):
        reg = BackgroundTaskRegistry()

        async def work() -> int:
            return 1

        handle = reg.launch(work())
        assert handle.label.startswith("task-")
        await _settle(reg, handle.label)


# ---------------------------------------------------------------------------
# Inspection
# ---------------------------------------------------------------------------


class TestInspection:
    @pytest.mark.asyncio
    async def test_get_returns_active_then_history(self):
        reg = BackgroundTaskRegistry()

        async def quick() -> str:
            return "done"

        h = reg.launch(quick(), label="introspect")
        await _settle(reg, "introspect")
        looked_up = reg.get("introspect")
        assert looked_up is h
        assert looked_up.state == TaskState.COMPLETED

    @pytest.mark.asyncio
    async def test_contains_active_and_history(self):
        reg = BackgroundTaskRegistry()

        async def slow() -> None:
            await asyncio.sleep(1.0)

        reg.launch(slow(), label="live")
        assert "live" in reg
        assert "not-launched" not in reg
        # Non-string lookup safe.
        assert 42 not in reg  # type: ignore[operator]

    @pytest.mark.asyncio
    async def test_history_ring_buffer_evicts(self):
        reg = BackgroundTaskRegistry(history_size=2)

        async def noop() -> None:
            return None

        for i in range(5):
            reg.launch(noop(), label=f"j{i}")
            await _settle(reg, f"j{i}")

        history_labels = [h.label for h in reg.list_history()]
        assert len(history_labels) == 2
        assert history_labels == ["j3", "j4"]

    @pytest.mark.asyncio
    async def test_list_active_only_lists_running(self):
        reg = BackgroundTaskRegistry()

        async def quick() -> None:
            return None

        async def slow() -> None:
            await asyncio.sleep(0.5)

        reg.launch(quick(), label="q")
        reg.launch(slow(), label="s")
        await _settle(reg, "q")
        active = {h.label for h in reg.list_active()}
        assert "s" in active
        assert "q" not in active
        # Cleanup so the slow task doesn't leak past the test.
        await reg.cancel("s")


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------


class TestCancel:
    @pytest.mark.asyncio
    async def test_cancel_inflight(self):
        reg = BackgroundTaskRegistry()

        async def slow() -> None:
            await asyncio.sleep(5.0)

        reg.launch(slow(), label="cancel-me")
        handle = await reg.cancel("cancel-me")
        assert handle.state == TaskState.CANCELLED
        assert handle.is_settled

    @pytest.mark.asyncio
    async def test_cancel_unknown_raises(self):
        reg = BackgroundTaskRegistry()
        with pytest.raises(TaskUnknown):
            await reg.cancel("never-launched")

    @pytest.mark.asyncio
    async def test_cancel_no_wait_returns_immediately(self):
        reg = BackgroundTaskRegistry()

        async def slow() -> None:
            await asyncio.sleep(5.0)

        reg.launch(slow(), label="async-cancel")
        h = await reg.cancel("async-cancel", wait=False)
        assert h.label == "async-cancel"
        # Drain to let cancel propagate so the test doesn't leak a task.
        await _settle(reg, "async-cancel")
        assert h.state == TaskState.CANCELLED


# ---------------------------------------------------------------------------
# Loop requirement
# ---------------------------------------------------------------------------


class TestRequiresLoop:
    def test_launch_without_loop_raises(self):
        reg = BackgroundTaskRegistry()

        async def noop() -> None:
            return None

        with pytest.raises(RuntimeError):
            reg.launch(noop(), label="no-loop")


# ---------------------------------------------------------------------------
# BackgroundTask convenience
# ---------------------------------------------------------------------------


class TestBackgroundTaskHelpers:
    def test_duration_zero_when_never_started(self):
        h = BackgroundTask(task_id="x", label="x")
        assert h.duration_s == 0.0
        assert h.is_settled is False
