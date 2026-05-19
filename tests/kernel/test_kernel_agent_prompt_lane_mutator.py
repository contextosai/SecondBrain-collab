"""Kernel agent prompt lane mutator and runner context tests."""

from __future__ import annotations

from pathlib import Path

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


def test_kernel_agent_mutator_appends_bullet(tmp_path: Path, kernel_agent_yaml: Path):
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.registry import LaneRegistry

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    strategy = KernelAgentPromptMutationStrategy()

    # workspace_root holds the agent at relative path agent.yaml.
    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=tmp_path,
        attempt_index=0,
        idea="The agent should confirm intent before write-like tools.",
        context={"target_files": ["agent.yaml"]},
    )
    assert proposal.files == ["agent.yaml"]
    assert proposal.metadata["mutation_strategy"] == "kernel_agent_prompt_bullet"
    new_text = proposal.metadata["agent_yaml_payload"]["instructions"]
    assert "confirm intent" in new_text  # the appended bullet
    assert "Cite every claim" in new_text  # original survives

    touched = strategy.apply_mutation(proposal=proposal, workspace_root=tmp_path)
    assert touched == ["agent.yaml"]
    final_text = kernel_agent_yaml.read_text(encoding="utf-8")
    assert "confirm intent" in final_text
    # The literal-block YAML structure must survive — the field key
    # stays as `instructions: |`, not flattened to a quoted scalar.
    assert "instructions: |" in final_text


def test_kernel_agent_mutator_dedupes_repeat_bullet(tmp_path: Path, kernel_agent_yaml: Path):
    """Appending the same lesson twice does not duplicate the bullet."""
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.registry import LaneRegistry

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    strategy = KernelAgentPromptMutationStrategy()

    for _ in range(2):
        proposal = strategy.propose_mutation(
            spec=spec,
            workspace_root=tmp_path,
            attempt_index=0,
            idea="Cite every claim.",  # same as existing bullet content
            context={"target_files": ["agent.yaml"]},
        )
        strategy.apply_mutation(proposal=proposal, workspace_root=tmp_path)

    text = kernel_agent_yaml.read_text(encoding="utf-8")
    # The original "Cite every claim" line is unique; the appended
    # "Lesson: Cite every claim." appears once.
    assert text.count("Lesson: Cite every claim.") <= 1


def test_kernel_agent_mutator_uses_target_files_over_spec_default(
    tmp_path: Path, kernel_agent_yaml: Path
):
    """Idea-driven target overrides spec.mutable_paths[0]."""
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.registry import LaneRegistry

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    strategy = KernelAgentPromptMutationStrategy()
    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=tmp_path,
        attempt_index=0,
        idea="be brief",
        context={"target_files": ["agent.yaml"]},
    )
    assert proposal.files == ["agent.yaml"]


def test_mutator_refuses_absolute_outside_workspace_path(tmp_path: Path):
    """Idea-supplied absolute outside-workspace path → no escape.

    Repro: when the bridge writes an absolute path that points OUTSIDE
    the autotune worktree (e.g. the operator's source tree, not the
    runner's temp copy), the mutator must NOT write there. Previously
    ``workspace_root / absolute_path`` collapsed to the absolute path
    and the apply step mutated the file outside the worktree.
    """
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.registry import LaneRegistry

    spec = LaneRegistry().get("kernel_agent_prompt")
    strategy = KernelAgentPromptMutationStrategy()

    workspace = tmp_path / "worktree"
    workspace.mkdir()
    outside_dir = tmp_path / "outside-repo"
    outside_dir.mkdir()
    outside_agent = outside_dir / "agent.yaml"
    outside_agent.write_text("name: x\ninstructions: |\n  original\n", encoding="utf-8")
    original_bytes = outside_agent.read_bytes()

    with pytest.raises(IndexError, match="no resolvable mutation target"):
        strategy.propose_mutation(
            spec=spec,
            workspace_root=workspace,
            attempt_index=0,
            idea="don't escape",
            context={"target_files": [str(outside_agent)]},
        )
    # Outside file untouched.
    assert outside_agent.read_bytes() == original_bytes


def test_mutator_normalizes_absolute_inside_workspace_path(tmp_path: Path):
    """Idea-supplied absolute path INSIDE the workspace → relativized."""
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.registry import LaneRegistry

    spec = LaneRegistry().get("kernel_agent_prompt")
    strategy = KernelAgentPromptMutationStrategy()

    workspace = tmp_path / "worktree"
    workspace.mkdir()
    inside = workspace / "agents" / "research.yaml"
    inside.parent.mkdir(parents=True)
    inside.write_text("name: r\ninstructions: |\n  base.\n", encoding="utf-8")

    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=workspace,
        attempt_index=0,
        idea="be brief",
        context={"target_files": [str(inside)]},  # absolute, inside
    )
    # files entry was relativized.
    assert proposal.files == ["agents/research.yaml"]
    strategy.apply_mutation(proposal=proposal, workspace_root=workspace)
    # File mutated in place; no escape to a literal-absolute file.
    assert "be brief" in inside.read_text(encoding="utf-8")


def test_mutator_skips_when_only_target_is_a_glob(tmp_path: Path):
    """No idea target, no candidate path, glob in spec.mutable_paths,
    nothing matches → mutator returns no resolvable target instead of
    creating a literal-glob file like ``examples/kernel_agents/**/*.yaml``."""
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.registry import LaneRegistry

    spec = LaneRegistry().get("kernel_agent_prompt")
    strategy = KernelAgentPromptMutationStrategy()

    workspace = tmp_path / "empty-worktree"
    workspace.mkdir()

    with pytest.raises(IndexError, match="no resolvable mutation target"):
        strategy.propose_mutation(
            spec=spec,
            workspace_root=workspace,
            attempt_index=0,
            idea="x",
            context={"target_files": [], "recent_candidates": []},
        )
    # Crucial: no literal-glob file got created under the workspace.
    assert not any(path.name.startswith("**") or "*" in path.name for path in workspace.rglob("*"))


def test_mutator_resolves_glob_when_match_exists(tmp_path: Path):
    """If spec.mutable_paths is a glob AND the workspace has matching
    files, the mutator picks the first match — keeping operator-driven
    ``sb autotune run kernel_agent_prompt`` invocations useful when no
    idea target is available."""
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.registry import LaneRegistry

    spec = LaneRegistry().get("kernel_agent_prompt")
    strategy = KernelAgentPromptMutationStrategy()

    workspace = tmp_path / "worktree-with-fixture"
    workspace.mkdir()
    fixture_dir = workspace / "tests" / "fixtures" / "autotune" / "kernel_agents"
    fixture_dir.mkdir(parents=True)
    fixture = fixture_dir / "alpha.yaml"
    fixture.write_text("name: alpha\ninstructions: |\n  x\n", encoding="utf-8")

    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=workspace,
        attempt_index=0,
        idea="be brief",
        context={"target_files": [], "recent_candidates": []},
    )
    # Resolved to the actual matching file, not a literal glob string.
    assert "*" not in proposal.files[0]
    assert proposal.files[0].endswith("alpha.yaml")


def test_apply_mutation_refuses_absolute_target_defensively(tmp_path: Path):
    """Even if something upstream slips an absolute path through, the
    apply step refuses rather than escaping the workspace."""
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.schemas import MutationProposal

    strategy = KernelAgentPromptMutationStrategy()
    workspace = tmp_path / "wt"
    workspace.mkdir()
    bad_proposal = MutationProposal(
        strategy="kernel_agent_prompt_bullet",
        summary="x",
        files=["/etc/passwd"],
        metadata={
            "mutation_strategy": "kernel_agent_prompt_bullet",
            "agent_yaml_payload": {"name": "x", "instructions": "y"},
        },
    )
    with pytest.raises(ValueError, match="absolute target path"):
        strategy.apply_mutation(proposal=bad_proposal, workspace_root=workspace)


def test_mutation_context_includes_idea_record_target_files(tmp_path: Path):
    """Slice 21 P1#1 fix: `_mutation_context` now exposes the
    consuming idea's `target_files` so the kernel mutator can find
    its YAML target without re-doing the lookup."""
    from brain.autotune.runner import AutotuneRunner
    from brain.autotune.schemas import EvaluationResult, IdeaRecord
    from brain.autotune.registry import LaneRegistry

    # We don't need a real runner — call _mutation_context as a method
    # on a stub instance that supplies just the attributes it touches.
    class _StubStore:
        def list_benchmark_candidates(self, **kwargs):
            return []

        def benchmark_case_counts(self, *_args, **_kwargs):
            return {}

        def benchmark_pressure(self, *_args, **_kwargs):
            return {}

    class _StubHealth:
        pass

    class _StubRunner:
        store = _StubStore()
        health = _StubHealth()
        kernel_ctx = None

        def _resolve_llm_provider(self):
            return None

        def _supervision_context_items(self, *_args, **_kwargs):
            return []

        def _experience_context(self, *_args, **_kwargs):
            return {}

    spec = LaneRegistry().get("kernel_agent_prompt")
    baseline = EvaluationResult(
        primary_metric_name="kernel_agent_task_success_rate",
        primary_metric_value=0.0,
    )
    idea = IdeaRecord(
        idea_id="idea-1",
        lane="kernel_agent_prompt",
        title="x",
        hypothesis="y",
        source="derived",
        mutation_strategy="prompt_mutations",
        target_files=["agents/research.yaml"],
    )
    ctx = AutotuneRunner._mutation_context(
        _StubRunner(),  # type: ignore[arg-type]
        spec=spec,
        pack="recent_failures",
        effective_pack="recent_failures",
        baseline_eval=baseline,
        idea_text="y",
        trace_id="t",
        idea_record=idea,
    )
    assert ctx["target_files"] == ["agents/research.yaml"]
    assert ctx["idea_record"] is idea


def test_mutation_context_target_files_empty_without_idea(tmp_path: Path):
    """When the runner has no idea to consume, target_files is an empty
    list (the mutator falls back to spec.mutable_paths / recent
    candidates)."""
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.runner import AutotuneRunner
    from brain.autotune.schemas import EvaluationResult

    class _StubStore:
        def list_benchmark_candidates(self, **kwargs):
            return []

        def benchmark_case_counts(self, *_args, **_kwargs):
            return {}

        def benchmark_pressure(self, *_args, **_kwargs):
            return {}

    class _StubRunner:
        store = _StubStore()
        kernel_ctx = None

        def _resolve_llm_provider(self):
            return None

        def _supervision_context_items(self, *_args, **_kwargs):
            return []

        def _experience_context(self, *_args, **_kwargs):
            return {}

    spec = LaneRegistry().get("kernel_agent_prompt")
    baseline = EvaluationResult(
        primary_metric_name="kernel_agent_task_success_rate",
        primary_metric_value=0.0,
    )
    ctx = AutotuneRunner._mutation_context(
        _StubRunner(),  # type: ignore[arg-type]
        spec=spec,
        pack="recent_failures",
        effective_pack="recent_failures",
        baseline_eval=baseline,
        idea_text=None,
        trace_id="t",
        idea_record=None,
    )
    assert ctx["target_files"] == []
    assert ctx["idea_record"] is None
