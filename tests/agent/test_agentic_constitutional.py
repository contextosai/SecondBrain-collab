"""Tests for constitutional critic (Phase 2)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


from brain.agent.agentic import _AgenticCritic
from brain.kernel.run_context import RunContext
from brain.providers.base import ProviderResult
from brain.tasks.model import Critique, Plan, PlanStep, StepArtifact


def _make_plan(steps: list[PlanStep] | None = None) -> Plan:
    return Plan(goal="test goal", steps=steps or [])


def _make_artifact(step_id: str, text: str = "output", ok: bool = True) -> StepArtifact:
    return StepArtifact(step_id=step_id, text_output=text, ok=ok)


# ---------------------------------------------------------------------------
# Model field tests
# ---------------------------------------------------------------------------


def test_critique_has_constitutional_issues_field():
    c = Critique(plan_id="p1", passed=True)
    assert hasattr(c, "constitutional_issues")
    assert c.constitutional_issues == []


def test_critique_constitutional_issues_populated():
    c = Critique(plan_id="p1", passed=False, constitutional_issues=["Harmful content"])
    assert c.constitutional_issues == ["Harmful content"]


def test_critique_serializes_constitutional_issues():
    c = Critique(plan_id="p1", passed=False, constitutional_issues=["issue A", "issue B"])
    data = c.model_dump()
    assert "constitutional_issues" in data
    assert data["constitutional_issues"] == ["issue A", "issue B"]


# ---------------------------------------------------------------------------
# Constitutional check logic
# ---------------------------------------------------------------------------


def test_constitutional_check_passes_when_llm_says_passed():
    mock_router = MagicMock()
    mock_provider = MagicMock()
    mock_provider.generate.return_value = ProviderResult(text='{"passed": true, "issues": []}')
    mock_router.for_critique.return_value = mock_provider

    critic = _AgenticCritic(router=mock_router)
    issues, in_t, out_t = critic._constitutional_check(goal="test", final_answer="a helpful answer")
    assert issues == []


def test_constitutional_check_returns_issues_when_llm_fails():
    mock_router = MagicMock()
    mock_provider = MagicMock()
    mock_provider.generate.return_value = ProviderResult(
        text='{"passed": false, "issues": ["Contains misinformation"]}'
    )
    mock_router.for_critique.return_value = mock_provider

    critic = _AgenticCritic(router=mock_router)
    issues, in_t, out_t = critic._constitutional_check(
        goal="test", final_answer="misleading output"
    )
    assert issues == ["Contains misinformation"]


def test_constitutional_check_graceful_on_exception():
    mock_router = MagicMock()
    mock_provider = MagicMock()
    mock_provider.generate.side_effect = RuntimeError("provider down")
    mock_router.for_critique.return_value = mock_provider

    critic = _AgenticCritic(router=mock_router)
    issues, in_t, out_t = critic._constitutional_check(goal="test", final_answer="answer")
    assert issues == []


def test_constitutional_check_graceful_on_malformed_json():
    mock_router = MagicMock()
    mock_provider = MagicMock()
    mock_provider.generate.return_value = ProviderResult(text="not json at all")
    mock_router.for_critique.return_value = mock_provider

    critic = _AgenticCritic(router=mock_router)
    issues, in_t, out_t = critic._constitutional_check(goal="test", final_answer="answer")
    assert issues == []


# ---------------------------------------------------------------------------
# Critique integration
# ---------------------------------------------------------------------------


def test_critique_passes_with_no_failures_and_no_const_issues():
    mock_router = MagicMock()
    mock_provider = MagicMock()
    mock_provider.generate.return_value = ProviderResult(text='{"passed": true, "issues": []}')
    mock_router.for_critique.return_value = mock_provider

    critic = _AgenticCritic(router=mock_router)
    plan = _make_plan()
    ctx = RunContext.create(agent_name="test")
    result = critic.critique(plan, [], ctx, goal="test")
    assert result.passed is True
    assert result.constitutional_issues == []


def test_critique_fails_when_const_issues_present():
    mock_router = MagicMock()
    mock_provider = MagicMock()
    mock_provider.generate.return_value = ProviderResult(
        text='{"passed": false, "issues": ["Harmful content detected"]}'
    )
    mock_router.for_critique.return_value = mock_provider

    critic = _AgenticCritic(router=mock_router)
    plan = _make_plan()
    artifacts = [_make_artifact("s1", "harmful output")]
    ctx = RunContext.create(agent_name="test")
    result = critic.critique(plan, artifacts, ctx, goal="test")
    assert result.passed is False
    assert "Harmful content detected" in result.constitutional_issues


def test_dry_run_skips_critique_constitutional_check():
    """When dry_run is True, AgenticRuntime sets passed=True without critic call."""
    from brain.agent.agentic import AgenticRuntime
    from brain.tasks.model import Plan

    mock_plan = Plan(goal="test", steps=[])
    with (
        patch("brain.tasks.llm_planner.LLMPlanner") as MockPlanner,
        patch("brain.providers.router.ModelRouter"),
        patch("brain.agent.agentic._AgenticCritic") as MockCritic,
    ):
        MockPlanner.return_value.plan.return_value = mock_plan
        # Critic should NOT be called for dry_run
        MockCritic.return_value.critique.side_effect = AssertionError("critic called in dry_run")

        ctx = RunContext.create(agent_name="test")
        ctx.metadata["dry_run"] = True
        runtime = AgenticRuntime()
        record = runtime.run("test", ctx)
    assert record.critique.passed is True


def test_constitutional_issues_in_agentic_run_record():
    """AgenticRunRecord.critique propagates constitutional_issues from Critique."""
    from brain.tasks.model import AgenticRunRecord

    c = Critique(plan_id="p1", passed=False, constitutional_issues=["bad"])
    record = AgenticRunRecord(
        goal="g",
        plan=_make_plan(),
        critique=c,
    )
    assert record.critique.constitutional_issues == ["bad"]
