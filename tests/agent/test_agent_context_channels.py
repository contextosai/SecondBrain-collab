from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from brain.agent.context_channels import (
    advance_agentic_context_channels,
    build_initial_agentic_context_channels,
    credibility_label,
    render_context_channels,
)
from brain.institutional.models import ReconciliationStatus
from brain.kernel import RunContext
from brain.tasks.model import Critique, Plan, PlanStep, StepArtifact


class _FakeInstitutional:
    def __init__(self) -> None:
        self.run_graph = SimpleNamespace(
            uncertainty=[],
            contradictions=[],
            reconciliation_status=ReconciliationStatus.NONE,
        )

    def model_dump(self, mode: str = "json") -> dict:
        _ = mode
        return {"source": "fake"}


class _FakePlanner:
    def __init__(self, *args, **kwargs) -> None:
        _ = (args, kwargs)
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0

    def plan(self, goal, ctx, available_tool_ids, max_iterations=None):
        _ = (ctx, available_tool_ids, max_iterations)
        return Plan(
            goal=goal,
            steps=[
                PlanStep(
                    step_id="s1",
                    description="Collect direct evidence",
                    success_criteria="Evidence is present",
                )
            ],
            max_iterations=1,
        )


class _FakeCritic:
    def __init__(self, *args, **kwargs) -> None:
        _ = (args, kwargs)
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0

    def critique(self, plan, artifacts, ctx, *, iteration, goal):
        _ = (artifacts, ctx, iteration, goal)
        return Critique(plan_id=plan.plan_id, passed=True)


def test_credibility_label_matches_review_rubric() -> None:
    assert credibility_label(0.95) == "trustworthy"
    assert credibility_label(0.80) == "highly_plausible"
    assert credibility_label(0.60) == "plausible"
    assert credibility_label(0.40) == "speculative"
    assert credibility_label(0.10) == "misguided"


def test_context_channels_filter_low_credibility_timeline_and_keep_gaps() -> None:
    plan = Plan(
        goal="investigate alert",
        steps=[
            PlanStep(step_id="ok", description="Collect logs", success_criteria="logs found"),
            PlanStep(
                step_id="bad", description="Check identity", success_criteria="identity found"
            ),
        ],
    )
    channels = build_initial_agentic_context_channels(plan.goal, plan)

    updated = advance_agentic_context_channels(
        channels,
        goal=plan.goal,
        plan=plan,
        artifacts=[
            StepArtifact(
                step_id="ok",
                text_output="Package operation had direct log evidence",
                tool_result={"event_count": 42},
            ),
            StepArtifact(step_id="bad", ok=False, error="identity source unavailable"),
        ],
        critique=Critique(
            plan_id=plan.plan_id,
            passed=False,
            failures=["bad: identity evidence missing"],
        ),
        iteration=1,
    )

    assert len(updated.review) == 2
    assert {event.evidence_refs[0] for event in updated.timeline} == {"ok"}
    assert updated.timeline_confidence >= 0.70
    assert updated.gaps == ["bad: identity evidence missing", "bad: identity source unavailable"]

    rendered = render_context_channels(updated)
    assert "Director journal:" in rendered
    assert "Critic review:" in rendered
    assert "Critic timeline" in rendered
    assert "Open gaps:" in rendered


def test_agentic_runtime_persists_context_channel_bundle(monkeypatch) -> None:
    from brain.agent.agentic import AgenticRuntime

    monkeypatch.setattr("brain.agent.agentic._AgenticCritic", _FakeCritic)
    monkeypatch.setattr(
        "brain.agent.agentic._execute_plan",
        lambda *args, **kwargs: (
            [
                StepArtifact(
                    step_id="s1",
                    text_output="Evidence is present in the direct tool output",
                    tool_result={"rows": 1},
                )
            ],
            0,
        ),
    )
    monkeypatch.setattr("brain.agent.agentic._synthesize", lambda goal, artifacts: "done")
    monkeypatch.setattr(
        "brain.agent.agentic.build_agentic_artifacts",
        lambda record, ctx: _FakeInstitutional(),
    )
    monkeypatch.setattr("brain.agent.agentic._store_episode", lambda record, ctx: None)
    monkeypatch.setattr(
        "brain.agent.agentic.AgenticRuntime._persist_trace",
        lambda self, record, ctx: None,
    )

    with patch("brain.tasks.llm_planner.LLMPlanner", _FakePlanner):
        with patch("brain.providers.router.ModelRouter", lambda override_provider=None: object()):
            runtime = AgenticRuntime()
            ctx = RunContext.create(agent_name="agentic", intent="investigate alert")
            record = runtime.run("investigate alert", ctx, max_iterations=1)

    assert record.context_channels.journal
    assert record.context_channels.review[0].source_step_ids == ["s1"]
    assert record.context_channels.timeline[0].evidence_refs == ["s1"]
    assert record.context_channels.timeline_confidence >= 0.70
    dumped = record.model_dump(mode="json")["context_channels"]
    assert dumped["timeline"][0]["evidence_refs"] == ["s1"]
