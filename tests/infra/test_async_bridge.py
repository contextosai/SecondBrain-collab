"""Tests for brain.utils.async_bridge — hardened async-to-sync bridging."""

from __future__ import annotations

import asyncio
import threading

import pytest

from brain.utils.async_bridge import (
    cleanup,
    collect_async_iter,
    resolve_maybe_awaitable,
    run_async,
    run_async_with_timeout,
)

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# run_async basics
# ---------------------------------------------------------------------------


class TestRunAsync:
    def test_simple_coroutine(self):
        async def greet():
            return "hello"

        assert run_async(greet()) == "hello"

    def test_non_awaitable_passthrough(self):
        assert run_async(42) == 42
        assert run_async("text") == "text"

    def test_coroutine_with_await(self):
        async def compute():
            await asyncio.sleep(0.01)
            return 100

        assert run_async(compute()) == 100

    def test_exception_propagation(self):
        async def fail():
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            run_async(fail())

    def test_from_worker_thread(self):
        results = []

        async def work():
            return threading.current_thread().name

        def worker():
            results.append(run_async(work()))

        t = threading.Thread(target=worker, name="test-worker")
        t.start()
        t.join()
        assert len(results) == 1
        assert results[0] == "test-worker"


# ---------------------------------------------------------------------------
# run_async_with_timeout
# ---------------------------------------------------------------------------


class TestRunAsyncWithTimeout:
    def test_completes_within_timeout(self):
        async def fast():
            return "done"

        assert run_async_with_timeout(fast(), timeout_s=5.0) == "done"

    def test_timeout_raises(self):
        async def slow():
            await asyncio.sleep(10)

        with pytest.raises(asyncio.TimeoutError):
            run_async_with_timeout(slow(), timeout_s=0.1)

    def test_non_awaitable_passthrough(self):
        assert run_async_with_timeout("direct", timeout_s=5.0) == "direct"


# ---------------------------------------------------------------------------
# collect_async_iter
# ---------------------------------------------------------------------------


class TestCollectAsyncIter:
    def test_collect_items(self):
        async def gen():
            for i in range(5):
                yield i

        items = collect_async_iter(gen())
        assert items == [0, 1, 2, 3, 4]

    def test_empty_iterator(self):
        async def gen():
            if False:
                yield None
            return

        items = collect_async_iter(gen())
        assert items == []

    def test_timeout_on_slow_iter(self):
        async def slow_gen():
            yield 1
            await asyncio.sleep(10)
            yield 2

        with pytest.raises(asyncio.TimeoutError):
            collect_async_iter(slow_gen(), timeout_s=0.2)


# ---------------------------------------------------------------------------
# resolve_maybe_awaitable
# ---------------------------------------------------------------------------


class TestResolveMaybeAwaitable:
    def test_resolves_awaitable(self):
        async def value():
            return 42

        assert resolve_maybe_awaitable(value()) == 42

    def test_returns_non_awaitable(self):
        assert resolve_maybe_awaitable("plain") == "plain"
        assert resolve_maybe_awaitable(None) is None
        assert resolve_maybe_awaitable(123) == 123


# ---------------------------------------------------------------------------
# cleanup
# ---------------------------------------------------------------------------


class TestCleanup:
    def test_cleanup_idempotent(self):
        # Should not raise even if called multiple times
        cleanup()
        cleanup()

    def test_loop_recreated_after_cleanup(self):
        cleanup()

        async def check():
            return "ok"

        assert run_async(check()) == "ok"


# ---------------------------------------------------------------------------
# Thread safety
# ---------------------------------------------------------------------------


class TestThreadSafety:
    def test_concurrent_async_calls(self):
        results = {}

        async def identify():
            await asyncio.sleep(0.01)
            return threading.current_thread().ident

        def worker(name):
            results[name] = run_async(identify())

        threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(results) == 4
        # Each worker thread gets its own identity
        assert all(v is not None for v in results.values())
