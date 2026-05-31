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
    """Regression: availability is a *pure* gate ahead of the atomic claim, so an
    unavailable tool returns before claiming — it consumes no budget."""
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


def test_budget_race_loser_does_not_consume_rate_limit_quota():
    """Regression: the atomic budget claim precedes the pre-hook loop, so a
    concurrent budget-race *loser* runs no side-effecting pre-hook. With
    max_tool_calls=1 and a RateLimitHook(limit=2), two racing vault.read calls
    must spend only ONE unit of rate-limit quota (the executor's) — leaving a
    later fresh-budget call free to run, not wrongly denied 2/2 by quota the
    loser should never have spent."""
    import threading

    from brain.kernel.hook_registry import HookRegistry
    from brain.kernel.hooks import RateLimitHook

    execs: list[int] = []
    exec_lock = threading.Lock()

    def runner(**_):
        with exec_lock:
            execs.append(1)
        return {"ok": True}

    reg = ToolRegistry()
    reg.register(_read_tool(), runner)

    rate_hook = RateLimitHook({"vault.read": 2})
    hooks = HookRegistry(install_defaults=False)
    hooks.register("*", rate_hook, kind="pre")
    ex = ToolExecutor(reg, ToolPolicy.normal(), hook_registry=hooks)

    # Two concurrent calls share one budget slot.
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=1))
    results: dict[int, object] = {}
    start = threading.Barrier(2)

    def worker(i):
        start.wait()
        results[i] = ex.execute(ctx, "vault.read", {"path": "n.md"})

    threads = [threading.Thread(target=worker, args=(i,)) for i in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # Exactly one executed; the other lost the budget race and was denied.
    assert len(execs) == 1
    successes = [r for r in results.values() if r.success]
    denied = [r for r in results.values() if not r.success]
    assert len(successes) == 1
    assert len(denied) == 1
    assert denied[0].error_code is ToolErrorCode.BUDGET_EXCEEDED

    # Headline: the budget loser consumed NO rate-limit quota — only the one
    # call that actually executed did. (Pre-claim, this asserted 2.)
    assert rate_hook._counts["vault.read"] == 1

    # Impact: a later fresh-budget call still runs (count 1 -> 2) instead of
    # being wrongly denied by quota the loser leaked.
    ctx2 = RunContext.create(budget=RunBudget(max_tool_calls=1))
    again = ex.execute(ctx2, "vault.read", {"path": "n.md"})
    assert again.success is True
    assert rate_hook._counts["vault.read"] == 2

    # The limit is still enforced for *real* executions: the next one is denied.
    ctx3 = RunContext.create(budget=RunBudget(max_tool_calls=1))
    blocked = ex.execute(ctx3, "vault.read", {"path": "n.md"})
    assert blocked.success is False
    assert blocked.error_code is ToolErrorCode.PERMISSION_DENIED
    assert "Rate limit exceeded" in blocked.error_message


def test_pre_hook_cancel_leaves_no_rate_limit_side_effect():
    """Regression: when a later pre-hook cancels the call, a stateful admission
    hook (RateLimitHook) must leave no side effect — it reserves only at commit
    (after every denial gate), so a cancelled call never touched its quota, and a
    subsequent real call still has its slot."""
    from brain.kernel.hook_registry import HookRegistry
    from brain.kernel.hooks import RateLimitHook

    execs: list[int] = []

    def runner(**_):
        execs.append(1)
        return {"ok": True}

    reg = ToolRegistry()
    reg.register(_read_tool(), runner)

    class _CancelIfBad:
        def before(self, spec, args, ctx):
            if args.get("path") == "bad":
                raise RuntimeError("blocked: bad path")
            return None

    rate_hook = RateLimitHook({"vault.read": 1})
    hooks = HookRegistry(install_defaults=False)
    hooks.register("*", rate_hook, kind="pre")  # reserves first
    hooks.register("*", _CancelIfBad(), kind="pre")  # cancels after
    ex = ToolExecutor(reg, ToolPolicy.normal(), hook_registry=hooks)
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=10))

    # Cancelled call: rate-limit reserves quota, then a later hook cancels.
    denied = ex.execute(ctx, "vault.read", {"path": "bad"})
    assert denied.success is False
    assert denied.error_code is ToolErrorCode.PERMISSION_DENIED
    assert execs == []  # never executed
    assert rate_hook._counts.get("vault.read", 0) == 0  # reservation rolled back
    assert ctx.budget.tool_calls_used == 0  # budget refunded

    # Because the cancelled call leaked nothing, a real call still has quota.
    ok = ex.execute(ctx, "vault.read", {"path": "ok"})
    assert ok.success is True
    assert rate_hook._counts["vault.read"] == 1

    # And the limit is still enforced for real executions.
    blocked = ex.execute(ctx, "vault.read", {"path": "ok"})
    assert blocked.success is False
    assert "Rate limit exceeded" in blocked.error_message


def test_sandbox_unavailable_leaves_no_rate_limit_side_effect():
    """Regression: a required-but-unavailable sandbox (Phase 2, after commit)
    rolls back the RateLimitHook reservation, so the non-executing call leaves no
    rate-limit side effect — the guarantee holds across every denial path, not
    just pre-hook cancel."""
    from brain.kernel.hook_registry import HookRegistry
    from brain.kernel.hooks import RateLimitHook
    from brain.kernel.sandbox import SandboxablePreference, SandboxUnavailable

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="vault.read",
            name="r",
            safety_class=SafetyClass.READ_ONLY,
            sandbox_preference=SandboxablePreference.REQUIRE,
            max_retries=0,
        ),
        lambda **_: {"ok": True},
    )

    def _factory(*_a, **_k):
        raise SandboxUnavailable("no platform sandbox")

    rate_hook = RateLimitHook({"vault.read": 1})
    hooks = HookRegistry(install_defaults=False)
    hooks.register("*", rate_hook, kind="pre")
    ex = ToolExecutor(reg, ToolPolicy.normal(), hook_registry=hooks, sandbox_factory=_factory)
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))

    result = ex.execute(ctx, "vault.read", {"path": "x"})
    assert result.success is False
    assert result.error_code is ToolErrorCode.UNAVAILABLE
    assert rate_hook._counts.get("vault.read", 0) == 0  # commit rolled back
    assert ctx.budget.tool_calls_used == 0  # budget refunded


def test_rate_limited_call_does_not_invoke_sandbox():
    """Regression (P2): a rate-limit denial is decided at the Phase-1 check, so a
    sandbox_preference=REQUIRE tool that is already at its rate limit is denied
    WITHOUT invoking the (heavy) sandbox factory."""
    from brain.kernel.hook_registry import HookRegistry
    from brain.kernel.hooks import RateLimitHook
    from brain.kernel.sandbox import SandboxablePreference

    sandbox_invoked: list[int] = []
    executed: list[int] = []

    def factory(*_a, **_k):
        sandbox_invoked.append(1)
        raise AssertionError("sandbox factory must not run for a rate-limited call")

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="vault.read",
            name="r",
            safety_class=SafetyClass.READ_ONLY,
            sandbox_preference=SandboxablePreference.REQUIRE,
            max_retries=0,
        ),
        lambda **_: (executed.append(1), {"ok": True})[1],
    )
    rate_hook = RateLimitHook({"vault.read": 1})
    rate_hook._counts["vault.read"] = 1  # already at capacity
    hooks = HookRegistry(install_defaults=False)
    hooks.register("*", rate_hook, kind="pre")
    ex = ToolExecutor(reg, ToolPolicy.normal(), hook_registry=hooks, sandbox_factory=factory)
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))

    result = ex.execute(ctx, "vault.read", {"path": "x"})
    assert result.success is False
    assert "Rate limit exceeded" in result.error_message
    assert sandbox_invoked == []  # P2: factory never ran
    assert executed == []
    assert ctx.budget.tool_calls_used == 0  # no budget consumed


def test_rate_limited_call_reserves_no_blast_slot():
    """Regression (P1): a call denied at the Phase-1 rate-limit check reserves no
    blast-radius slot, so it cannot block a concurrent valid call via the cap —
    the visible PLANNED reservation is taken only in Phase 2, after the check."""
    from brain.kernel.contracts import BlastRadius, ReversalClass, ReversalSpec
    from brain.kernel.hook_registry import HookRegistry
    from brain.kernel.hooks import RateLimitHook
    from brain.kernel.reversibility import MutationStore

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="net.ping",
            name="ping",
            safety_class=SafetyClass.NETWORK,
            max_retries=0,
            reversal=ReversalSpec(
                reversal_class=ReversalClass.REVERSIBLE,
                blast_radius=BlastRadius(max_calls_per_run=1),
            ),
        ),
        lambda **_: {"ok": True},
    )
    store = MutationStore(":memory:")
    rate_hook = RateLimitHook({"net.ping": 1})
    rate_hook._counts["net.ping"] = 1  # at capacity
    hooks = HookRegistry(install_defaults=False)
    hooks.register("*", rate_hook, kind="pre")
    ex = ToolExecutor(
        reg,
        ToolPolicy.normal(),
        hook_registry=hooks,
        reversibility="enforce",
        mutation_store=store,
    )
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))

    denied = ex.execute(ctx, "net.ping", {})
    assert denied.success is False
    assert "Rate limit exceeded" in denied.error_message
    # The denied call reserved NO blast slot — nothing for a concurrent valid
    # call to be blocked by.
    assert store.query(run_id=ctx.run_id, tool_id="net.ping") == []
    assert ctx.budget.tool_calls_used == 0

    # With rate-limit room, the next call reserves the slot and executes.
    rate_hook._counts["net.ping"] = 0
    ok = ex.execute(ctx, "net.ping", {})
    assert ok.success is True
    assert len(store.query(run_id=ctx.run_id, tool_id="net.ping")) == 1


def test_doomed_call_does_not_block_concurrent_valid_call_via_blast():
    """Regression (P1, concurrent): a call that cancels in a Phase-1 pre-hook
    holds no blast reservation, so a concurrent valid call on the same
    blast-capped tool still gets the one slot. A parks in the cancelling hook
    while B races all the way through."""
    import threading

    from brain.kernel.contracts import BlastRadius, ReversalClass, ReversalSpec
    from brain.kernel.hook_registry import HookRegistry
    from brain.kernel.reversibility import MutationStore

    a_in_hook = threading.Event()
    b_done = threading.Event()
    execs: list[int] = []

    def runner(**_):
        execs.append(1)
        return {"ok": True}

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="net.ping",
            name="ping",
            safety_class=SafetyClass.NETWORK,
            max_retries=0,
            reversal=ReversalSpec(
                reversal_class=ReversalClass.REVERSIBLE,
                blast_radius=BlastRadius(max_calls_per_run=1),
            ),
        ),
        runner,
    )

    class _ParkThenCancelIfBad:
        def before(self, spec, args, ctx):
            if args.get("tag") == "bad":
                a_in_hook.set()
                b_done.wait(timeout=5)
                raise RuntimeError("blocked: bad")
            return None

    store = MutationStore(":memory:")
    hooks = HookRegistry(install_defaults=False)
    hooks.register("*", _ParkThenCancelIfBad(), kind="pre")
    ex = ToolExecutor(
        reg,
        ToolPolicy.normal(),
        hook_registry=hooks,
        reversibility="enforce",
        mutation_store=store,
    )

    results: dict[str, object] = {}

    def run(name: str, tag: str):
        ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))
        results[name] = ex.execute(ctx, "net.ping", {"tag": tag})

    ta = threading.Thread(target=run, args=("A", "bad"))
    tb = threading.Thread(target=run, args=("B", "ok"))
    ta.start()
    assert a_in_hook.wait(timeout=5)  # A parked in Phase 1, holding no reservation
    tb.start()
    tb.join()  # B races through the only blast slot while A is pending
    b_done.set()
    ta.join()

    assert results["B"].success is True  # not blocked by A's (absent) reservation
    assert execs == [1]
    assert results["A"].success is False
    assert results["A"].error_code is ToolErrorCode.PERMISSION_DENIED


def test_doomed_sandbox_call_holds_no_blast_reservation_while_pending():
    """Regression (P1): a call parked in the required-sandbox factory (which will
    fail) must hold NO blast reservation while pending — the blast reserve is the
    LAST Phase-2 step (after sandbox), so a doomed call holds nothing a concurrent
    valid call could be blocked by, and the Phase-1 read check never sees a stray
    PLANNED row. Pre-fix, the reserve ran before the factory and a PLANNED row
    would exist here."""
    import threading

    from brain.kernel.contracts import BlastRadius, ReversalClass, ReversalSpec
    from brain.kernel.reversibility import MutationState, MutationStore
    from brain.kernel.sandbox import SandboxablePreference, SandboxUnavailable

    in_factory = threading.Event()
    release = threading.Event()

    def factory(*_a, **_k):
        in_factory.set()
        release.wait(timeout=5)
        raise SandboxUnavailable("no platform sandbox")

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="net.ping",
            name="ping",
            safety_class=SafetyClass.NETWORK,
            sandbox_preference=SandboxablePreference.REQUIRE,
            max_retries=0,
            reversal=ReversalSpec(
                reversal_class=ReversalClass.REVERSIBLE,
                blast_radius=BlastRadius(max_calls_per_run=1),
            ),
        ),
        lambda **_: {"ok": True},
    )
    store = MutationStore(":memory:")
    ex = ToolExecutor(
        reg,
        ToolPolicy.normal(),
        reversibility="enforce",
        mutation_store=store,
        sandbox_factory=factory,
    )

    box: dict[str, object] = {}

    def run():
        ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))
        box["run_id"] = ctx.run_id
        box["result"] = ex.execute(ctx, "net.ping", {})

    t = threading.Thread(target=run)
    t.start()
    assert in_factory.wait(timeout=5)  # A is parked inside the sandbox factory

    # While A is parked (and doomed), it holds NO blast reservation.
    run_id = box["run_id"]
    planned = [
        m
        for m in store.query(run_id=run_id, tool_id="net.ping")
        if m.state is MutationState.PLANNED
    ]
    assert planned == []

    release.set()
    t.join()
    assert box["result"].success is False
    assert box["result"].error_code is ToolErrorCode.UNAVAILABLE
    # Nothing committed either — the cap stays fully free.
    assert store.query(run_id=run_id, tool_id="net.ping") == []


def test_pending_rate_limit_reservation_does_not_block_concurrent_valid_call():
    """Regression (the decisive case): a call that reserves rate-limit quota and
    then cancels later in the pipeline must NOT block a concurrent valid call.

    Interleaving: call A (path="bad") parks inside a later cancelling pre-hook —
    holding no admission reservation, since RateLimitHook reserves only at commit
    — while call B (path="ok") races all the way through. With the old
    reserve-in-before() model A's pending reservation denied B (1/1); reserving
    at commit means only B (which actually executes) ever holds the slot."""
    import threading

    from brain.kernel.hook_registry import HookRegistry
    from brain.kernel.hooks import RateLimitHook

    a_in_hook = threading.Event()
    b_done = threading.Event()
    execs: list[int] = []

    def runner(**_):
        execs.append(1)
        return {"ok": True}

    reg = ToolRegistry()
    reg.register(_read_tool(), runner)

    class _ParkThenCancelIfBad:
        def before(self, spec, args, ctx):
            if args.get("path") == "bad":
                a_in_hook.set()  # A has entered the pre-hook chain
                b_done.wait(timeout=5)  # hold here until B has finished
                raise RuntimeError("blocked: bad path")
            return None

    rate_hook = RateLimitHook({"vault.read": 1})
    hooks = HookRegistry(install_defaults=False)
    hooks.register("*", rate_hook, kind="pre")  # admission (reserves at commit)
    hooks.register("*", _ParkThenCancelIfBad(), kind="pre")  # parks A, then cancels
    ex = ToolExecutor(reg, ToolPolicy.normal(), hook_registry=hooks)

    results: dict[str, object] = {}

    def run(name: str, path: str):
        ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))
        results[name] = ex.execute(ctx, "vault.read", {"path": path})

    ta = threading.Thread(target=run, args=("A", "bad"))
    tb = threading.Thread(target=run, args=("B", "ok"))
    ta.start()
    assert a_in_hook.wait(timeout=5)  # A is parked, pending, in the pre-hook chain
    tb.start()
    tb.join()  # B races through to completion while A is pending
    b_done.set()  # let A's hook raise
    ta.join()

    # The pending-but-doomed call A must not have blocked the valid call B.
    assert results["B"].success is True
    assert execs == [1]  # only B executed
    assert results["A"].success is False
    assert results["A"].error_code is ToolErrorCode.PERMISSION_DENIED
    # A reserved nothing; only B's execution counts against the limit.
    assert rate_hook._counts["vault.read"] == 1
