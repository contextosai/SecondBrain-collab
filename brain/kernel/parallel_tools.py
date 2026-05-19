"""Run independent tool calls concurrently within a single turn.

When the model emits several tool calls in one reply and none of them
read each other's output, executing them serially wastes latency. This
module dispatches the batch through :class:`asyncio.gather`, capping
concurrency, and returns results in the original input order so
downstream code can pair them up by index without race conditions.

Partial-failure mode is configurable:

* ``"return"`` (default) — every tool either yields a value or an
  :class:`Exception`; callers decide how to interpret each. No
  exception is raised by the executor.
* ``"raise"`` — the first exception cancels in-flight tasks and
  re-raises (the rest get an :class:`asyncio.CancelledError`).

A semaphore controls maximum concurrency. ``max_concurrency=0`` (the
default) means "no limit"; positive values cap fan-out.

Example::

    from brain.kernel.parallel_tools import (
        ParallelToolBatch,
        parallel_invoke_tools,
    )

    batch = ParallelToolBatch(
        items=[
            (search_tool, {"q": "alpha"}),
            (search_tool, {"q": "beta"}),
            (fetch_tool, {"url": "https://..."}),
        ]
    )
    results = await parallel_invoke_tools(ctx, batch, max_concurrency=4)
    for outcome in results:
        if outcome.success:
            print(outcome.value)
        else:
            print("err", outcome.error)
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from brain.kernel.run_context import RunContext
from brain.kernel.tool import FunctionTool, ToolExecutionError

__all__ = [
    "ParallelOutcome",
    "ParallelToolBatch",
    "parallel_invoke_tools",
]


FailureMode = Literal["return", "raise"]


@dataclass
class ParallelToolBatch:
    """Inputs to :func:`parallel_invoke_tools`."""

    items: Sequence[tuple[FunctionTool, dict[str, Any]]] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.items)


@dataclass
class ParallelOutcome:
    """Per-call result from :func:`parallel_invoke_tools`."""

    tool_name: str
    arguments: dict[str, Any]
    success: bool
    value: Any = None
    error: BaseException | None = None
    latency_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.success


async def parallel_invoke_tools(
    ctx: RunContext,
    batch: ParallelToolBatch,
    *,
    max_concurrency: int = 0,
    failure_mode: FailureMode = "return",
) -> list[ParallelOutcome]:
    """Invoke *batch* concurrently; return outcomes in input order.

    With ``failure_mode="return"`` (default) the result list always
    matches the input order with one :class:`ParallelOutcome` per
    request, even when some failed. With ``failure_mode="raise"`` the
    first failing call cancels the rest and re-raises its exception.
    """
    if not batch.items:
        return []

    sem: asyncio.Semaphore | None = (
        asyncio.Semaphore(max_concurrency) if max_concurrency and max_concurrency > 0 else None
    )

    async def _one(tool: FunctionTool, arguments: dict[str, Any]) -> ParallelOutcome:
        if sem is not None:
            await sem.acquire()
        started = asyncio.get_event_loop().time()
        success = True
        value: Any = None
        error: BaseException | None = None
        try:
            value = await tool.invoke(ctx, arguments)
        except ToolExecutionError as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            success = False
            error = exc
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            success = False
            error = exc
        finally:
            if sem is not None:
                sem.release()
        latency_ms = (asyncio.get_event_loop().time() - started) * 1000.0
        return ParallelOutcome(
            tool_name=tool.name,
            arguments=dict(arguments),
            success=success,
            value=value,
            error=error,
            latency_ms=latency_ms,
        )

    tasks = [asyncio.create_task(_one(tool, args)) for tool, args in batch.items]

    if failure_mode == "return":
        return await asyncio.gather(*tasks)

    # "raise" mode: cancel siblings on the first failure.
    try:
        for fut in asyncio.as_completed(tasks):
            outcome = await fut
            if not outcome.success and outcome.error is not None:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                raise outcome.error
        # All tasks succeeded — return them in original input order.
        return [task.result() for task in tasks]
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
