"""Tests for brain.kernel.scheduler_safety."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from brain.kernel.scheduler_safety import (
    DEFAULT_MAX_CATCHUP_S,
    DEFAULT_MIN_CATCHUP_S,
    FileLock,
    FileLockError,
    catchup_window_s,
    run_with_hard_timeout,
)


# ---------------------------------------------------------------------------
# FileLock
# ---------------------------------------------------------------------------


_POSIX = sys.platform != "win32"


class TestFileLockSinglePid:
    def test_acquire_and_release(self, tmp_path: Path):
        path = tmp_path / "tick.lock"
        with FileLock(path) as lock:
            assert lock.acquired is True
        # After exit, acquired is False and the file remains.
        assert path.exists()

    def test_release_idempotent(self, tmp_path: Path):
        lock = FileLock(tmp_path / "x.lock")
        lock.acquire()
        lock.release()
        lock.release()  # safe no-op
        assert lock.acquired is False

    def test_double_acquire_returns_true(self, tmp_path: Path):
        lock = FileLock(tmp_path / "y.lock")
        assert lock.acquire() is True
        assert lock.acquire() is True
        lock.release()

    def test_lock_directory_created(self, tmp_path: Path):
        nested = tmp_path / "a" / "b" / "tick.lock"
        with FileLock(nested) as lock:
            assert lock.acquired is True
        assert nested.exists()


@pytest.mark.skipif(not _POSIX, reason="POSIX flock semantics required")
class TestFileLockCrossProcess:
    """Use a subprocess to prove the lock is honoured across processes."""

    def test_contended_acquire_returns_false(self, tmp_path: Path):
        path = tmp_path / "race.lock"
        with FileLock(path) as held:
            assert held.acquired

            # Subprocess tries to acquire the same lock — must report False.
            script = textwrap.dedent(
                f"""
                import sys
                sys.path.insert(0, {str(Path.cwd())!r})
                from brain.kernel.scheduler_safety import FileLock
                lock = FileLock({str(path)!r})
                acquired = lock.acquire()
                lock.release()
                print("ACQUIRED" if acquired else "BUSY")
                """
            ).strip()
            result = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                check=True,
            )
            assert "BUSY" in result.stdout

        # After we release, a fresh subprocess can acquire.
        result2 = subprocess.run(
            [
                sys.executable,
                "-c",
                textwrap.dedent(
                    f"""
                    import sys
                    sys.path.insert(0, {str(Path.cwd())!r})
                    from brain.kernel.scheduler_safety import FileLock
                    lock = FileLock({str(path)!r})
                    acquired = lock.acquire()
                    lock.release()
                    print("ACQUIRED" if acquired else "BUSY")
                    """
                ).strip(),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "ACQUIRED" in result2.stdout


class TestFileLockErrors:
    def test_unreadable_parent_raises(self, tmp_path: Path):
        # Parent is a *file*, not a directory — mkdir will fail.
        blocker = tmp_path / "not_a_dir"
        blocker.write_text("x", encoding="utf-8")
        with pytest.raises(FileLockError):
            FileLock(blocker / "child.lock").acquire()


# ---------------------------------------------------------------------------
# catchup_window_s
# ---------------------------------------------------------------------------


class TestCatchupWindow:
    def test_default_is_half_period(self):
        assert catchup_window_s(3600) == 1800.0

    def test_clamps_below_min(self):
        # 60s period halves to 30s — below the 120s floor.
        assert catchup_window_s(60) == DEFAULT_MIN_CATCHUP_S

    def test_clamps_above_max(self):
        # 24h period halves to 12h — above the 2h ceiling.
        assert catchup_window_s(86_400) == DEFAULT_MAX_CATCHUP_S

    def test_zero_period_returns_min(self):
        assert catchup_window_s(0) == DEFAULT_MIN_CATCHUP_S
        assert catchup_window_s(-10) == DEFAULT_MIN_CATCHUP_S

    def test_custom_bounds_respected(self):
        assert catchup_window_s(10_000, min_s=30, max_s=600) == 600
        assert catchup_window_s(30, min_s=10, max_s=600) == 15

    def test_invalid_bounds_raises(self):
        with pytest.raises(ValueError):
            catchup_window_s(60, min_s=100, max_s=10)


# ---------------------------------------------------------------------------
# run_with_hard_timeout
# ---------------------------------------------------------------------------


class TestHardTimeout:
    @pytest.mark.asyncio
    async def test_completes_within_timeout(self):
        async def quick() -> int:
            await asyncio.sleep(0)
            return 42

        result = await run_with_hard_timeout(quick(), 1.0)
        assert result == 42

    @pytest.mark.asyncio
    async def test_timeout_returns_default(self):
        async def slow() -> int:
            await asyncio.sleep(5.0)
            return 99

        result = await run_with_hard_timeout(slow(), 0.05, default="bailed")
        assert result == "bailed"

    @pytest.mark.asyncio
    async def test_timeout_raises_when_no_default(self):
        async def slow() -> None:
            await asyncio.sleep(5.0)

        with pytest.raises(TimeoutError):
            await run_with_hard_timeout(slow(), 0.05)

    @pytest.mark.asyncio
    async def test_uncooperative_coro_still_cancelled(self):
        # Coroutine that tries to swallow CancelledError briefly.
        async def stubborn() -> None:
            for _ in range(10):
                try:
                    await asyncio.sleep(1.0)
                except asyncio.CancelledError:
                    # First cancellation: swallow once.
                    await asyncio.sleep(0)
                    raise

        with pytest.raises(TimeoutError):
            await run_with_hard_timeout(stubborn(), 0.05)

    @pytest.mark.asyncio
    async def test_can_accept_existing_task(self):
        async def quick() -> str:
            return "ok"

        task = asyncio.ensure_future(quick())
        result = await run_with_hard_timeout(task, 1.0)
        assert result == "ok"

    @pytest.mark.asyncio
    async def test_zero_timeout_fires_immediately(self):
        async def slow() -> None:
            await asyncio.sleep(1.0)

        with pytest.raises(TimeoutError):
            await run_with_hard_timeout(slow(), 0)

    @pytest.mark.asyncio
    async def test_negative_timeout_returns_default(self):
        async def slow() -> None:
            await asyncio.sleep(1.0)

        result = await run_with_hard_timeout(slow(), -1.0, default="def")
        assert result == "def"

    @pytest.mark.asyncio
    async def test_cancel_on_timeout_false_leaves_task_running(self):
        ran_to_completion = asyncio.Event()

        async def slow_but_finishes() -> str:
            try:
                await asyncio.sleep(0.05)
            finally:
                ran_to_completion.set()
            return "done"

        result = await run_with_hard_timeout(
            slow_but_finishes(),
            0.01,
            default="early",
            cancel_on_timeout=False,
        )
        assert result == "early"
        # Drain — the underlying task should eventually run to completion.
        await asyncio.sleep(0.1)
        assert ran_to_completion.is_set()
