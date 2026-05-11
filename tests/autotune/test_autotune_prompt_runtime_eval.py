from __future__ import annotations

import shutil
from pathlib import Path

from brain.agent_harness import AgentRunTraceStore
from brain.autotune.evaluators.prompts import PromptEvaluator
from brain.autotune.registry import LaneRegistry


def test_prompt_runtime_evaluator_smoke() -> None:
    spec = LaneRegistry().get("repl_prompt")
    result = PromptEvaluator().evaluate(
        spec=spec,
        workspace_root=Path.cwd(),
        run_id="smoke",
        pack="smoke",
    )

    assert result.primary_metric_name == "prompt_task_success_rate"
    assert 0.0 <= result.primary_metric_value <= 1.0
    assert result.guard_metrics["tool_correctness_rate"] >= 0.0
    assert len(result.case_details) >= 3
    assert any(detail.tools_used for detail in result.case_details)


def test_prompt_runtime_evaluator_can_emit_agent_run_traces(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    trace_state_dir = temp_dir / "state"

    result = PromptEvaluator(trace_state_dir=trace_state_dir).evaluate(
        spec=spec,
        workspace_root=Path.cwd(),
        run_id="trace-smoke",
        pack="smoke",
    )

    traces = AgentRunTraceStore(trace_state_dir).list()
    assert len(traces) >= len(result.case_details)
    assert all(trace.task_run is not None for trace in traces)
    assert {trace.metadata.get("source") for trace in traces} == {"autotune_prompt_eval"}


def test_prompt_runtime_evaluator_respects_prompt_injection(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    workspace = temp_dir / "workspace"
    (workspace / "brain" / "prompts" / "specs" / "agents").mkdir(parents=True, exist_ok=True)
    (workspace / "brain" / "autotune" / "fixtures").mkdir(parents=True, exist_ok=True)
    shutil.copy(
        Path.cwd() / spec.mutable_paths[0],
        workspace / spec.mutable_paths[0],
    )
    for fixture_name in (
        "repl_prompt.yaml",
        "repl_prompt.core.yaml",
        "repl_prompt.smoke.yaml",
        "repl_prompt.regression.yaml",
    ):
        shutil.copy(
            Path.cwd() / "brain" / "autotune" / "fixtures" / fixture_name,
            workspace / "brain" / "autotune" / "fixtures" / fixture_name,
        )

    evaluator = PromptEvaluator()
    good = evaluator.evaluate(
        spec=spec,
        workspace_root=workspace,
        run_id="good",
        pack="smoke",
    )

    prompt_path = workspace / spec.mutable_paths[0]
    prompt_path.write_text(
        (
            "id: agent.profile.default\n"
            'version: "1.0.0"\n'
            "status: active\n"
            "kind: text\n"
            "engine: minimal\n"
            "description: stripped prompt\n"
            "tags: [test]\n"
            "text: |\n"
            "  You are an assistant.\n"
            "  Answer at length and use tools freely.\n"
        ),
        encoding="utf-8",
    )
    bad = evaluator.evaluate(
        spec=spec,
        workspace_root=workspace,
        run_id="bad",
        pack="smoke",
    )

    assert good.primary_metric_value > bad.primary_metric_value
    assert good.guard_metrics["tool_correctness_rate"] >= bad.guard_metrics["tool_correctness_rate"]
    assert any("property_checks" in detail.metadata for detail in good.case_details)


def test_prompt_runtime_evaluator_core_pack_rewards_follow_up_context(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    workspace = temp_dir / "workspace"
    (workspace / "brain" / "prompts" / "specs" / "agents").mkdir(parents=True, exist_ok=True)
    (workspace / "brain" / "autotune" / "fixtures").mkdir(parents=True, exist_ok=True)
    shutil.copy(
        Path.cwd() / spec.mutable_paths[0],
        workspace / spec.mutable_paths[0],
    )
    for fixture_name in (
        "repl_prompt.yaml",
        "repl_prompt.core.yaml",
        "repl_prompt.smoke.yaml",
        "repl_prompt.regression.yaml",
    ):
        shutil.copy(
            Path.cwd() / "brain" / "autotune" / "fixtures" / fixture_name,
            workspace / "brain" / "autotune" / "fixtures" / fixture_name,
        )

    prompt_path = workspace / spec.mutable_paths[0]
    prompt_path.write_text(
        (
            "id: agent.profile.default\n"
            'version: "1.0.0"\n'
            "status: active\n"
            "kind: text\n"
            "engine: minimal\n"
            "description: follow-up aware prompt\n"
            "tags: [test]\n"
            "text: |\n"
            "  You are SecondBrain's local-first assistant.\n"
            "  - Prefer local_search/get_context_pack before web_search.\n"
            "  - When the user requests a schema or JSON object, return exactly that format and avoid extra wrapper text.\n"  # noqa: E501
            "  - In follow-up questions in the same session, carry forward the key entity from the prior turn and answer the new part explicitly instead of replying with a fragment.\n"  # noqa: E501
            "  - Keep responses concise.\n"
        ),
        encoding="utf-8",
    )

    result = PromptEvaluator().evaluate(
        spec=spec,
        workspace_root=workspace,
        run_id="core-follow-up",
        pack="core",
    )

    assert result.primary_metric_value > 0.85
    follow_up = next(
        detail for detail in result.case_details if detail.case_id == "core_follow_up_owner"
    )
    assert follow_up.metadata["property_checks"].get("session_continuity") is True
