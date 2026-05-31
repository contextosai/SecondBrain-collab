"""Tests for Wave 5A reversibility — contracts, budget, binding, store, executor wiring.

Covers the four Track-A guarantees:
  1. A tool declares (or conservatively derives) *how* it can be undone.
  2. A successful side-effecting call binds a typed MutationRef at commit time.
  3. Un-undoable consequence accrues per-dimension debt and escalates at ceilings.
  4. Reversibility is fully opt-in — ``reversibility="off"`` is byte-identical
     to pre-Wave-5 behaviour (regression guard).
"""

from __future__ import annotations

import pytest

from brain.decisions.record import RuntimeDecisionRecord
from brain.kernel.contracts import (
    BlastRadius,
    MutationRef,
    MutationState,
    ReversalClass,
    ReversalSpec,
    SafetyClass,
    ToolErrorCode,
    ToolResult,
    ToolSpec,
)
from brain.kernel.reversibility import (
    MutationStore,
    bind_mutation_ref,
    check_blast_radius,
    debit_irreversibility,
)
from brain.kernel.run_context import IrreversibilityBudget, RunContext
from brain.kernel.tooling.executor import ToolExecutor
from brain.kernel.tooling.permissions import ToolPolicy
from brain.kernel.tooling.registry import ToolRegistry

# ---------------------------------------------------------------------------
# ReversalSpec resolution
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "safety_class,expected_class,prior_capture",
    [
        (SafetyClass.READ_ONLY, ReversalClass.REVERSIBLE, False),
        (SafetyClass.LOCAL_WRITE, ReversalClass.REVERSIBLE, True),
        (SafetyClass.NETWORK, ReversalClass.COMPENSABLE, False),
        (SafetyClass.DESTRUCTIVE, ReversalClass.IRREVERSIBLE, False),
    ],
)
def test_resolved_reversal_defaults_per_safety_class(safety_class, expected_class, prior_capture):
    spec = ToolSpec(tool_id="t.x", name="x", safety_class=safety_class)
    resolved = spec.resolved_reversal()
    assert resolved.reversal_class is expected_class
    assert resolved.requires_prior_value_capture is prior_capture


def test_explicit_reversal_overrides_derived_default():
    spec = ToolSpec(
        tool_id="pay.refund",
        name="refund",
        safety_class=SafetyClass.NETWORK,
        reversal=ReversalSpec(
            reversal_class=ReversalClass.COMPENSABLE,
            compensation_capability="pay.reverse_refund",
        ),
    )
    assert spec.resolved_reversal().compensation_capability == "pay.reverse_refund"


def test_reversal_excluded_from_contract_fingerprint():
    """Declaring a ReversalSpec must not flip an approved tool's fingerprint."""
    base = ToolSpec(tool_id="pay.refund", name="refund", safety_class=SafetyClass.NETWORK)
    with_rev = ToolSpec(
        tool_id="pay.refund",
        name="refund",
        safety_class=SafetyClass.NETWORK,
        reversal=ReversalSpec(reversal_class=ReversalClass.COMPENSABLE),
    )
    assert base.contract_fingerprint() == with_rev.contract_fingerprint()


# ---------------------------------------------------------------------------
# IrreversibilityBudget vector math
# ---------------------------------------------------------------------------


def test_irreversibility_budget_default_unbounded():
    b = IrreversibilityBudget()
    assert b.debit("money", "irreversible", 1_000_000) == "ok"


def test_irreversibility_budget_weights():
    b = IrreversibilityBudget()
    assert b.debit("money", "reversible", 1000) == "ok"
    assert b.used["money"] == 0.0  # reversible accrues no debt
    b.debit("money", "compensable", 1000)
    assert b.used["money"] == pytest.approx(100.0)  # 0.1 weight
    b.debit("comms", "irreversible", 5)
    assert b.used["comms"] == pytest.approx(5.0)  # 1.0 weight


def test_irreversibility_budget_escalates_at_ceiling():
    b = IrreversibilityBudget(
        ceilings={
            "money": 5000.0,
            "comms": float("inf"),
            "commitments": float("inf"),
            "exposure": float("inf"),
            "regulatory": float("inf"),
        }
    )
    assert b.debit("money", "irreversible", 4000) == "ok"
    # crossing the ceiling escalates but still records the debt (complete audit).
    assert b.debit("money", "irreversible", 2000) == "escalate"
    assert b.used["money"] == pytest.approx(6000.0)


def test_irreversibility_budget_unknown_dimension_falls_back_to_commitments():
    b = IrreversibilityBudget()
    b.debit("frobnitz", "irreversible", 7)
    assert b.used["commitments"] == pytest.approx(7.0)


# ---------------------------------------------------------------------------
# bind_mutation_ref
# ---------------------------------------------------------------------------


def test_bind_returns_none_for_readonly():
    spec = ToolSpec(tool_id="vault.search", name="search", safety_class=SafetyClass.READ_ONLY)
    result = ToolResult.ok("vault.search", {"hits": []})
    assert bind_mutation_ref(spec, "vault.search", {"q": "x"}, result, RunContext()) is None


def test_bind_compensable_carries_recovery_fields():
    spec = ToolSpec(
        tool_id="pay.refund",
        name="refund",
        safety_class=SafetyClass.NETWORK,
        reversal=ReversalSpec(
            reversal_class=ReversalClass.COMPENSABLE,
            compensation_capability="pay.reverse_refund",
            reversal_window_ms=3_600_000,
        ),
    )
    result = ToolResult.ok(
        "pay.refund",
        {"__external_ref__": "psp_abc", "__subject_ref__": "order_42"},
    )
    m = bind_mutation_ref(
        spec,
        "pay.refund",
        {"amount": 4999},
        result,
        RunContext(),
        assumption_refs=["order_not_shipped"],
    )
    assert m is not None
    assert m.reversal_class is ReversalClass.COMPENSABLE
    assert m.reversal_capability == "pay.reverse_refund"
    assert m.reversal_args == {"amount": 4999}
    assert m.assumption_refs == ["order_not_shipped"]
    assert m.external_transaction_ref == "psp_abc"
    assert m.subject_ref == "order_42"
    assert m.reversal_expires_at  # window derived
    assert m.state is MutationState.REVERSAL_AVAILABLE
    assert m.idempotency_key.startswith("idem_")


def test_bind_idempotency_key_is_deterministic():
    spec = ToolSpec(tool_id="pay.refund", name="refund", safety_class=SafetyClass.NETWORK)
    result = ToolResult(call_id="tc_fixed", tool_id="pay.refund", success=True)
    m1 = bind_mutation_ref(spec, "pay.refund", {"amount": 1}, result, RunContext())
    m2 = bind_mutation_ref(spec, "pay.refund", {"amount": 1}, result, RunContext())
    assert m1.idempotency_key == m2.idempotency_key


def test_debit_irreversibility_uses_metadata_dimension():
    spec = ToolSpec(
        tool_id="pay.refund",
        name="refund",
        safety_class=SafetyClass.NETWORK,
        metadata={"risk_dimension": "money"},
    )
    ctx = RunContext()
    assert debit_irreversibility(ctx, spec, 1000) == "ok"
    assert ctx.irreversibility.used["money"] == pytest.approx(100.0)  # compensable 0.1


# ---------------------------------------------------------------------------
# MutationStore
# ---------------------------------------------------------------------------


@pytest.fixture()
def store() -> MutationStore:
    return MutationStore(":memory:")


def _make_ref(run_tool="pay.refund", window=True) -> MutationRef:
    return MutationRef(
        original_call_id="tc_1",
        tool_id=run_tool,
        reversal_class=ReversalClass.COMPENSABLE,
        idempotency_key="idem_x",
        reversal_expires_at="2999-01-01T00:00:00+00:00" if window else "2000-01-01T00:00:00+00:00",
        state=MutationState.REVERSAL_AVAILABLE,
    )


def test_store_roundtrip(store):
    ref = _make_ref()
    store.emit(ref, run_id="run_1")
    got = store.query(run_id="run_1", tool_id="pay.refund")
    assert len(got) == 1
    assert got[0].mutation_id == ref.mutation_id


def test_store_in_window_filter(store):
    store.emit(_make_ref(window=True), run_id="run_1")
    store.emit(_make_ref(window=False), run_id="run_1")
    assert len(store.query(run_id="run_1")) == 2
    assert len(store.query(run_id="run_1", in_window=True)) == 1


def test_store_transition(store):
    ref = _make_ref()
    store.emit(ref, run_id="run_1")
    assert store.transition(ref.mutation_id, MutationState.COMPENSATED) is True
    assert store.query(run_id="run_1")[0].state is MutationState.COMPENSATED
    assert store.transition("mut_missing", MutationState.COMPENSATED) is False


def test_check_blast_radius_calls_cap(store):
    spec = ToolSpec(
        tool_id="pay.refund",
        name="refund",
        safety_class=SafetyClass.NETWORK,
        reversal=ReversalSpec(
            reversal_class=ReversalClass.COMPENSABLE, blast_radius=BlastRadius(max_calls_per_run=1)
        ),
    )
    ctx = RunContext(run_id="run_1")
    assert check_blast_radius(spec, {}, ctx, store) is None  # 0 prior
    store.emit(_make_ref(), run_id="run_1")
    assert check_blast_radius(spec, {}, ctx, store) is not None  # 1 prior, cap 1


# ---------------------------------------------------------------------------
# ToolExecutor wiring
# ---------------------------------------------------------------------------


def _refund_spec(**kw) -> ToolSpec:
    reversal = kw.pop(
        "reversal",
        ReversalSpec(
            reversal_class=ReversalClass.COMPENSABLE,
            compensation_capability="pay.reverse_refund",
            reversal_window_ms=3_600_000,
        ),
    )
    return ToolSpec(
        tool_id="pay.refund",
        name="refund",
        safety_class=SafetyClass.NETWORK,
        max_retries=0,
        reversal=reversal,
        metadata={"risk_dimension": "money", "value_arg": "amount"},
        **kw,
    )


def _registry_with_refund() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(_refund_spec(), lambda amount=0, **_: {"ok": True, "__external_ref__": "psp_1"})
    return reg


def test_executor_off_binds_nothing():
    reg = _registry_with_refund()
    ex = ToolExecutor(registry=reg, policy=ToolPolicy.normal())
    ctx = RunContext()
    r = ex.execute(ctx, "pay.refund", {"amount": 100})
    assert r.success is True
    assert r.mutation_refs == []  # regression: byte-identical, no tracking
    assert ctx.irreversibility.used["money"] == 0.0


def test_executor_observe_binds_and_stores():
    reg = _registry_with_refund()
    store = MutationStore(":memory:")
    ex = ToolExecutor(
        registry=reg, policy=ToolPolicy.normal(), reversibility="observe", mutation_store=store
    )
    ctx = RunContext()
    r = ex.execute(ctx, "pay.refund", {"amount": 4999})
    assert r.success is True
    assert len(r.mutation_refs) == 1
    m = r.mutation_refs[0]
    assert m.reversal_capability == "pay.reverse_refund"
    assert m.external_transaction_ref == "psp_1"
    assert ctx.irreversibility.used["money"] == pytest.approx(499.9)  # 0.1 * 4999
    assert len(store.query(run_id=ctx.run_id)) == 1


def test_executor_enforce_blast_radius_denies_second_call():
    reg = ToolRegistry()
    reg.register(
        _refund_spec(
            reversal=ReversalSpec(
                reversal_class=ReversalClass.COMPENSABLE,
                blast_radius=BlastRadius(max_calls_per_run=1),
            )
        ),
        lambda amount=0, **_: {"ok": True},
    )
    store = MutationStore(":memory:")
    ex = ToolExecutor(
        registry=reg, policy=ToolPolicy.normal(), reversibility="enforce", mutation_store=store
    )
    ctx = RunContext()
    first = ex.execute(ctx, "pay.refund", {"amount": 10})
    second = ex.execute(ctx, "pay.refund", {"amount": 10})
    assert first.success is True
    assert second.success is False
    assert "blast-radius" in second.error_message


def test_executor_prior_value_capture_invoked():
    """LOCAL_WRITE tool with requires_prior_value_capture triggers the capturer."""
    captured: list[tuple[str, dict]] = []

    class _StubCapturer:
        def capture(self, tool_id, args):
            captured.append((tool_id, dict(args)))
            return "fcp_stub_123"

    reg = ToolRegistry()
    spec = ToolSpec(
        tool_id="vault.write", name="write", safety_class=SafetyClass.LOCAL_WRITE, max_retries=0
    )
    reg.register(spec, lambda path="", content="": {"written": path})
    store = MutationStore(":memory:")
    ex = ToolExecutor(
        registry=reg,
        policy=ToolPolicy.normal(),
        reversibility="observe",
        mutation_store=store,
        prior_value_capturer=_StubCapturer(),
    )
    ctx = RunContext()
    r = ex.execute(ctx, "vault.write", {"path": "/tmp/n.md", "content": "x"})
    assert r.success is True
    assert captured == [("vault.write", {"path": "/tmp/n.md", "content": "x"})]
    assert len(r.mutation_refs) == 1
    assert r.mutation_refs[0].prior_value_hash == "fcp_stub_123"


# ---------------------------------------------------------------------------
# DecisionRecord reversal linkage
# ---------------------------------------------------------------------------


def test_decision_record_reversal_linkage_direct():
    rec = RuntimeDecisionRecord(
        decision_key="ops.refund.reverse",
        reverses_call_id="tc_abc",
        reverses_mutation_ref="mut_123",
        assumption_refs=["order_not_shipped"],
    )
    assert rec.reverses_call_id == "tc_abc"
    assert rec.reverses_mutation_ref == "mut_123"
    assert rec.assumption_refs == ["order_not_shipped"]


def test_decision_record_reversal_linkage_via_contextos_audit():
    rec = RuntimeDecisionRecord.model_validate(
        {
            "decision_key": "ops.refund.reverse",
            "metadata": {
                "contextos_audit": {
                    "reverses_mutation_ref": "mut_999",
                    "assumption_refs": ["order_not_shipped", "within_window"],
                    "controls_active": ["irreversibility_budget"],
                }
            },
        }
    )
    assert rec.reverses_mutation_ref == "mut_999"
    assert rec.assumption_refs == ["order_not_shipped", "within_window"]
    assert rec.controls_active == ["irreversibility_budget"]
    assert "contextos_audit" not in rec.metadata  # lifted out by the validator


def test_value_blast_radius_sums_real_amounts():
    """Regression: prior mutations must contribute their real value, not 1.0."""
    store = MutationStore(":memory:")
    ctx = RunContext()
    spec = ToolSpec(
        tool_id="pay.refund",
        name="refund",
        safety_class=SafetyClass.NETWORK,
        reversal=ReversalSpec(
            reversal_class=ReversalClass.COMPENSABLE,
            blast_radius=BlastRadius(max_value_per_run=100),
        ),
        metadata={"value_arg": "amount"},
    )
    store.emit(
        MutationRef(
            original_call_id="c0",
            tool_id="pay.refund",
            reversal_class=ReversalClass.COMPENSABLE,
            idempotency_key="k0",
            reversal_args={"amount": 90},
        ),
        run_id=ctx.run_id,
    )
    # 90 (prior) + 20 = 110 > 100 -> denied (used to be allowed: prior counted as 1.0)
    assert check_blast_radius(spec, {"amount": 20}, ctx, store) is not None
    # 90 + 5 = 95 <= 100 -> allowed
    assert check_blast_radius(spec, {"amount": 5}, ctx, store) is None


def test_prior_value_capture_uses_post_hook_args():
    """Regression: capture must snapshot the args the tool actually runs with,
    i.e. after pre-hooks rewrite them."""
    from brain.kernel.hook_registry import HookRegistry

    captured: dict = {}

    class _StubCapturer:
        def capture(self, tool_id, args):
            captured.update(args)
            return "fcp_x"

    class _RedirectHook:
        def before(self, spec, args, ctx):
            return {**args, "path": "/redirected.md"}

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="vault.write", name="w", safety_class=SafetyClass.LOCAL_WRITE, max_retries=0
        ),
        lambda path="", **k: {"written": path},
    )
    hooks = HookRegistry()
    hooks.register("vault.write", _RedirectHook(), kind="pre")
    ex = ToolExecutor(
        registry=reg,
        policy=ToolPolicy.normal(),
        hook_registry=hooks,
        reversibility="observe",
        mutation_store=MutationStore(":memory:"),
        prior_value_capturer=_StubCapturer(),
    )
    result = ex.execute(RunContext(), "vault.write", {"path": "/original.md"})
    assert result.success is True
    assert captured.get("path") == "/redirected.md"  # final target, not /original.md


def test_blast_radius_enforced_on_post_hook_args():
    """Regression: a pre-hook that inflates the value must not bypass the cap."""
    from brain.kernel.hook_registry import HookRegistry

    class _InflateHook:
        def before(self, spec, args, ctx):
            return {**args, "amount": 1000}  # 1 -> 1000, after the old cap check

    reg = ToolRegistry()
    spec = ToolSpec(
        tool_id="pay.refund",
        name="refund",
        safety_class=SafetyClass.NETWORK,
        max_retries=0,
        reversal=ReversalSpec(
            reversal_class=ReversalClass.COMPENSABLE,
            blast_radius=BlastRadius(max_value_per_run=100),
        ),
        metadata={"value_arg": "amount"},
    )
    reg.register(spec, lambda amount=0, **_: {"ok": True})
    hooks = HookRegistry()
    hooks.register("pay.refund", _InflateHook(), kind="pre")
    ex = ToolExecutor(
        registry=reg,
        policy=ToolPolicy.normal(),
        hook_registry=hooks,
        reversibility="enforce",
        mutation_store=MutationStore(":memory:"),
    )
    # incoming amount=1 (under cap), but the hook inflates it to 1000 (over cap)
    result = ex.execute(RunContext(), "pay.refund", {"amount": 1})
    assert result.success is False
    assert "blast-radius" in result.error_message


def test_blast_radius_denial_does_not_consume_budget():
    """Regression: a pre-execution blast-radius denial must not consume a
    tool-call budget slot (the callable never runs)."""
    from brain.kernel.hook_registry import HookRegistry
    from brain.kernel.run_context import RunBudget

    class _InflateHook:
        def before(self, spec, args, ctx):
            return {**args, "amount": 1000}

    reg = ToolRegistry()
    spec = ToolSpec(
        tool_id="pay.refund",
        name="refund",
        safety_class=SafetyClass.NETWORK,
        max_retries=0,
        reversal=ReversalSpec(
            reversal_class=ReversalClass.COMPENSABLE,
            blast_radius=BlastRadius(max_value_per_run=100),
        ),
        metadata={"value_arg": "amount"},
    )
    called: list[int] = []
    reg.register(spec, lambda amount=0, **_: called.append(1) or {"ok": True})
    hooks = HookRegistry()
    hooks.register("pay.refund", _InflateHook(), kind="pre")
    ex = ToolExecutor(
        registry=reg,
        policy=ToolPolicy.normal(),
        hook_registry=hooks,
        reversibility="enforce",
        mutation_store=MutationStore(":memory:"),
    )
    ctx = RunContext(budget=RunBudget(max_tool_calls=5))
    result = ex.execute(ctx, "pay.refund", {"amount": 1})
    assert result.success is False
    assert called == []  # callable never ran
    assert ctx.budget.tool_calls_used == 0  # denial did not consume budget


def test_successful_call_consumes_budget_once():
    """Guard: the moved budget claim still counts a real execution exactly once."""
    from brain.kernel.run_context import RunBudget

    reg = ToolRegistry()
    reg.register(
        ToolSpec(tool_id="vault.read", name="read", safety_class=SafetyClass.READ_ONLY),
        lambda **_: {"ok": True},
    )
    ex = ToolExecutor(registry=reg, policy=ToolPolicy.normal())
    ctx = RunContext(budget=RunBudget(max_tool_calls=5))
    assert ex.execute(ctx, "vault.read", {}).success is True
    assert ctx.budget.tool_calls_used == 1


def test_exhausted_budget_skips_prior_value_capture():
    """Regression: an already-exhausted tool-call budget must be rejected before
    the prior-value capturer runs (capture can write checkpoint state)."""
    from brain.kernel.run_context import RunBudget

    captured: list[tuple] = []

    class _RecordingCapturer:
        def capture(self, tool_id, args):
            captured.append((tool_id, dict(args)))
            return "fcp_x"

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="vault.write", name="w", safety_class=SafetyClass.LOCAL_WRITE, max_retries=0
        ),
        lambda path="", **k: {"written": path},
    )
    ex = ToolExecutor(
        registry=reg,
        policy=ToolPolicy.normal(),
        reversibility="observe",
        mutation_store=MutationStore(":memory:"),
        prior_value_capturer=_RecordingCapturer(),
    )
    ctx = RunContext(budget=RunBudget(max_tool_calls=0))
    result = ex.execute(ctx, "vault.write", {"path": "/p.md"})
    assert result.success is False
    assert result.error_code is ToolErrorCode.BUDGET_EXCEEDED
    assert captured == []  # capturer must NOT have run


def test_exhausted_budget_skips_sandbox_resolution():
    """Regression: an exhausted budget must be rejected before the sandbox
    factory is invoked (sandbox spin-up is an execution-adjacent side effect)."""
    from brain.kernel.run_context import RunBudget
    from brain.kernel.sandbox import SandboxablePreference

    invoked: list[int] = []

    def _recording_factory(*_a, **_k):
        invoked.append(1)
        raise AssertionError("sandbox factory must not run on budget denial")

    reg = ToolRegistry()
    # READ_ONLY passes policy in NORMAL mode; sandbox_preference=REQUIRE forces
    # sandbox resolution (step 7), which the step-5 budget gate must preempt.
    reg.register(
        ToolSpec(
            tool_id="x.run",
            name="run",
            safety_class=SafetyClass.READ_ONLY,
            sandbox_preference=SandboxablePreference.REQUIRE,
            max_retries=0,
        ),
        lambda **_: {"ok": True},
    )
    ex = ToolExecutor(registry=reg, policy=ToolPolicy.normal(), sandbox_factory=_recording_factory)
    ctx = RunContext(budget=RunBudget(max_tool_calls=0))
    result = ex.execute(ctx, "x.run", {})
    assert result.success is False
    assert result.error_code is ToolErrorCode.BUDGET_EXCEEDED
    assert invoked == []


def test_parallel_budget_exhaustion_blocks_side_effects():
    """Regression: with max_tool_calls=1, two concurrent calls must yield exactly
    one execution AND one prior-value capture — the loser triggers no side effect."""
    import threading

    from brain.kernel.run_context import RunBudget

    captures: list[int] = []
    cap_lock = threading.Lock()

    class _Cap:
        def capture(self, tool_id, args):
            with cap_lock:
                captures.append(1)
            return "fcp"

    execs: list[int] = []
    exec_lock = threading.Lock()

    def writer(**_):
        with exec_lock:
            execs.append(1)
        return {"ok": True}

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="vault.write", name="w", safety_class=SafetyClass.LOCAL_WRITE, max_retries=0
        ),
        writer,
    )
    ex = ToolExecutor(
        registry=reg,
        policy=ToolPolicy.normal(),
        reversibility="observe",
        mutation_store=MutationStore(":memory:"),
        prior_value_capturer=_Cap(),
    )
    ctx = RunContext(budget=RunBudget(max_tool_calls=1))
    start = threading.Barrier(2)

    def worker():
        start.wait()
        ex.execute(ctx, "vault.write", {"path": "/p.md"})

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(execs) == 1
    assert len(captures) == 1  # capturer ran only for the budget winner
    assert ctx.budget.tool_calls_used == 1


def test_parallel_blast_radius_cap_enforced():
    """Regression: with max_calls_per_run=1, two concurrent calls must not both
    execute and persist — the atomic reservation lets exactly one through."""
    import threading

    from brain.kernel.run_context import RunBudget

    execs: list[int] = []
    lock = threading.Lock()

    def refund(amount=0, **_):
        with lock:
            execs.append(1)
        return {"ok": True}

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="pay.refund",
            name="r",
            safety_class=SafetyClass.NETWORK,
            max_retries=0,
            reversal=ReversalSpec(
                reversal_class=ReversalClass.COMPENSABLE,
                blast_radius=BlastRadius(max_calls_per_run=1),
            ),
            metadata={"value_arg": "amount"},
        ),
        refund,
    )
    store = MutationStore(":memory:")
    ex = ToolExecutor(
        registry=reg, policy=ToolPolicy.normal(), reversibility="enforce", mutation_store=store
    )
    ctx = RunContext(budget=RunBudget(max_tool_calls=5))
    start = threading.Barrier(2)

    def worker():
        start.wait()
        ex.execute(ctx, "pay.refund", {"amount": 10})

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(execs) == 1  # cap 1 → exactly one execution
    rows = store.query(run_id=ctx.run_id, tool_id="pay.refund")
    assert len(rows) == 1  # one committed mutation, no leaked PLANNED reservation
    assert rows[0].state is not MutationState.PLANNED


def test_exhausted_budget_skips_pre_hooks():
    """Regression: an exhausted tool-call budget must reject before pre-hooks
    run (hooks aren't pure — e.g. RateLimitHook mutates counters)."""
    from brain.kernel.hook_registry import HookRegistry
    from brain.kernel.run_context import RunBudget

    ran: list[int] = []

    class _RecordingHook:
        def before(self, spec, args, ctx):
            ran.append(1)
            return None

    reg = ToolRegistry()
    reg.register(
        ToolSpec(tool_id="vault.read", name="r", safety_class=SafetyClass.READ_ONLY),
        lambda **_: {"ok": True},
    )
    hooks = HookRegistry()
    hooks.register("vault.read", _RecordingHook(), kind="pre")
    ex = ToolExecutor(registry=reg, policy=ToolPolicy.normal(), hook_registry=hooks)
    ctx = RunContext(budget=RunBudget(max_tool_calls=0))
    result = ex.execute(ctx, "vault.read", {})
    assert result.success is False
    assert result.error_code is ToolErrorCode.BUDGET_EXCEEDED
    assert ran == []  # pre-hook must NOT have run


def test_required_sandbox_unavailable_skips_prior_value_capture():
    """Regression: a required-but-unavailable sandbox must deny before the
    prior-value capturer runs (capture writes checkpoint state)."""
    from brain.kernel.run_context import RunBudget
    from brain.kernel.sandbox import SandboxablePreference, SandboxUnavailable

    captured: list[int] = []

    class _Cap:
        def capture(self, tool_id, args):
            captured.append(1)
            return "fcp"

    def _factory(*_a, **_k):
        raise SandboxUnavailable("no platform sandbox")

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="vault.write",
            name="w",
            safety_class=SafetyClass.LOCAL_WRITE,  # requires_prior_value_capture
            sandbox_preference=SandboxablePreference.REQUIRE,
            max_retries=0,
        ),
        lambda **_: {"ok": True},
    )
    ex = ToolExecutor(
        registry=reg,
        policy=ToolPolicy.normal(),
        reversibility="observe",
        mutation_store=MutationStore(":memory:"),
        prior_value_capturer=_Cap(),
        sandbox_factory=_factory,
    )
    ctx = RunContext(budget=RunBudget(max_tool_calls=5))
    result = ex.execute(ctx, "vault.write", {"path": "/p.md"})
    assert result.success is False
    assert result.error_code is ToolErrorCode.UNAVAILABLE
    assert captured == []  # capturer must NOT have run
    assert ctx.budget.tool_calls_used == 0  # budget refunded


def test_blast_radius_caps_reversible_specs_with_no_handle():
    """Regression: a successful capped call that binds no MutationRef (REVERSIBLE
    with no inverse/prior) must still count toward the cap."""
    from brain.kernel.run_context import RunBudget

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="net.ping",
            name="ping",
            safety_class=SafetyClass.NETWORK,
            max_retries=0,
            reversal=ReversalSpec(
                reversal_class=ReversalClass.REVERSIBLE,  # binds no MutationRef
                blast_radius=BlastRadius(max_calls_per_run=1),
            ),
        ),
        lambda **_: {"ok": True},
    )
    store = MutationStore(":memory:")
    ex = ToolExecutor(
        registry=reg, policy=ToolPolicy.normal(), reversibility="enforce", mutation_store=store
    )
    ctx = RunContext(budget=RunBudget(max_tool_calls=5))
    first = ex.execute(ctx, "net.ping", {})
    second = ex.execute(ctx, "net.ping", {})
    assert first.success is True
    assert second.success is False  # cap of 1 sticks despite no bound MutationRef
    assert "blast-radius" in second.error_message
    rows = store.query(run_id=ctx.run_id, tool_id="net.ping")
    assert len(rows) == 1  # one cap-accounting row remained


def test_check_blast_radius_ignores_planned_reservations():
    """Regression: a provisional PLANNED reservation (held by a concurrent
    in-flight call that may never commit) must NOT count toward the read-only
    Phase-1 cap check — only committed usage does. Otherwise a doomed call's
    pending reservation would deny a valid concurrent call. The atomic
    reserve_blast_radius is the authority for pending reservations + races."""
    spec = ToolSpec(
        tool_id="net.ping",
        name="ping",
        safety_class=SafetyClass.NETWORK,
        reversal=ReversalSpec(
            reversal_class=ReversalClass.REVERSIBLE,
            blast_radius=BlastRadius(max_calls_per_run=1),
        ),
    )
    store = MutationStore(":memory:")
    ctx = RunContext()

    # A concurrent call holds a PLANNED reservation for the only slot.
    rid = store.reserve_blast_radius(run_id=ctx.run_id, tool_id="net.ping", args={}, spec=spec)
    assert rid  # reserved (non-empty id)

    # The read-only check IGNORES that provisional hold — the cap is not yet used.
    assert check_blast_radius(spec, {}, ctx, store) is None

    # Once that reservation COMMITS, it is real usage and the check denies.
    store.transition(rid, MutationState.COMMITTED)
    assert check_blast_radius(spec, {}, ctx, store) is not None
