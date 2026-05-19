"""Tests for the kernel ↔ prana budget bridge."""

from __future__ import annotations

import pytest

from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.kernel.prana_budget import PranaBudgetHooks, make_prana_budget_bridge
from brain.kernel.run_context import RunContext


def _ctx(*, max_tool_calls: int = 10) -> RunContext:
    ctx = RunContext(agent_name="t")
    ctx.budget.max_tool_calls = max_tool_calls
    return ctx


class _FakeStack:
    def __init__(self) -> None:
        self.received: list[Impulse] = []

    def send(self, impulse: Impulse, ctx=None) -> Impression:
        self.received.append(impulse)
        return Impression(
            impulse_id=impulse.impulse_id,
            layer=impulse.target,
            outcome="accepted",
            confidence=1.0,
        )


# ---------------------------------------------------------------------------
# make_prana_budget_bridge
# ---------------------------------------------------------------------------


def test_make_prana_budget_bridge_reads_from_ctx():
    ctx = _ctx(max_tool_calls=5)
    ctx.budget.tool_calls_used = 3
    bridge = make_prana_budget_bridge(ctx)
    snap = bridge.snapshot()
    assert snap.tool_calls_used == 3
    assert snap.tool_calls_max == 5


def test_bridge_has_budget_true_when_under_limit():
    bridge = make_prana_budget_bridge(_ctx())
    assert bridge.has_budget() is True


# ---------------------------------------------------------------------------
# PranaBudgetHooks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_end_emits_energy_cost_impulse():
    stack = _FakeStack()
    hooks = PranaBudgetHooks(stack)
    ctx = _ctx()
    await hooks.on_tool_end(ctx, "a", "search", "ok")
    kinds = {i.kind for i in stack.received}
    assert "energy_cost" in kinds
    cost = [i for i in stack.received if i.kind == "energy_cost"][0]
    assert cost.source == LayerID.KARMA
    assert cost.target == LayerID.PRANA


@pytest.mark.asyncio
async def test_low_budget_threshold_fires_once():
    stack = _FakeStack()
    hooks = PranaBudgetHooks(stack, low_budget_threshold=0.5)
    ctx = _ctx(max_tool_calls=4)
    ctx.budget.tool_calls_used = 3  # 1 remaining = 25% < 50%
    await hooks.on_tool_end(ctx, "a", "t", "ok")
    await hooks.on_tool_end(ctx, "a", "t", "ok")
    low = [i for i in stack.received if i.kind == "low_budget"]
    assert len(low) == 1  # one-shot per run


@pytest.mark.asyncio
async def test_low_budget_not_fired_when_above_threshold():
    stack = _FakeStack()
    hooks = PranaBudgetHooks(stack, low_budget_threshold=0.1)
    ctx = _ctx(max_tool_calls=10)
    ctx.budget.tool_calls_used = 3
    await hooks.on_tool_end(ctx, "a", "t", "ok")
    assert not any(i.kind == "low_budget" for i in stack.received)


@pytest.mark.asyncio
async def test_overload_callback_fires_when_budget_exceeded():
    stack = _FakeStack()
    fired: list[bool] = []
    hooks = PranaBudgetHooks(stack, overload_callback=lambda b: fired.append(True))
    ctx = _ctx(max_tool_calls=2)
    ctx.budget.tool_calls_used = 2  # exhausted
    await hooks.on_tool_end(ctx, "a", "t", "ok")
    assert fired == [True]
    assert any(i.kind == "budget_exhausted" for i in stack.received)


@pytest.mark.asyncio
async def test_overload_callback_only_fires_once():
    stack = _FakeStack()
    fired: list[bool] = []
    hooks = PranaBudgetHooks(stack, overload_callback=lambda b: fired.append(True))
    ctx = _ctx(max_tool_calls=1)
    ctx.budget.tool_calls_used = 1
    await hooks.on_tool_end(ctx, "a", "t", "ok")
    await hooks.on_tool_end(ctx, "a", "t", "ok")
    await hooks.on_run_end(ctx, "a", "done")
    assert fired == [True]


@pytest.mark.asyncio
async def test_run_start_resets_warning_flags():
    stack = _FakeStack()
    hooks = PranaBudgetHooks(stack)
    ctx = _ctx(max_tool_calls=2)
    ctx.budget.tool_calls_used = 2
    await hooks.on_tool_end(ctx, "a", "t", "ok")  # triggers overload
    first_overload_count = sum(1 for i in stack.received if i.kind == "budget_exhausted")
    # New run resets the flag.
    await hooks.on_run_start(ctx, "a", "fresh")
    await hooks.on_tool_end(ctx, "a", "t", "ok")  # should re-fire
    second_overload_count = sum(1 for i in stack.received if i.kind == "budget_exhausted")
    assert second_overload_count > first_overload_count


@pytest.mark.asyncio
async def test_emit_on_each_tool_off_skips_energy_cost():
    stack = _FakeStack()
    hooks = PranaBudgetHooks(stack, emit_on_each_tool=False)
    ctx = _ctx()
    await hooks.on_tool_end(ctx, "a", "t", "ok")
    assert not any(i.kind == "energy_cost" for i in stack.received)


@pytest.mark.asyncio
async def test_run_end_emits_run_complete_impulse():
    stack = _FakeStack()
    hooks = PranaBudgetHooks(stack)
    await hooks.on_run_end(_ctx(), "a", "done")
    kinds = [i.kind for i in stack.received]
    assert "run_complete" in kinds


@pytest.mark.asyncio
async def test_hooks_work_with_no_stack_attached():  # test-ok: smoke/integration coverage, see surrounding context
    """If the prana stack is missing the hooks should be silent no-ops."""
    hooks = PranaBudgetHooks(stack=None)
    await hooks.on_tool_end(_ctx(), "a", "t", "ok")
    await hooks.on_run_end(_ctx(), "a", "done")


@pytest.mark.asyncio
async def test_stack_error_swallowed_by_default():  # test-ok: smoke/integration coverage, see surrounding context
    class _BrokenStack:
        def send(self, impulse, ctx=None):
            raise RuntimeError("db down")

    hooks = PranaBudgetHooks(_BrokenStack())
    await hooks.on_tool_end(_ctx(), "a", "t", "ok")  # should not raise


@pytest.mark.asyncio
async def test_stack_error_propagates_when_unsuppressed():
    class _BrokenStack:
        def send(self, impulse, ctx=None):
            raise RuntimeError("db down")

    hooks = PranaBudgetHooks(_BrokenStack(), suppress_errors=False)
    with pytest.raises(RuntimeError, match="db down"):
        await hooks.on_tool_end(_ctx(), "a", "t", "ok")


def test_invalid_threshold_rejected():
    with pytest.raises(ValueError, match="low_budget_threshold"):
        PranaBudgetHooks(_FakeStack(), low_budget_threshold=1.5)
    with pytest.raises(ValueError, match="low_budget_threshold"):
        PranaBudgetHooks(_FakeStack(), low_budget_threshold=-0.1)
