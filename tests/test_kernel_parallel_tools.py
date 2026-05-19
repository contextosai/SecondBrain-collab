"""Tests for parallel tool execution."""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.parallel_tools import ParallelToolBatch, parallel_invoke_tools
from brain.kernel.run_context import RunContext
from brain.kernel.tool import tool


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


@pytest.mark.asyncio
async def test_empty_batch_returns_empty():
    out = await parallel_invoke_tools(_ctx(), ParallelToolBatch())
    assert out == []


@pytest.mark.asyncio
async def test_returns_one_outcome_per_call_in_order():
    @tool
    def stamp(value: int) -> int:
        return value * 10

    batch = ParallelToolBatch(items=[(stamp, {"value": i}) for i in range(5)])
    out = await parallel_invoke_tools(_ctx(), batch)
    assert [o.value for o in out] == [0, 10, 20, 30, 40]
    assert all(o.success for o in out)
    assert [o.tool_name for o in out] == ["stamp"] * 5


@pytest.mark.asyncio
async def test_executes_concurrently_when_under_limit():
    """Confirm tools run concurrently — wall time < sum of sleeps."""

    @tool
    async def slow(n: float) -> float:
        await asyncio.sleep(n)
        return n

    batch = ParallelToolBatch(items=[(slow, {"n": 0.05}) for _ in range(4)])
    started = asyncio.get_event_loop().time()
    out = await parallel_invoke_tools(_ctx(), batch)
    elapsed = asyncio.get_event_loop().time() - started
    assert all(o.success for o in out)
    # Serial would be ~0.2s; parallel should be well under 0.15s.
    assert elapsed < 0.15


@pytest.mark.asyncio
async def test_max_concurrency_caps_fan_out():
    """With max_concurrency=1 the run is effectively serial."""

    @tool
    async def slow() -> str:
        await asyncio.sleep(0.05)
        return "x"

    batch = ParallelToolBatch(items=[(slow, {}) for _ in range(3)])
    started = asyncio.get_event_loop().time()
    out = await parallel_invoke_tools(_ctx(), batch, max_concurrency=1)
    elapsed = asyncio.get_event_loop().time() - started
    assert len(out) == 3
    assert elapsed >= 0.13  # 3 × 0.05 with small overhead


@pytest.mark.asyncio
async def test_failure_mode_return_collects_errors_per_call():
    @tool
    def ok() -> str:
        return "ok"

    @tool
    def boom() -> str:
        raise ValueError("nope")

    batch = ParallelToolBatch(items=[(ok, {}), (boom, {}), (ok, {})])
    out = await parallel_invoke_tools(_ctx(), batch, failure_mode="return")
    assert out[0].success is True and out[0].value == "ok"
    assert out[1].success is False
    assert isinstance(out[1].error, Exception)
    assert out[2].success is True


@pytest.mark.asyncio
async def test_failure_mode_raise_propagates_first_failure():
    @tool
    def boom() -> str:
        raise ValueError("nope")

    @tool
    async def slow() -> str:
        await asyncio.sleep(1.0)
        return "ok"

    batch = ParallelToolBatch(items=[(boom, {}), (slow, {})])
    with pytest.raises(Exception):
        await parallel_invoke_tools(_ctx(), batch, failure_mode="raise")


@pytest.mark.asyncio
async def test_outcome_includes_latency_ms():
    @tool
    async def slow() -> str:
        await asyncio.sleep(0.02)
        return "ok"

    batch = ParallelToolBatch(items=[(slow, {})])
    out = await parallel_invoke_tools(_ctx(), batch)
    assert out[0].latency_ms >= 15.0


@pytest.mark.asyncio
async def test_arguments_are_passed_through():
    @tool
    def add(a: int, b: int) -> int:
        return a + b

    batch = ParallelToolBatch(items=[(add, {"a": 1, "b": 2}), (add, {"a": 10, "b": 20})])
    out = await parallel_invoke_tools(_ctx(), batch)
    assert [o.value for o in out] == [3, 30]
    assert out[0].arguments == {"a": 1, "b": 2}
    assert out[1].arguments == {"a": 10, "b": 20}
