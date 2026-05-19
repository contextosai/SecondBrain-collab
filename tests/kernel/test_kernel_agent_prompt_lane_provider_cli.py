"""Kernel agent prompt lane provider guard and CLI help tests."""

from __future__ import annotations

from pathlib import Path


def test_lane_spec_declares_provider_unavailable_guard():
    """Operators must not be able to ship a kernel_agent_prompt mutation
    that "improved" only because the configured provider failed and the
    hermetic stub canned-output trivially passed every case."""
    from brain.autotune.registry import LaneRegistry

    spec = LaneRegistry().get("kernel_agent_prompt")
    guard_names = {g.name for g in spec.guards}
    assert "provider_unavailable" in guard_names
    guard = next(g for g in spec.guards if g.name == "provider_unavailable")
    assert guard.direction == "bool"
    assert guard.operator == "=="
    assert guard.threshold is False


def test_judge_rejects_candidate_when_configured_provider_unavailable(monkeypatch):
    """End-to-end: a candidate whose primary improves but ran with a
    failed provider (hermetic stub fallback) must be rejected by the
    judge because the ``provider_unavailable`` guard fails."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.judge import judge_candidate
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    spec = (
        LaneRegistry()
        .get("kernel_agent_prompt")
        .model_copy(update={"evaluator_config": {"provider": "anthropic"}})
    )

    # Make the provider factory raise so the evaluator emits
    # provider_unavailable=True.
    def _broken(provider, **kwargs):
        raise RuntimeError(f"no api key for {provider}")

    monkeypatch.setattr("brain.kernel.providers.build_model_call_fn", _broken)

    # Build a minimal workspace with the agent yaml so loading succeeds
    # — we only want the provider-unavailable guard to fire, not
    # schema_valid.
    import tempfile

    with tempfile.TemporaryDirectory() as wt:
        from pathlib import Path as _Path

        workspace = _Path(wt)
        target = workspace / "agent.yaml"
        target.write_text("name: t\ninstructions: |\n  x\n", encoding="utf-8")
        evaluator = KernelAgentEvaluator(target_yaml_path="agent.yaml")
        cases = [
            BenchmarkCase(
                case_id="c1",
                lane="kernel_agent_prompt",
                pack="recent_failures",
                source="karma_regret",
                query="x",
                expected_outputs=["x"],  # stub canned passes
            )
        ]
        baseline = evaluator.evaluate(
            spec=spec, workspace_root=workspace, run_id="b", benchmark_cases=cases
        )
        candidate = evaluator.evaluate(
            spec=spec, workspace_root=workspace, run_id="c", benchmark_cases=cases
        )
        # Both runs hit the broken provider so both have provider_unavailable=True.
        assert baseline.guard_metrics["provider_unavailable"] is True
        assert candidate.guard_metrics["provider_unavailable"] is True

        decision = judge_candidate(
            spec=spec,
            baseline=baseline,
            candidate=candidate,
            files_touched=["agent.yaml"],
            lines_added=2,
            paths_allowed=True,
        )
        # Even if primary "improved", guard rejection blocks acceptance.
        assert decision.accepted is False
        assert any("provider_unavailable" in f for f in decision.guard_failures)


def test_judge_passes_hermetic_run_without_provider_configured(monkeypatch):
    """Pure hermetic runs (no provider configured anywhere) must NOT
    trip the provider_unavailable guard — that would block every
    no-LLM development cycle."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.judge import judge_candidate
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase
    import tempfile

    spec = LaneRegistry().get("kernel_agent_prompt")  # evaluator_config: {}
    with tempfile.TemporaryDirectory() as wt:
        from pathlib import Path as _Path

        workspace = _Path(wt)
        target = workspace / "agent.yaml"
        target.write_text("name: t\ninstructions: |\n  x\n", encoding="utf-8")
        evaluator = KernelAgentEvaluator(target_yaml_path="agent.yaml")
        cases = [
            BenchmarkCase(
                case_id="c1",
                lane="kernel_agent_prompt",
                pack="recent_failures",
                source="karma_regret",
                query="x",
                expected_outputs=["x"],
            )
        ]
        baseline = evaluator.evaluate(
            spec=spec, workspace_root=workspace, run_id="b", benchmark_cases=cases
        )
        candidate = evaluator.evaluate(
            spec=spec, workspace_root=workspace, run_id="c", benchmark_cases=cases
        )
        # No provider was configured → guard reports False.
        assert baseline.guard_metrics["provider_unavailable"] is False
        assert candidate.guard_metrics["provider_unavailable"] is False
        # The guard alone wouldn't block — acceptance still depends on
        # min_primary_gain, but we're only proving the guard isn't a false
        # positive on hermetic runs.
        decision = judge_candidate(
            spec=spec,
            baseline=baseline,
            candidate=candidate,
            files_touched=["agent.yaml"],
            lines_added=2,
            paths_allowed=True,
        )
        # provider_unavailable is NOT in the failures list.
        assert not any("provider_unavailable" in f for f in decision.guard_failures)


def test_run_help_no_longer_says_lane_unwired(monkeypatch):
    """Round-3 P3: the help text used to claim ``query``/``tool_call``
    won't enqueue ideas "until a kernel_agent_prompt lane is wired".
    Now the lane is wired.

    Patches typer.rich_utils.MAX_WIDTH so Rich doesn't word-wrap long
    tokens like ``kernel_agent_prompt`` across panel lines under narrow
    CI terminal widths — see slice 20 provider schema tests for the
    full context.
    """
    import typer.rich_utils as _rich_utils
    from typer.testing import CliRunner

    from brain.cli.agent_cmd import app as agent_app

    monkeypatch.setattr(_rich_utils, "MAX_WIDTH", 1000)
    cli = CliRunner()
    result = cli.invoke(agent_app, ["run", "--help"], env={"COLUMNS": "1000"})
    assert result.exit_code == 0
    assert "kernel_agent_prompt" in result.stdout
    assert "lane is wired" not in result.stdout
    assert "evaluator_config" in result.stdout


def test_chat_help_describes_kernel_agent_prompt_lane(monkeypatch):
    """Round-5 P3: ``sb agent chat`` help carried generic boilerplate
    while ``sb agent run`` already pointed at the new lane. Both
    surfaces must describe the lane + provider opt-in identically so
    operators see consistent guidance whichever entry-point they use.
    """
    import typer.rich_utils as _rich_utils
    from typer.testing import CliRunner

    from brain.cli.agent_cmd import app as agent_app

    monkeypatch.setattr(_rich_utils, "MAX_WIDTH", 1000)
    cli = CliRunner()
    result = cli.invoke(agent_app, ["chat", "--help"], env={"COLUMNS": "1000"})
    assert result.exit_code == 0
    assert "kernel_agent_prompt" in result.stdout
    assert "evaluator_config" in result.stdout
    # Old generic phrasing must be gone.
    assert "Flip karma_autotune_bridge_enabled when bootstrapping" not in result.stdout


def test_ui_schema_chat_command_advertises_kernel_agent_prompt_lane():
    """The schema feeding the operator UI/clients must match the CLI help.
    Drift here previously left UI builders reading the stale 'lane not
    wired' caveat even after the lane shipped."""
    import json

    schema_path = Path(__file__).resolve().parents[2] / "brain" / "ui_schema" / "cli_schema.json"
    payload = json.loads(schema_path.read_text(encoding="utf-8"))

    def _walk(node):
        if isinstance(node, dict):
            yield node
            for v in node.values():
                yield from _walk(v)
        elif isinstance(node, list):
            for item in node:
                yield from _walk(item)

    # Find every option labeled --enable-autotune (run + chat) and make
    # sure each one mentions the new lane.
    enable_options = [
        node
        for node in _walk(payload)
        if isinstance(node, dict)
        and "--enable-autotune" in (node.get("flags") or [])
        and "help" in node
    ]
    assert len(enable_options) >= 2, (
        f"expected --enable-autotune on both run + chat; found {len(enable_options)}"
    )
    for option in enable_options:
        assert "kernel_agent_prompt" in option["help"], option["help"]
        assert "evaluator_config" in option["help"], option["help"]
        assert "lane is wired" not in option["help"], option["help"]
