from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


@dataclass
class _FakeResult:
    question: str = "run workflow weekly_report"
    answer: str = "Ran the weekly report workflow."
    intent: str = "workflow"
    context_items_used: int = 4
    sql_executed: bool = False
    workflow_run: bool = True
    workflow_id: str | None = "weekly_report"
    run_id: str = "da:test"
    sources: list[str] | None = None
    data_rows: int = 0
    anomalies: list[str] | None = None
    confidence: float = 0.91
    confidence_reasons: list[str] | None = None
    assumptions: list[str] | None = None
    corrections: list[dict] | None = None
    semantic_plan: dict | None = None
    analysis_artifacts: dict | None = None
    suggested_actions: list[dict] | None = None
    action_results: list[dict] | None = None
    verification_checks: list[dict] | None = None
    packaging_profile: dict | None = None
    plan: str = "retrieve -> run_workflow -> synthesize"
    agentic: bool = True
    iterations: int = 1
    intent_strategy: str = "llm"
    step_artifacts: list[dict] | None = None
    debug: dict | None = None
    degraded: bool = False
    degradation_reason: str | None = None
    provider_failures: list[dict[str, str]] | None = None

    def __post_init__(self) -> None:
        self.sources = self.sources or ["workflow://weekly_report"]
        self.anomalies = self.anomalies or []
        self.confidence_reasons = self.confidence_reasons or []
        self.assumptions = self.assumptions or []
        self.corrections = self.corrections or []
        self.semantic_plan = self.semantic_plan or {"analysis_type": "workflow"}
        self.analysis_artifacts = self.analysis_artifacts or {}
        self.suggested_actions = self.suggested_actions or []
        self.action_results = self.action_results or []
        self.verification_checks = self.verification_checks or []
        self.packaging_profile = self.packaging_profile or {}
        self.step_artifacts = self.step_artifacts or []
        self.debug = self.debug or {}
        self.provider_failures = self.provider_failures or []

    def to_dict(self) -> dict:
        return self.__dict__.copy()


class _FakeDataAgent:
    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs

    def answer(self, question: str) -> _FakeResult:
        return _FakeResult(question=question)


def test_data_agent_ask_uses_agent_result_for_intent_and_runtime_context(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setattr("brain.data_agent.DataAgent", _FakeDataAgent)
    monkeypatch.setattr(
        "brain.data_agent.classify_query",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not be called")),
    )

    result = runner.invoke(app, ["data-agent", "ask", "run workflow weekly_report"])

    assert result.exit_code == 0
    assert "strategy=llm" in result.stdout
    assert "Workflow target:" in result.stdout
    assert "weekly_report" in result.stdout
    assert "Runtime context" in result.stdout
    assert "Context items" not in result.stdout


def test_data_agent_status_uses_shared_readiness_for_offline_index(test_env, monkeypatch):
    _ = test_env
    from brain.runtime.readiness import CliReadiness

    monkeypatch.setattr(
        "brain.runtime.readiness.collect_cli_readiness",
        lambda: CliReadiness(
            config_path=test_env["temp_dir"] / "cfg.yaml",
            config_present=True,
            vault_path=test_env["vault"],
            vault_exists=True,
            vault_doc_count=2,
            provider_names=("openai",),
            promoted_knowledge_ready=True,
            promoted_knowledge_count=7,
            context_index_ready=True,
            context_item_count=5,
            recent_session_count=0,
            recent_session_ids=(),
            db_path=test_env["state"] / "events.db",
        ),
    )
    monkeypatch.setattr(
        "brain.runtime.readiness.context_index_layers",
        lambda _db_path: (("ANNOTATION", 2), ("MEMORY", 3)),
    )
    monkeypatch.setattr(
        "brain.runtime.readiness.default_synthesis_provider_status",
        lambda _settings=None: ("openai", True, "openai via OPENAI_API_KEY"),
    )
    monkeypatch.setattr(
        "brain.workflows.WorkflowRegistry",
        lambda *args, **kwargs: type("R", (), {"list_workflows": lambda self: ["wf1", "wf2"]})(),
    )

    result = runner.invoke(app, ["data-agent", "status"])

    assert result.exit_code == 0
    assert "Promoted knowledge" in result.stdout
    assert "7 promoted records" in result.stdout
    assert "Offline context index" in result.stdout
    assert "5 items (ANNOTATION=2, MEMORY=3)" in result.stdout
    assert "openai via OPENAI_API_KEY" in result.stdout


def test_data_agent_status_guides_capture_or_ingest_when_context_missing(test_env, monkeypatch):
    _ = test_env
    from brain.runtime.readiness import CliReadiness

    monkeypatch.setattr(
        "brain.runtime.readiness.collect_cli_readiness",
        lambda: CliReadiness(
            config_path=test_env["temp_dir"] / "cfg.yaml",
            config_present=True,
            vault_path=test_env["vault"],
            vault_exists=True,
            vault_doc_count=0,
            provider_names=(),
            promoted_knowledge_ready=False,
            promoted_knowledge_count=0,
            context_index_ready=False,
            context_item_count=0,
            recent_session_count=0,
            recent_session_ids=(),
            db_path=test_env["state"] / "events.db",
        ),
    )
    monkeypatch.setattr("brain.runtime.readiness.context_index_layers", lambda _db_path: ())
    monkeypatch.setattr(
        "brain.runtime.readiness.default_synthesis_provider_status",
        lambda _settings=None: (None, False, "No provider configured"),
    )
    monkeypatch.setattr(
        "brain.workflows.WorkflowRegistry",
        lambda *args, **kwargs: type("R", (), {"list_workflows": lambda self: []})(),
    )

    result = runner.invoke(app, ["data-agent", "status"])

    assert result.exit_code == 0
    assert "sb capture" in result.stdout
    assert "sb ingest vault/" in result.stdout
    assert "sb context index" in result.stdout


def test_data_agent_plan_describes_compiled_runtime_context(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setattr(
        "brain.data_agent.classify_query",
        lambda question: SimpleNamespace(
            intent=SimpleNamespace(value="code"),
            confidence=0.88,
            workflow_id=None,
            signals=["api", "class"],
        ),
    )

    class _FakePlanAgent:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs

        def _resolve_semantics(self, question, classified):
            return SimpleNamespace(
                analysis_type="code_lookup",
                audience="engineer",
                metrics=[],
                dimensions=[],
                candidate_sources=["codebase", "docs"],
            )

    monkeypatch.setattr("brain.data_agent.DataAgent", _FakePlanAgent)

    result = runner.invoke(app, ["data-agent", "plan", "How does ContextRetriever work?"])

    assert result.exit_code == 0
    assert "compiled runtime context" in result.stdout
    assert "6-layer pyramid" not in result.stdout
    assert "code-enriched runtime context" in result.stdout
