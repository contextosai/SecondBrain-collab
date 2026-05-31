"""Tests for core kernel ToolExecutor behavior."""

from __future__ import annotations

import time

import pytest

from brain.agent_identity import LocalIdentityIssuer, Scope
from brain.kernel import (
    RunBudget,
    RunContext,
    ToolErrorCode,
    ToolExecutor,
    ToolPolicy,
    ToolRegistry,
)
from brain.kernel.contracts import SafetyClass, ToolSpec


def _read_tool() -> ToolSpec:
    return ToolSpec(
        tool_id="vault.read",
        name="Read vault",
        safety_class=SafetyClass.READ_ONLY,
        idempotent=True,
        max_retries=0,
    )


def _network_tool() -> ToolSpec:
    return ToolSpec(
        tool_id="web.search",
        name="Web search",
        safety_class=SafetyClass.NETWORK,
        max_retries=0,
    )


def _destructive_tool() -> ToolSpec:
    return ToolSpec(
        tool_id="fs.delete",
        name="Delete file",
        safety_class=SafetyClass.DESTRUCTIVE,
        max_retries=0,
    )


@pytest.fixture()
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(_read_tool(), lambda path="": {"content": f"content of {path}"})
    reg.register(_network_tool(), lambda query="": {"results": [f"result for {query}"]})
    return reg


@pytest.fixture()
def ctx() -> RunContext:
    return RunContext.create(agent_name="test-agent", budget=RunBudget(max_tool_calls=10))


def test_executor_success(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(ctx, "vault.read", {"path": "notes.md"})
    assert result.success
    assert result.data["content"] == "content of notes.md"
    assert ctx.budget.tool_calls_used == 1


def test_executor_missing_tool(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(ctx, "nonexistent.tool", {})
    assert not result.success
    assert result.error_code == ToolErrorCode.NOT_FOUND


def test_executor_policy_deny(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.safe_mode())
    result = executor.execute(ctx, "web.search", {"query": "test"})
    assert not result.success
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED


def test_executor_policy_identity_denial_does_not_consume_budget(registry: ToolRegistry):
    ctx = RunContext.create(agent_name="planner", budget=RunBudget(max_tool_calls=5))
    executor = ToolExecutor(registry, ToolPolicy.normal(identity_required=True))

    result = executor.execute(ctx, "vault.read", {"path": "notes.md"})

    assert not result.success
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "missing required scopes" in result.error_message
    assert ctx.budget.tool_calls_used == 0


def test_executor_identity_required_allows_attached_matching_scope(registry: ToolRegistry):
    ctx = RunContext.create(agent_name="planner", budget=RunBudget(max_tool_calls=5))
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id=ctx.run_id,
        scopes=[Scope.TOOLS_READ],
    )
    ctx.attach_agent_identity(claim)
    executor = ToolExecutor(registry, ToolPolicy.normal(identity_required=True))

    result = executor.execute(ctx, "vault.read", {"path": "notes.md"})

    assert result.success
    assert ctx.budget.tool_calls_used == 1


def test_executor_budget_exceeded(registry: ToolRegistry):
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=0))
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(ctx, "vault.read", {})
    assert not result.success
    assert result.error_code == ToolErrorCode.BUDGET_EXCEEDED


def test_executor_no_callable(ctx: RunContext):
    reg = ToolRegistry()
    spec = ToolSpec(tool_id="a.b", name="No fn", safety_class=SafetyClass.READ_ONLY)
    reg.register(spec)  # no callable
    executor = ToolExecutor(reg, ToolPolicy.normal())
    result = executor.execute(ctx, "a.b", {})
    assert not result.success
    assert result.error_code == ToolErrorCode.NOT_FOUND
    assert ctx.budget.tool_calls_used == 0


def test_executor_refuses_unavailable_tool_without_consuming_budget(ctx: RunContext):
    reg = ToolRegistry()
    called = {"value": False}

    def tool_fn():
        called["value"] = True
        return {"ok": True}

    spec = ToolSpec(tool_id="api.call", name="API call", safety_class=SafetyClass.READ_ONLY)
    reg.register(spec, tool_fn, check_fn=lambda: False)
    executor = ToolExecutor(reg, ToolPolicy.normal())

    result = executor.execute(ctx, "api.call", {})

    assert not result.success
    assert result.error_code == ToolErrorCode.UNAVAILABLE
    assert "not available" in result.error_message
    assert called["value"] is False
    assert ctx.budget.tool_calls_used == 0


def test_executor_override_fn(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(
        ctx,
        "vault.read",
        {"path": "x"},
        override_fn=lambda path="": {"content": "overridden"},
    )
    assert result.success
    assert result.data["content"] == "overridden"


def test_executor_retries_on_failure():
    reg = ToolRegistry()
    call_count = {"n": 0}

    def flaky_fn(**kwargs):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise ValueError("transient error")
        return {"ok": True}

    spec = ToolSpec(
        tool_id="flaky.tool", name="Flaky", safety_class=SafetyClass.READ_ONLY, max_retries=3
    )
    reg.register(spec, flaky_fn)

    ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))
    executor = ToolExecutor(reg, ToolPolicy.normal())
    result = executor.execute(ctx, "flaky.tool", {})
    assert result.success
    assert call_count["n"] == 3  # failed twice, succeeded on third


def test_executor_all_retries_exhausted():
    reg = ToolRegistry()

    def always_fails(**kwargs):
        raise RuntimeError("always bad")

    spec = ToolSpec(
        tool_id="bad.tool", name="Bad", safety_class=SafetyClass.READ_ONLY, max_retries=2
    )
    reg.register(spec, always_fails)

    ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))
    executor = ToolExecutor(reg, ToolPolicy.normal())
    result = executor.execute(ctx, "bad.tool", {})
    assert not result.success
    assert result.error_code == ToolErrorCode.UNEXPECTED
    assert result.retries == 3  # 1 initial + 2 retries


def test_executor_enforces_tool_timeout_without_retries():
    reg = ToolRegistry()
    call_count = {"n": 0}

    def slow_tool():
        call_count["n"] += 1
        time.sleep(0.25)
        return {"ok": True}

    spec = ToolSpec(
        tool_id="slow.tool",
        name="Slow",
        safety_class=SafetyClass.READ_ONLY,
        timeout_ms=100,
        max_retries=3,
    )
    reg.register(spec, slow_tool)

    ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))
    executor = ToolExecutor(reg, ToolPolicy.normal())
    result = executor.execute(ctx, "slow.tool", {})

    assert not result.success
    assert result.error_code == ToolErrorCode.TIMEOUT
    assert result.retries == 0
    assert call_count["n"] == 1
    assert ctx.budget.tool_calls_used == 1
    assert ctx.budget.latency_ms_used >= 100


def test_executor_trace_ids_attached(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(ctx, "vault.read", {"path": "f"})
    assert result.trace_id == ctx.trace_id
    assert result.span_id != ""


def test_exhausted_budget_skips_availability_probe():
    """Regression: an exhausted budget must reject before the availability
    check_fn runs (probes are impure — they run arbitrary fns + mutate a cache)."""
    probed: list[int] = []
    reg = ToolRegistry()
    reg.register(
        ToolSpec(tool_id="vault.read", name="r", safety_class=SafetyClass.READ_ONLY),
        lambda **_: {"ok": True},
        check_fn=lambda: probed.append(1) or True,
    )
    ex = ToolExecutor(registry=reg, policy=ToolPolicy.normal())
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=0))
    result = ex.execute(ctx, "vault.read", {})
    assert result.success is False
    assert result.error_code is ToolErrorCode.BUDGET_EXCEEDED
    assert probed == []  # availability check_fn must NOT run


def test_unavailable_tool_refunds_budget_claim():
    """Regression: the claim is taken before availability, so an unavailable tool
    must refund it (a denied call consumes no budget)."""
    reg = ToolRegistry()
    reg.register(
        ToolSpec(tool_id="vault.read", name="r", safety_class=SafetyClass.READ_ONLY),
        lambda **_: {"ok": True},
        check_fn=lambda: False,  # not available
    )
    ex = ToolExecutor(registry=reg, policy=ToolPolicy.normal())
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=2))
    result = ex.execute(ctx, "vault.read", {})
    assert result.error_code is ToolErrorCode.UNAVAILABLE
    assert ctx.budget.tool_calls_used == 0  # claim refunded


def test_unavailable_tool_does_not_block_concurrent_valid_tool():
    """Regression: under max_tool_calls=1, an unavailable tool must not hold the
    only slot — a concurrent valid tool must still execute."""
    import threading

    execs: list[str] = []
    exec_lock = threading.Lock()

    def runner(**_):
        with exec_lock:
            execs.append(1)
        return {"ok": True}

    reg = ToolRegistry()
    reg.register(
        ToolSpec(tool_id="api.down", name="down", safety_class=SafetyClass.READ_ONLY),
        runner,
        check_fn=lambda: False,  # unavailable
    )
    reg.register(
        ToolSpec(tool_id="api.up", name="up", safety_class=SafetyClass.READ_ONLY),
        runner,
        check_fn=lambda: True,  # available
    )
    ex = ToolExecutor(registry=reg, policy=ToolPolicy.normal())
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=1))

    results: dict[str, object] = {}
    start = threading.Barrier(2)

    def worker(tool_id):
        start.wait()
        results[tool_id] = ex.execute(ctx, tool_id, {})

    threads = [threading.Thread(target=worker, args=(t,)) for t in ("api.down", "api.up")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # The valid tool ALWAYS gets the one slot (it is the only claimer — the
    # unavailable tool never claims), regardless of interleaving. That is the
    # invariant: a non-executing call must not block a concurrent valid one.
    assert results["api.up"].success is True
    assert len(execs) == 1
    # The unavailable tool did not execute. Its exact code is interleaving-
    # dependent: UNAVAILABLE if it probed before the slot was taken, else
    # BUDGET_EXCEEDED (the read-only gate precedes the availability probe and
    # fires once api.up holds the only slot). Either way it did not run.
    assert results["api.down"].success is False
    assert results["api.down"].error_code in (
        ToolErrorCode.UNAVAILABLE,
        ToolErrorCode.BUDGET_EXCEEDED,
    )
