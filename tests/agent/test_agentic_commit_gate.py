from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from brain.kernel import RunContext
from brain.tasks.model import AgenticRunRecord, Critique, Plan


class _FakeInstitutional:
    def __init__(self) -> None:
        self.run_graph = SimpleNamespace(
            uncertainty=[],
            contradictions=[],
            reconciliation_status="none",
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
        return Plan(goal=goal, steps=[], max_iterations=1)


class _FakeCritic:
    def __init__(self, *args, **kwargs) -> None:
        _ = (args, kwargs)
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0

    def critique(self, plan, artifacts, ctx, *, iteration, goal):
        _ = (plan, artifacts, ctx, iteration, goal)
        return Critique(plan_id="p1", passed=True)


class _FakeGate:
    def __init__(self) -> None:
        self.calls = []

    def finalize(self, root, *, summary):
        self.calls.append((root, summary))
        return SimpleNamespace(
            ok=True,
            smoke_ran=True,
            smoke_passed=True,
            committed=True,
            stashed=False,
            progress_appended=True,
            commit_sha="abc123",
            stash_ref="",
            files_touched=["demo.py"],
            error="",
        )


def test_agentic_runtime_attaches_commit_gate_result(tmp_path, monkeypatch):
    from brain.agent.agentic import AgenticRuntime

    gate = _FakeGate()
    monkeypatch.setattr("brain.agent.agentic._AgenticCritic", _FakeCritic)
    monkeypatch.setattr("brain.agent.agentic._execute_plan", lambda *args, **kwargs: ([], 0))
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
            runtime = AgenticRuntime(commit_gate=gate, commit_gate_root=tmp_path)
            ctx = RunContext.create(agent_name="agentic", intent="ship it")
            record = runtime.run("ship it", ctx, max_iterations=1)

    payload = record.institutional_artifacts["commit_gate"]
    assert payload["ok"] is True
    assert payload["commit_sha"] == "abc123"
    assert payload["files_touched"] == ["demo.py"]
    assert gate.calls


def test_agentic_runtime_skips_commit_gate_for_dry_run(tmp_path):
    from brain.agent.agentic import AgenticRuntime

    runtime = AgenticRuntime(commit_gate=_FakeGate(), commit_gate_root=tmp_path)
    plan = Plan(goal="g", steps=[])
    record = AgenticRunRecord(
        goal="g", plan=plan, critique=Critique(plan_id=plan.plan_id, passed=True)
    )
    record.dry_run = True
    assert runtime._finalize_commit_gate(record) is None
