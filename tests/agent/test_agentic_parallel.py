"""Tests for wave-based parallel step execution (Phase 1)."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

from brain.agent.agentic import _compute_waves, _execute_plan, _run_step, AgenticRuntime
from brain.kernel.run_context import RunBudget, RunContext
from brain.tasks.model import Plan, PlanStep
from brain.institutional.models import AgentRole, DecisionRight


# ---------------------------------------------------------------------------
# _compute_waves unit tests
# ---------------------------------------------------------------------------


def _step(step_id: str, depends_on: list[str] | None = None) -> PlanStep:
    return PlanStep(step_id=step_id, description=f"step {step_id}", depends_on=depends_on or [])


def test_compute_waves_independent_steps_single_wave():
    """3 independent steps → 1 wave of 3."""
    steps = [_step("a"), _step("b"), _step("c")]
    waves = _compute_waves(steps)
    assert len(waves) == 1
    assert len(waves[0]) == 3


def test_compute_waves_chain_three_waves():
    """A→B→C chain → 3 waves of 1 each."""
    steps = [_step("a"), _step("b", ["a"]), _step("c", ["b"])]
    waves = _compute_waves(steps)
    assert len(waves) == 3
    assert waves[0][0].step_id == "a"
    assert waves[1][0].step_id == "b"
    assert waves[2][0].step_id == "c"


def test_compute_waves_diamond():
    """Diamond: A→B, A→C, B→D, C→D → 3 waves: [A], [B,C], [D]."""
    steps = [_step("a"), _step("b", ["a"]), _step("c", ["a"]), _step("d", ["b", "c"])]
    waves = _compute_waves(steps)
    assert len(waves) == 3
    wave_ids = [sorted(s.step_id for s in w) for w in waves]
    assert wave_ids[0] == ["a"]
    assert wave_ids[1] == ["b", "c"]
    assert wave_ids[2] == ["d"]


def test_compute_waves_single_step():
    steps = [_step("only")]
    waves = _compute_waves(steps)
    assert len(waves) == 1
    assert waves[0][0].step_id == "only"


def test_compute_waves_empty():
    assert _compute_waves([]) == []


def test_compute_waves_cycle_guard():
    """Cycle guard: if no step is ready, fall back to first remaining."""
    a = PlanStep(step_id="a", description="a", depends_on=["b"])
    b = PlanStep(step_id="b", description="b", depends_on=["a"])
    waves = _compute_waves([a, b])
    assert len(waves) == 2


# ---------------------------------------------------------------------------
# _execute_plan unit tests
# ---------------------------------------------------------------------------


def _make_plan(steps: list[PlanStep]) -> Plan:
    return Plan(goal="test", steps=steps)


def test_execute_plan_dry_run_computes_waves():
    """dry_run=True still computes waves and returns artifacts without errors."""
    steps = [_step("a"), _step("b"), _step("c")]
    plan = _make_plan(steps)
    ctx = RunContext.create(agent_name="test")
    artifacts, p_count = _execute_plan(plan, ctx, registry=None, dry_run=True, extra_steps=None)
    assert len(artifacts) == 3
    assert all(a.ok for a in artifacts)
    assert p_count == 3  # 3 independent steps → 1 wave of 3


def test_execute_plan_chain_no_parallel():
    """A→B→C chain executes sequentially; parallel_count=0."""
    steps = [_step("a"), _step("b", ["a"]), _step("c", ["b"])]
    plan = _make_plan(steps)
    ctx = RunContext.create(agent_name="test")
    artifacts, p_count = _execute_plan(plan, ctx, registry=None, dry_run=True, extra_steps=None)
    assert len(artifacts) == 3
    assert p_count == 0  # all waves of size 1


def test_execute_plan_returns_tuple():
    steps = [_step("x")]
    plan = _make_plan(steps)
    ctx = RunContext.create(agent_name="test")
    result = _execute_plan(plan, ctx, registry=None, dry_run=True, extra_steps=None)
    assert isinstance(result, tuple)
    assert len(result) == 2


def test_execute_plan_budget_exhausted_before_wave():
    """Wave is skipped entirely when budget is already zero before it starts."""
    steps = [_step("a"), _step("b"), _step("c")]
    plan = _make_plan(steps)
    ctx = RunContext.create(agent_name="test", budget=RunBudget(max_tool_calls=0))
    # Exhaust by setting used == max (budget starts at 0 max already)
    artifacts, p_count = _execute_plan(plan, ctx, registry=None, dry_run=False, extra_steps=None)
    assert all(a.ok is False for a in artifacts)
    assert all("budget exhausted" in (a.error or "") for a in artifacts)


def test_execute_plan_artifacts_cover_all_steps():
    """One artifact returned per step regardless of wave structure."""
    steps = [_step("x"), _step("y"), _step("z", ["x"])]
    plan = _make_plan(steps)
    ctx = RunContext.create(agent_name="test")
    artifacts, _ = _execute_plan(plan, ctx, registry=None, dry_run=True, extra_steps=None)
    assert {a.step_id for a in artifacts} == {"x", "y", "z"}


def test_execute_plan_blocks_dependents_when_prerequisite_fails():
    steps = [
        PlanStep(step_id="a", description="a", tool_id="tool.a"),
        PlanStep(step_id="b", description="b", tool_id="tool.b", depends_on=["a"]),
    ]
    plan = _make_plan(steps)
    ctx = RunContext.create(agent_name="test")

    artifacts, _ = _execute_plan(plan, ctx, registry=None, dry_run=False, extra_steps=None)

    by_id = {artifact.step_id: artifact for artifact in artifacts}
    assert by_id["a"].ok is False
    assert by_id["a"].error == "no registry configured"
    assert by_id["b"].ok is False
    assert "blocked by failed dependencies: a" == by_id["b"].error


def test_execute_plan_blocks_missing_dependencies():
    steps = [PlanStep(step_id="b", description="b", tool_id="tool.b", depends_on=["ghost"])]
    plan = _make_plan(steps)
    ctx = RunContext.create(agent_name="test")

    artifacts, _ = _execute_plan(plan, ctx, registry=None, dry_run=False, extra_steps=None)

    assert len(artifacts) == 1
    assert artifacts[0].ok is False
    assert artifacts[0].error == "blocked by missing dependencies: ghost"


def test_run_step_denies_execution_when_role_lacks_execute_right():
    step = PlanStep(
        step_id="a",
        description="mutating tool call",
        tool_id="tool.a",
        owner_role=AgentRole.PLANNER,
        decision_right=DecisionRight.PROPOSE,
    )
    ctx = RunContext.create(agent_name="test")
    executor = MagicMock()

    artifact = _run_step(step, ctx, executor, dry_run=False)

    assert artifact.ok is False
    assert "institutional protocol denied execution" in (artifact.error or "")
    assert "lacks decision_right=execute" in (artifact.error or "")
    executor.execute.assert_not_called()


# ---------------------------------------------------------------------------
# Thread-safety: RunBudget concurrent mutations
# ---------------------------------------------------------------------------


def test_run_budget_claim_tool_call_atomic():
    """N threads claiming from a budget of N: exactly N succeed, none over-claim."""
    n = 20
    budget = RunBudget(max_tool_calls=n)
    results = []
    barrier = threading.Barrier(n)

    def worker():
        barrier.wait()  # all threads start at the same instant
        results.append(budget.claim_tool_call())

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(True) == n
    assert results.count(False) == 0
    assert budget.tool_calls_used == n


def test_run_budget_claim_tool_call_does_not_exceed_max():
    """Claiming from N+5 threads against a budget of N: exactly N succeed."""
    n = 10
    extra = 5
    budget = RunBudget(max_tool_calls=n)
    results = []
    barrier = threading.Barrier(n + extra)

    def worker():
        barrier.wait()
        results.append(budget.claim_tool_call())

    threads = [threading.Thread(target=worker) for _ in range(n + extra)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(True) == n
    assert results.count(False) == extra
    assert budget.tool_calls_used == n


def test_run_budget_add_latency_atomic():
    """N threads each adding 1.0 ms → total == N (no lost updates)."""
    n = 50
    budget = RunBudget()
    barrier = threading.Barrier(n)

    def worker():
        barrier.wait()
        budget.add_latency(1.0)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert budget.latency_ms_used == pytest.approx(float(n))


def test_run_context_next_span_id_unique_under_concurrency():
    """next_span_id() called from N threads must produce N distinct IDs."""
    ctx = RunContext.create(agent_name="test")
    ids: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(30)

    def worker():
        barrier.wait()
        sid = ctx.next_span_id()
        with lock:
            ids.append(sid)

    threads = [threading.Thread(target=worker) for _ in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(ids) == 30
    assert len(set(ids)) == 30  # all unique


# ---------------------------------------------------------------------------
# Future exception defence in wave loop
# ---------------------------------------------------------------------------


def test_execute_plan_future_exception_becomes_artifact():
    """If a future raises (unexpected), the wave loop catches it and produces a failed artifact."""
    from brain.agent.agentic import _run_step

    step = _step("boom")
    plan = _make_plan([step, _step("ok")])  # 2 independent steps → 1 wave of 2
    ctx = RunContext.create(agent_name="test")

    # Patch _run_step to raise on "boom" step — bypasses _run_step's own try/except
    original_run_step = _run_step

    def patched_run_step(s, ctx, executor, dry_run):
        if s.step_id == "boom":
            raise RuntimeError("simulated future-level failure")
        return original_run_step(s, ctx, executor, dry_run)

    with patch("brain.agent.agentic._run_step", side_effect=patched_run_step):
        artifacts, _ = _execute_plan(plan, ctx, registry=None, dry_run=True, extra_steps=None)

    boom_art = next(a for a in artifacts if a.step_id == "boom")
    assert boom_art.ok is False
    assert "future error" in (boom_art.error or "")


# ---------------------------------------------------------------------------
# AgenticRuntime integration test
# ---------------------------------------------------------------------------


def test_agentic_runtime_parallel_steps_field():
    """AgenticRuntime.run() returns a record with parallel_steps >= 0."""
    mock_plan = Plan(
        goal="test goal",
        steps=[_step("s1"), _step("s2"), _step("s3")],
    )
    mock_critique = MagicMock()
    mock_critique.passed = True
    mock_critique.repair_steps = []

    with (
        patch("brain.agent.agentic._AgenticCritic") as MockCritic,
        patch("brain.tasks.llm_planner.LLMPlanner") as MockPlanner,
        patch("brain.providers.router.ModelRouter"),
    ):
        mock_planner_inst = MockPlanner.return_value
        mock_planner_inst.plan.return_value = mock_plan
        mock_critic_inst = MockCritic.return_value
        mock_critic_inst.critique.return_value = mock_critique

        with patch("brain.agent.agentic._AgenticCritic", return_value=mock_critic_inst):
            with patch("brain.tasks.llm_planner.LLMPlanner", return_value=mock_planner_inst):
                ctx = RunContext.create(agent_name="test")
                ctx.metadata["dry_run"] = True
                runtime = AgenticRuntime()
                record = runtime.run("test goal", ctx)

    assert record.parallel_steps >= 0
