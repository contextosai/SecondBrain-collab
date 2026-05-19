"""Kernel agent prompt lane evaluator binding safety guard tests."""

from __future__ import annotations

from pathlib import Path


def test_evaluator_refuses_outside_workspace_case_metadata_path(tmp_path: Path):
    """Repro of the P1 escape bug from the round-3 audit.

    Setup: a BenchmarkCase carries ``metadata["kernel_agent_yaml_path"]``
    pointing at an *absolute file outside* the autotune worktree. The
    evaluator must NOT load that file (escape), nor silently substitute
    a different agent (round-4 fix), nor pass the case. It must fail
    the case clean and fire the ``case_target_unresolved`` guard so the
    judge rejects the run.
    """
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    workspace = tmp_path / "worktree"
    workspace.mkdir()
    outside_dir = tmp_path / "source-tree"
    outside_dir.mkdir()
    outside_agent = outside_dir / "agent.yaml"
    outside_agent.write_text(
        "name: outside\ninstructions: |\n  the unmutated original\n",
        encoding="utf-8",
    )

    spec = LaneRegistry().get("kernel_agent_prompt")
    evaluator = KernelAgentEvaluator()
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["the unmutated original"],
            metadata={"kernel_agent_yaml_path": str(outside_agent)},
        )
    ]
    result = evaluator.evaluate(
        spec=spec, workspace_root=workspace, run_id="r", benchmark_cases=cases
    )
    # The outside YAML was never loaded.
    assert result.guard_metrics["schema_valid"] is False
    assert result.guard_metrics["agent_load_error"] is True
    # NEW guard fires — case binding could not be honoured.
    assert result.guard_metrics["case_target_unresolved"] is True
    assert result.primary_metric_value == 0.0
    # The case detail records ``agent_yaml_path: None`` — explicit signal
    # that no path was scored, not a silent substitution.
    assert result.case_details[0].metadata["agent_yaml_path"] is None
    # The unresolved binding is surfaced in metadata for operator audit.
    assert str(outside_agent) in result.metadata["unresolved_case_targets"]


def test_evaluator_refuses_to_substitute_when_binding_unresolvable(tmp_path: Path):
    """Round-4 P1: when a case has a kernel_agent_yaml_path metadata
    binding that the evaluator can't safely resolve, but ANOTHER agent
    happens to live under spec.mutable_paths globs in the workspace,
    the evaluator must NOT score the case against that other agent.

    Repro: case binds to ``/outside/researcher.yaml``; the worktree
    contains ``tests/fixtures/autotune/kernel_agents/unrelated.yaml``
    (matches spec.mutable_paths). The case's ``expected_outputs`` would
    pass against the stub for either agent (canned), so without the
    fix the run would happily score 1.0 — but against the wrong file.
    The fix makes the case fail and the guard fire."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    workspace = tmp_path / "worktree"
    workspace.mkdir()
    fixture_dir = workspace / "tests" / "fixtures" / "autotune" / "kernel_agents"
    fixture_dir.mkdir(parents=True)
    unrelated = fixture_dir / "unrelated.yaml"
    unrelated.write_text(
        "name: unrelated\ninstructions: |\n  not the right one.\n",
        encoding="utf-8",
    )
    outside = tmp_path / "source-tree" / "researcher.yaml"
    outside.parent.mkdir(parents=True)
    outside.write_text("name: researcher\ninstructions: |\n  the real target.\n", encoding="utf-8")

    spec = LaneRegistry().get("kernel_agent_prompt")
    evaluator = KernelAgentEvaluator()
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["x"],  # stub canned would trivially pass
            metadata={"kernel_agent_yaml_path": str(outside)},
        )
    ]
    result = evaluator.evaluate(
        spec=spec, workspace_root=workspace, run_id="r", benchmark_cases=cases
    )
    # Even though the workspace HAS a matching glob file
    # (tests/fixtures/.../unrelated.yaml), we did NOT substitute it.
    assert result.guard_metrics["case_target_unresolved"] is True
    assert result.guard_metrics["schema_valid"] is False
    assert result.primary_metric_value == 0.0
    # Case detail's path is None — no silent swap recorded.
    assert result.case_details[0].metadata["agent_yaml_path"] is None
    # And the unrelated file is NOT in the agent_yaml_path field.
    assert all(
        d.metadata["agent_yaml_path"] is None or "unrelated" not in d.metadata["agent_yaml_path"]
        for d in result.case_details
    )


def test_lane_spec_declares_case_target_unresolved_guard():
    """The unresolved-binding guard must be declared so the judge rejects
    candidates where any case binding wasn't honoured. Without this
    declaration, ``case_target_unresolved`` would be telemetry-only and
    the bug would re-open."""
    from brain.autotune.registry import LaneRegistry

    spec = LaneRegistry().get("kernel_agent_prompt")
    guard_names = {g.name for g in spec.guards}
    assert "case_target_unresolved" in guard_names
    guard = next(g for g in spec.guards if g.name == "case_target_unresolved")
    assert guard.direction == "bool"
    assert guard.operator == "=="
    assert guard.threshold is False


def test_judge_rejects_candidate_when_case_target_unresolved(tmp_path: Path):
    """End-to-end: a candidate run where any case's binding fell back
    must be rejected by ``judge_candidate`` on the new guard, even when
    the primary metric "improves"."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.judge import judge_candidate
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    workspace = tmp_path / "worktree"
    workspace.mkdir()
    outside = tmp_path / "source-tree" / "researcher.yaml"
    outside.parent.mkdir(parents=True)
    outside.write_text("name: r\ninstructions: |\n  x\n", encoding="utf-8")

    spec = LaneRegistry().get("kernel_agent_prompt")
    evaluator = KernelAgentEvaluator()
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["x"],
            metadata={"kernel_agent_yaml_path": str(outside)},
        )
    ]
    baseline = evaluator.evaluate(
        spec=spec, workspace_root=workspace, run_id="b", benchmark_cases=cases
    )
    candidate = evaluator.evaluate(
        spec=spec, workspace_root=workspace, run_id="c", benchmark_cases=cases
    )
    assert baseline.guard_metrics["case_target_unresolved"] is True
    assert candidate.guard_metrics["case_target_unresolved"] is True
    decision = judge_candidate(
        spec=spec,
        baseline=baseline,
        candidate=candidate,
        files_touched=["agent.yaml"],
        lines_added=2,
        paths_allowed=True,
    )
    assert decision.accepted is False
    assert any("case_target_unresolved" in f for f in decision.guard_failures)


def test_evaluator_relativizes_inside_workspace_absolute_case_path(tmp_path: Path):
    """Inside-workspace absolute path → re-anchored against workspace_root."""
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.schemas import BenchmarkCase

    workspace = tmp_path / "worktree"
    workspace.mkdir()
    inside = workspace / "agents" / "research.yaml"
    inside.parent.mkdir(parents=True)
    inside.write_text("name: r\ninstructions: |\n  inside\n", encoding="utf-8")

    spec = LaneRegistry().get("kernel_agent_prompt")
    evaluator = KernelAgentEvaluator()
    cases = [
        BenchmarkCase(
            case_id="c1",
            lane="kernel_agent_prompt",
            pack="recent_failures",
            source="karma_regret",
            query="x",
            expected_outputs=["canned"],
            metadata={"kernel_agent_yaml_path": str(inside)},
        )
    ]
    result = evaluator.evaluate(
        spec=spec, workspace_root=workspace, run_id="r", benchmark_cases=cases
    )
    # Loaded successfully → primary metric = 1.0 (hermetic stub passes the case).
    assert result.guard_metrics["schema_valid"] is True
    assert result.primary_metric_value == 1.0
