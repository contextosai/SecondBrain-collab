"""Kernel agent prompt lane karma bridge path normalization tests."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path


def test_bridge_normalizes_inside_repo_absolute_path_to_relative(tmp_path: Path, monkeypatch):
    """Absolute path inside the configured repo root → relativized before
    landing on idea.target_files so the runner can join workspace_root
    without escaping the autotune worktree."""
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.autotune.karma_bridge import propose_idea_from_karma
    from brain.autotune.store import AutotuneStore

    # Stand-in repo root at tmp_path; the path we stamp lives inside it.
    monkeypatch.setattr(
        "brain.autotune.karma_bridge._repo_root_for_normalization",
        lambda: tmp_path.resolve(),
    )
    inside_agent = tmp_path / "agents" / "research.yaml"
    inside_agent.parent.mkdir(parents=True, exist_ok=True)
    inside_agent.write_text("name: r\ninstructions: |\n  x\n", encoding="utf-8")

    store = AutotuneStore(
        db_path=tmp_path / "autotune.db",
        artifacts_root=tmp_path / "artifacts",
    )
    entry = KarmaEntry(
        action_id="act_kernel_1",
        action_type="query",
        input_summary="x",
        outcome="failure:no_output",
        confidence=0.8,
        regret=True,
        lesson="agent produced no output",
        trace_id="t1",
        created_at=datetime.now(timezone.utc),
        metadata={
            "kernel_agent_yaml_path": str(inside_agent),
            "kernel_agent_name": "researcher",
        },
    )
    idea = propose_idea_from_karma(entry, store=store)
    assert idea is not None
    assert idea.lane == "kernel_agent_prompt"
    # Path is now repo-relative, not absolute — safe to feed
    # ``workspace_root / target`` without escaping.
    assert idea.target_files == ["agents/research.yaml"]
    # Tag preserves the original string for operator traceability.
    assert any(t.startswith("kernel_agent_path:") for t in idea.tags)
    assert "kernel_agent_name:researcher" in idea.tags


def test_bridge_rejects_outside_repo_absolute_path(tmp_path: Path, monkeypatch):
    """Absolute path outside the configured repo root → ``target_files=[]``
    (unsafe to mutate) but the lookup tag is still recorded so operators
    can audit why the lane didn't pick up that regret."""
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.autotune.karma_bridge import propose_idea_from_karma
    from brain.autotune.store import AutotuneStore

    monkeypatch.setattr(
        "brain.autotune.karma_bridge._repo_root_for_normalization",
        lambda: tmp_path.resolve(),
    )
    # Path lives in a sibling tree, NOT under tmp_path.
    outside_repo = tmp_path.parent / "sibling-repo" / "agent.yaml"

    store = AutotuneStore(
        db_path=tmp_path / "autotune.db",
        artifacts_root=tmp_path / "artifacts",
    )
    entry = KarmaEntry(
        action_id="act_kernel_outside",
        action_type="query",
        outcome="failure:no_output",
        confidence=0.8,
        regret=True,
        lesson="x",
        trace_id="t1",
        created_at=datetime.now(timezone.utc),
        metadata={"kernel_agent_yaml_path": str(outside_repo)},
    )
    idea = propose_idea_from_karma(entry, store=store)
    assert idea is not None
    assert idea.lane == "kernel_agent_prompt"
    assert idea.target_files == []  # bridge refused to stamp an unsafe path
    assert f"kernel_agent_path:{outside_repo}" in idea.tags  # but tag preserved


def test_bridge_preserves_relative_path_unchanged(tmp_path: Path, monkeypatch):
    """Relative path → unchanged. Runner's mutator does the safety check
    against the actual workspace_root at run-time."""
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.autotune.karma_bridge import propose_idea_from_karma
    from brain.autotune.store import AutotuneStore

    monkeypatch.setattr(
        "brain.autotune.karma_bridge._repo_root_for_normalization",
        lambda: tmp_path.resolve(),
    )
    store = AutotuneStore(
        db_path=tmp_path / "autotune.db",
        artifacts_root=tmp_path / "artifacts",
    )
    entry = KarmaEntry(
        action_id="act_kernel_rel",
        action_type="query",
        outcome="failure",
        confidence=0.5,
        regret=True,
        lesson="x",
        trace_id="t1",
        created_at=datetime.now(timezone.utc),
        metadata={"kernel_agent_yaml_path": "agents/x.yaml"},
    )
    idea = propose_idea_from_karma(entry, store=store)
    assert idea is not None
    assert idea.target_files == ["agents/x.yaml"]


def test_bridge_handles_kernel_regret_without_yaml_path(tmp_path: Path):
    """A kernel regret with no recorded yaml path still produces an idea
    on the kernel lane — just with empty target_files. The mutator falls
    back to ``spec.mutable_paths[0]`` in that case (smoke-only mutation)."""
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.autotune.karma_bridge import propose_idea_from_karma
    from brain.autotune.store import AutotuneStore

    store = AutotuneStore(
        db_path=tmp_path / "autotune.db",
        artifacts_root=tmp_path / "artifacts",
    )
    entry = KarmaEntry(
        action_id="act_kernel_2",
        action_type="tool_call",
        input_summary="vault_search({'q': 'x'})",
        output_summary="",
        outcome="no_result",
        confidence=0.5,
        regret=True,
        lesson="tool returned None",
        trace_id="t2",
        created_at=datetime.now(timezone.utc),
        metadata={},
    )
    idea = propose_idea_from_karma(entry, store=store)
    assert idea is not None
    assert idea.lane == "kernel_agent_prompt"
    assert idea.target_files == []


def test_bridge_stamps_repo_relative_path_on_benchmark_candidate(tmp_path: Path, monkeypatch):
    """BenchmarkCandidate.metadata must carry a *repo-relative* path so
    that — after promotion to BenchmarkCase — the kernel_agent_prompt
    evaluator can join ``workspace_root / path`` without escaping into
    the source tree. The raw absolute string is preserved on a separate
    ``_raw`` key for diagnostics + tag for traceability."""
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.autotune.karma_bridge import propose_benchmark_candidate_from_karma
    from brain.autotune.store import AutotuneStore

    monkeypatch.setattr(
        "brain.autotune.karma_bridge._repo_root_for_normalization",
        lambda: tmp_path.resolve(),
    )
    inside_agent = tmp_path / "agents" / "research.yaml"
    inside_agent.parent.mkdir(parents=True, exist_ok=True)
    inside_agent.write_text("name: r\ninstructions: |\n  x\n", encoding="utf-8")

    store = AutotuneStore(
        db_path=tmp_path / "autotune.db",
        artifacts_root=tmp_path / "artifacts",
    )
    entry = KarmaEntry(
        action_id="act_kernel_bc",
        action_type="query",
        input_summary="what time is the meeting?",
        outcome="failure:no_output",
        confidence=0.8,
        regret=True,
        lesson="agent produced no output",
        trace_id="t1",
        created_at=datetime.now(timezone.utc),
        metadata={
            "kernel_agent_yaml_path": str(inside_agent),
            "kernel_agent_name": "researcher",
        },
    )
    candidate = propose_benchmark_candidate_from_karma(entry, store=store)
    assert candidate is not None
    # Normalized, NOT the raw absolute path.
    assert candidate.metadata["kernel_agent_yaml_path"] == "agents/research.yaml"
    # Raw preserved for audit.
    assert candidate.metadata["kernel_agent_yaml_path_raw"] == str(inside_agent)
    assert candidate.metadata["kernel_agent_name"] == "researcher"
    assert f"kernel_agent_path:{inside_agent}" in candidate.tags
    assert "kernel_agent_name:researcher" in candidate.tags


def test_bridge_omits_metadata_path_when_outside_repo(tmp_path: Path, monkeypatch):
    """Outside-repo absolute path on BenchmarkCandidate.metadata → omit
    the normalized key (tag preserved for audit) so the evaluator can't
    later resolve to a source-tree file."""
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.autotune.karma_bridge import propose_benchmark_candidate_from_karma
    from brain.autotune.store import AutotuneStore

    monkeypatch.setattr(
        "brain.autotune.karma_bridge._repo_root_for_normalization",
        lambda: tmp_path.resolve(),
    )
    outside_repo = tmp_path.parent / "sibling-repo" / "agent.yaml"

    store = AutotuneStore(
        db_path=tmp_path / "autotune.db",
        artifacts_root=tmp_path / "artifacts",
    )
    entry = KarmaEntry(
        action_id="act_outside_bc",
        action_type="query",
        input_summary="user asked something",  # required — bridge skips empty
        outcome="failure:no_output",
        confidence=0.8,
        regret=True,
        lesson="x",
        trace_id="t1",
        created_at=datetime.now(timezone.utc),
        metadata={"kernel_agent_yaml_path": str(outside_repo)},
    )
    candidate = propose_benchmark_candidate_from_karma(entry, store=store)
    assert candidate is not None
    # No normalized path → evaluator can't resolve to source tree.
    assert "kernel_agent_yaml_path" not in candidate.metadata
    # But the raw + tag are preserved for operator audit.
    assert candidate.metadata["kernel_agent_yaml_path_raw"] == str(outside_repo)
    assert f"kernel_agent_path:{outside_repo}" in candidate.tags
