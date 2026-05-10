"""Hardened async-to-sync bridging utilities.

Provides persistent per-thread event loops to prevent "Event loop is closed"
errors when cached httpx/AsyncOpenAI/aiohttp clients try to clean up on a
dead loop during garbage collection.

Inspired by hermes-agent's model_tools.py async bridging strategy.

Usage::

    from brain.utils.async_bridge import run_async, run_async_with_timeout

    # Simple bridge
    result = run_async(some_coroutine())

    # With timeout
    result = run_async_with_timeout(slow_coroutine(), timeout_s=30.0)

    # Collect async iterator
    items = collect_async_iter(async_generator())
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
from typing import Any, AsyncIterator, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

# ---------------------------------------------------------------------------
# Per-thread persistent event loops
# ---------------------------------------------------------------------------

_main_loop: asyncio.AbstractEventLoop | None = None
_main_loop_lock = threading.Lock()
_worker_thread_local = threading.local()


def _get_main_loop() -> asyncio.AbstractEventLoop:
    """Return (or create) the persistent event loop for the main thread."""
    global _main_loop
    with _main_loop_lock:
        if _main_loop is None or _main_loop.is_closed():
            _main_loop = asyncio.new_event_loop()
        return _main_loop


def _get_worker_loop() -> asyncio.AbstractEventLoop:
    """Return (or create) a persistent event loop for the current worker thread."""
    loop = getattr(_worker_thread_local, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        _worker_thread_local.loop = loop
    return loop


def _get_loop() -> asyncio.AbstractEventLoop:
    """Return the appropriate persistent event loop for the current thread."""
    if threading.current_thread() is threading.main_thread():
        return _get_main_loop()
    return _get_worker_loop()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def run_async(coro: Any) -> Any:
    """Run an awaitable in a persistent event loop (thread-safe).

    Unlike ``asyncio.run()``, this reuses a persistent loop per thread,
    preventing GC issues with cached async clients (httpx, aiohttp, etc.).

    If already inside an async context (e.g. a gateway handler), spawns
    a disposable thread to avoid "cannot call run_until_complete from a
    running event loop" errors.
    """
    if not inspect.isawaitable(coro):
        return coro

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None and loop.is_running():
        # Already inside an async context — run in a disposable thread
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(lambda: _get_worker_loop().run_until_complete(coro))
            return future.result(timeout=300)

    return _get_loop().run_until_complete(coro)


def run_async_with_timeout(coro: Any, *, timeout_s: float = 30.0) -> Any:
    """Run an awaitable with a timeout. Raises ``asyncio.TimeoutError`` on expiry."""
    if not inspect.isawaitable(coro):
        return coro

    async def _with_timeout() -> Any:
        return await asyncio.wait_for(coro, timeout=timeout_s)

    return run_async(_with_timeout())


def collect_async_iter(async_iter: AsyncIterator[T], *, timeout_s: float = 60.0) -> list[T]:
    """Collect all items from an async iterator into a list."""

    async def _collect() -> list[T]:
        items: list[T] = []
        async for item in async_iter:
            items.append(item)
        return items

    return run_async_with_timeout(_collect(), timeout_s=timeout_s)


def resolve_maybe_awaitable(value: Any) -> Any:
    """If *value* is awaitable, await it; otherwise return as-is."""
    if inspect.isawaitable(value):
        return run_async(value)
    return value


def cleanup() -> None:
    """Close the main-thread persistent loop. Call at process shutdown."""
    global _main_loop
    with _main_loop_lock:
        if _main_loop is not None and not _main_loop.is_closed():
            _main_loop.close()
            _main_loop = None
