"""Kernel agent prompt lane evaluator provider resolution tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest


@pytest.fixture()
def kernel_agent_yaml(tmp_path: Path) -> Path:
    """Tiny kernel YAML agent with a literal-block instructions field."""
    p = tmp_path / "agent.yaml"
    p.write_text(
        (
            "name: researcher\n"
            "description: Researches things.\n"
            "instructions: |\n"
            "  You are a research assistant.\n"
            "  - Cite every claim.\n"
            "model_settings:\n"
            "  temperature: 0.7\n"
        ),
        encoding="utf-8",
    )
    return p


def test_kernel_agent_evaluator_runs_against_benchmark_cases(
    tmp_path: Path, kernel_agent_yaml: Path
):
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    evaluator = KernelAgentEvaluator(target_yaml_path="agent.yaml")
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="say hello",
            expected_outputs=["greetings, traveler"],
            origin="real_failure",
        ),
        BenchmarkCase(
            case_id="c2",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="say goodbye",
            expected_outputs=["farewell"],
            origin="real_failure",
        ),
    ]
    result = evaluator.evaluate(
        spec=spec,
        workspace_root=tmp_path,
        run_id="run-1",
        benchmark_cases=cases,
    )
    assert result.primary_metric_name == "kernel_agent_task_success_rate"
    # Hermetic stub canned the expected_output verbatim → 100% pass rate.
    assert result.primary_metric_value == 1.0
    assert result.guard_metrics["schema_valid"] is True
    assert len(result.case_details) == 2
    for detail in result.case_details:
        assert detail.score == 1.0


def test_kernel_agent_evaluator_surfaces_agent_load_failure(tmp_path: Path):
    """Missing target YAML → schema_valid=False guard fires."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    evaluator = KernelAgentEvaluator(target_yaml_path="not_here.yaml")
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["whatever"],
        )
    ]
    result = evaluator.evaluate(
        spec=spec,
        workspace_root=tmp_path,
        run_id="run-2",
        benchmark_cases=cases,
    )
    assert result.guard_metrics["schema_valid"] is False
    assert result.guard_metrics["agent_load_error"] is True
    # Score is 0 — every case failed because the agent never loaded.
    assert result.primary_metric_value == 0.0


def test_evaluator_config_field_defaults_to_empty_dict():
    """All existing lane specs validate without specifying evaluator_config."""
    from brain.autotune.registry import LaneRegistry

    for spec in LaneRegistry().list():
        assert spec.evaluator_config == {} or isinstance(spec.evaluator_config, dict)


def test_evaluator_falls_back_to_hermetic_stub_when_no_provider(
    tmp_path: Path, kernel_agent_yaml: Path
):
    """No constructor fn, no env, no spec config → hermetic stub path."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    spec = LaneRegistry().get("kernel_agent_prompt")
    evaluator = KernelAgentEvaluator(target_yaml_path="agent.yaml")
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["canned"],
        )
    ]
    result = evaluator.evaluate(
        spec=spec, workspace_root=tmp_path, run_id="r", benchmark_cases=cases
    )
    assert result.guard_metrics["provider_configured"] is False
    assert result.guard_metrics["provider_unavailable"] is False
    assert result.metadata["provider_source"] == "stub"


def test_evaluator_builds_provider_from_spec_config(
    tmp_path: Path, kernel_agent_yaml: Path, monkeypatch
):
    """When spec.evaluator_config carries a provider, the evaluator calls
    ``build_model_call_fn`` once and runs every case through that fn."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase
    from brain.kernel.runner import ModelReply

    invocations: list[dict[str, Any]] = []

    def _fake_build(provider, *, model=None, **kwargs):
        invocations.append({"provider": provider, "model": model, **kwargs})

        async def _real_like_fn(ctx, agent, items):
            return ModelReply(content="REAL_LLM_OUTPUT")

        return _real_like_fn

    monkeypatch.setattr("brain.kernel.providers.build_model_call_fn", _fake_build)

    spec = (
        LaneRegistry()
        .get("kernel_agent_prompt")
        .model_copy(
            update={
                "evaluator_config": {
                    "provider": "anthropic",
                    "model": "claude-sonnet-4-6",
                    "tool_choice": "auto",
                    "timeout_s": 30,
                }
            }
        )
    )
    evaluator = KernelAgentEvaluator(target_yaml_path="agent.yaml")
    cases = [
        BenchmarkCase(
            case_id=f"c{i}",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query=f"q{i}",
            expected_outputs=["REAL_LLM_OUTPUT"],
        )
        for i in range(3)
    ]
    result = evaluator.evaluate(
        spec=spec, workspace_root=tmp_path, run_id="r", benchmark_cases=cases
    )
    # Factory invoked exactly once — fn cached for the whole evaluate() call.
    assert len(invocations) == 1
    assert invocations[0]["provider"] == "anthropic"
    assert invocations[0]["model"] == "claude-sonnet-4-6"
    assert invocations[0]["tool_choice"] == "auto"
    assert invocations[0]["timeout_s"] == 30
    # All three cases passed through the fake fn → primary metric = 1.0.
    assert result.primary_metric_value == 1.0
    assert result.guard_metrics["provider_configured"] is True
    assert result.guard_metrics["provider_unavailable"] is False
    assert result.metadata["provider"] == "anthropic"
    assert result.metadata["provider_source"] == "spec"
    # Bonus: ensure the stub path was NOT used by checking each output_text.
    assert all(d.output_text == "REAL_LLM_OUTPUT" for d in result.case_details)


def test_evaluator_env_vars_override_spec_config(
    tmp_path: Path, kernel_agent_yaml: Path, monkeypatch
):
    """SB_KERNEL_AGENT_EVAL_PROVIDER + _MODEL override spec values."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase
    from brain.kernel.runner import ModelReply

    invocations: list[dict[str, Any]] = []

    def _fake_build(provider, *, model=None, **kwargs):
        invocations.append({"provider": provider, "model": model, **kwargs})

        async def _fn(ctx, agent, items):
            return ModelReply(content="ok")

        return _fn

    monkeypatch.setattr("brain.kernel.providers.build_model_call_fn", _fake_build)
    monkeypatch.setenv("SB_KERNEL_AGENT_EVAL_PROVIDER", "openai")
    monkeypatch.setenv("SB_KERNEL_AGENT_EVAL_MODEL", "gpt-4o-mini")

    spec = (
        LaneRegistry()
        .get("kernel_agent_prompt")
        .model_copy(
            update={"evaluator_config": {"provider": "anthropic", "model": "claude-sonnet-4-6"}}
        )
    )
    evaluator = KernelAgentEvaluator(target_yaml_path="agent.yaml")
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["ok"],
        )
    ]
    result = evaluator.evaluate(
        spec=spec, workspace_root=tmp_path, run_id="r", benchmark_cases=cases
    )
    # Env wins.
    assert invocations[0]["provider"] == "openai"
    assert invocations[0]["model"] == "gpt-4o-mini"
    assert result.metadata["provider_source"] == "env"


def test_evaluator_falls_back_to_stub_when_provider_factory_raises(
    tmp_path: Path, kernel_agent_yaml: Path, monkeypatch
):
    """A misconfigured provider doesn't hang the lane — fall back to stub
    and surface the failure as a guard metric."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    def _broken_build(provider, **kwargs):
        raise RuntimeError(f"no api key for {provider}")

    monkeypatch.setattr("brain.kernel.providers.build_model_call_fn", _broken_build)

    spec = (
        LaneRegistry()
        .get("kernel_agent_prompt")
        .model_copy(update={"evaluator_config": {"provider": "anthropic"}})
    )
    evaluator = KernelAgentEvaluator(target_yaml_path="agent.yaml")
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["whatever_the_stub_emits"],
        )
    ]
    result = evaluator.evaluate(
        spec=spec, workspace_root=tmp_path, run_id="r", benchmark_cases=cases
    )
    assert result.guard_metrics["provider_configured"] is True
    assert result.guard_metrics["provider_unavailable"] is True
    assert "no api key" in str(result.metadata["provider_error"])
    # Stub path emits expected_outputs[0] verbatim → 100% pass even though
    # the configured provider failed. The guard tells operators to fix it.
    assert result.primary_metric_value == 1.0


def test_evaluator_constructor_fn_wins_over_spec_and_env(
    tmp_path: Path, kernel_agent_yaml: Path, monkeypatch
):
    """Constructor injection is the highest-priority source — used by tests
    that need to bypass the entire provider pipeline."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase
    from brain.kernel.runner import ModelReply

    async def _explicit_fn(ctx, agent, items):
        return ModelReply(content="from_constructor")

    monkeypatch.setenv("SB_KERNEL_AGENT_EVAL_PROVIDER", "ollama")

    spec = (
        LaneRegistry()
        .get("kernel_agent_prompt")
        .model_copy(update={"evaluator_config": {"provider": "anthropic"}})
    )
    evaluator = KernelAgentEvaluator(target_yaml_path="agent.yaml", model_call_fn=_explicit_fn)
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["from_constructor"],
        )
    ]
    result = evaluator.evaluate(
        spec=spec, workspace_root=tmp_path, run_id="r", benchmark_cases=cases
    )
    assert result.metadata["provider_source"] == "constructor"
    assert result.case_details[0].output_text == "from_constructor"


def test_evaluator_resolves_per_case_yaml_path_from_metadata(tmp_path: Path):
    """A case carrying ``metadata.kernel_agent_yaml_path`` overrides the
    constructor / spec default. Two cases pointing at two different
    agents each load + run their own agent — multi-agent regression
    packs on a single lane work as designed."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    spec = LaneRegistry().get("kernel_agent_prompt")
    yaml_a = tmp_path / "agent_a.yaml"
    yaml_a.write_text("name: alpha\ninstructions: |\n  You are alpha.\n", encoding="utf-8")
    yaml_b = tmp_path / "agent_b.yaml"
    yaml_b.write_text("name: beta\ninstructions: |\n  You are beta.\n", encoding="utf-8")

    evaluator = KernelAgentEvaluator()  # no constructor target — per-case wins
    cases = [
        BenchmarkCase(
            case_id="c_a",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["a_out"],
            metadata={"kernel_agent_yaml_path": "agent_a.yaml"},
        ),
        BenchmarkCase(
            case_id="c_b",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["b_out"],
            metadata={"kernel_agent_yaml_path": "agent_b.yaml"},
        ),
    ]
    result = evaluator.evaluate(
        spec=spec, workspace_root=tmp_path, run_id="r", benchmark_cases=cases
    )
    # Each case must record the file it actually used.
    paths = {d.metadata["agent_yaml_path"] for d in result.case_details}
    assert any(p.endswith("agent_a.yaml") for p in paths)
    assert any(p.endswith("agent_b.yaml") for p in paths)
    # Both pass via hermetic stub canned outputs.
    assert result.primary_metric_value == 1.0
