"""Slice 21 — kernel_agent_prompt autotune lane.

Closes the carried-forward gap from slices 18-20: kernel ``query``/
``tool_call`` regrets now route to a real lane that mutates the
originating kernel YAML agent's ``instructions:`` block.

Sections:
  * Karma metadata side-channel — KarmaEntry has a non-persisted
    ``metadata`` dict, KarmaRecordingHooks stamps the agent YAML path
    onto every emitted entry.
  * Lane wiring — ``query`` and ``tool_call`` route to
    ``kernel_agent_prompt``; lane spec loads; evaluator + mutator
    resolve cleanly through the registry / runner.
  * Mutator round-trip — KernelAgentPromptMutationStrategy reads a
    kernel YAML, appends a guidance bullet to ``instructions:``, writes
    it back preserving surrounding style.
  * Evaluator round-trip — KernelAgentEvaluator loads a kernel YAML and
    scores hermetic cases against ``expected_outputs``.
  * Bridge end-to-end — a regret carrying ``kernel_agent_yaml_path``
    produces an IdeaRecord whose ``target_files`` points at that YAML.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest


# ---------------------------------------------------------------------------
# Karma metadata side-channel
# ---------------------------------------------------------------------------


def test_karma_entry_metadata_field_exists_and_round_trips():
    from brain.antahkarana.karma.models import KarmaEntry

    entry = KarmaEntry(
        action_id="a1",
        action_type="query",
        metadata={"kernel_agent_yaml_path": "/tmp/agent.yaml", "kernel_agent_name": "researcher"},
    )
    assert entry.metadata["kernel_agent_yaml_path"] == "/tmp/agent.yaml"
    assert entry.metadata["kernel_agent_name"] == "researcher"


def test_karma_entry_metadata_defaults_to_empty_dict():
    """Backwards-compat: existing constructors (no metadata kwarg) keep working."""
    from brain.antahkarana.karma.models import KarmaEntry

    entry = KarmaEntry(action_id="a1", action_type="query")
    assert entry.metadata == {}


@pytest.mark.asyncio
async def test_karma_recording_hooks_stamps_yaml_path_on_query_entry():
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.kernel.karma_session import KarmaRecordingHooks
    from brain.kernel.run_context import RunContext

    captured: list[KarmaEntry] = []

    class _Ledger:
        def record(self, entry):
            captured.append(entry)

    hooks = KarmaRecordingHooks(_Ledger(), agent_yaml_path="/some/agent.yaml")
    ctx = RunContext(agent_name="researcher")
    ctx.metadata["initial_prompt"] = "what time is the meeting?"
    await hooks.on_run_end(ctx, "researcher", None)  # output=None → regret

    assert len(captured) == 1
    entry = captured[0]
    assert entry.action_type == "query"
    assert entry.regret is True
    assert entry.metadata["kernel_agent_yaml_path"] == "/some/agent.yaml"
    assert entry.metadata["kernel_agent_name"] == "researcher"


@pytest.mark.asyncio
async def test_karma_recording_hooks_stamps_tool_name_on_tool_entry():
    from brain.antahkarana.karma.models import KarmaEntry
    from brain.kernel.karma_session import KarmaRecordingHooks
    from brain.kernel.run_context import RunContext

    captured: list[KarmaEntry] = []

    class _Ledger:
        def record(self, entry):
            captured.append(entry)

    hooks = KarmaRecordingHooks(_Ledger(), agent_yaml_path="/x.yaml")
    ctx = RunContext(agent_name="a")
    await hooks.on_tool_start(ctx, "a", "vault_search", {"q": "hi"}, "c1")
    await hooks.on_tool_end(ctx, "a", "vault_search", None, "c1")  # None → no_result

    assert len(captured) == 1
    entry = captured[0]
    assert entry.action_type == "tool_call"
    assert entry.metadata["kernel_agent_yaml_path"] == "/x.yaml"
    assert entry.metadata["kernel_agent_name"] == "a"
    assert entry.metadata["kernel_tool_name"] == "vault_search"


def test_karma_recording_hooks_without_yaml_path_omits_key():
    """No path means no kernel_agent_yaml_path key — the bridge skips."""
    from brain.kernel.karma_session import KarmaRecordingHooks

    hooks = KarmaRecordingHooks(_NullLedger())
    md = hooks._build_metadata(agent_name="a")
    assert "kernel_agent_yaml_path" not in md
    assert md.get("kernel_agent_name") == "a"


# ---------------------------------------------------------------------------
# Lane wiring
# ---------------------------------------------------------------------------


def test_kernel_query_action_routes_to_kernel_agent_prompt():
    from brain.autotune.karma_bridge import lane_for_action_type

    assert lane_for_action_type("query") == "kernel_agent_prompt"
    assert lane_for_action_type("tool_call") == "kernel_agent_prompt"


def test_kernel_agent_prompt_lane_spec_loads():
    from brain.autotune.registry import LaneRegistry

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    assert spec.name == "kernel_agent_prompt"
    assert spec.kind == "prompt"
    assert spec.evaluator == "kernel.agent_eval"
    # Patterns should target kernel YAML locations.
    assert any("kernel" in p or "agents" in p for p in spec.mutable_paths)


def test_kernel_agent_prompt_lane_resolves_evaluator():
    from brain.autotune.evaluators.kernel_agent import KernelAgentEvaluator
    from brain.autotune.registry import LaneRegistry

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    ev = reg.evaluator_for(spec)
    assert isinstance(ev, KernelAgentEvaluator)


def test_kernel_agent_prompt_lane_resolves_mutation_strategy():
    """Runner's lane-name dispatch picks the kernel mutator, not PromptMutationStrategy."""
    from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
    from brain.autotune.registry import LaneRegistry
    from brain.autotune.runner import _mutation_strategy

    reg = LaneRegistry()
    spec = reg.get("kernel_agent_prompt")
    strategy = _mutation_strategy(spec)
    assert isinstance(strategy, KernelAgentPromptMutationStrategy)


def test_kernel_agent_prompt_is_a_known_spec():
    """Per the existing bridge test, every KARMA_ACTION_TO_LANE value
    must resolve to a real spec. With `kernel_agent_prompt` now mapped,
    it must also be a registered lane file."""
    from brain.autotune.registry import LaneRegistry

    names = {s.name for s in LaneRegistry().list()}
    assert "kernel_agent_prompt" in names


# ---------------------------------------------------------------------------
# Mutator round-trip
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Evaluator round-trip
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Bridge end-to-end — karma metadata → idea.target_files
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Provider resolution — spec.evaluator_config + env-var overrides
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Per-case target — different agents on the same lane
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _NullLedger:
    def record(self, entry):
        pass


# ---------------------------------------------------------------------------
# Mutator path safety — the autotune worktree must NOT be escaped
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Runner threading — idea.target_files reach the mutator via _mutation_context
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Evaluator path safety — case.metadata absolute paths must NOT escape
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Acceptance guard — provider_unavailable blocks promotion under fallback
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# CLI help — the --enable-autotune blurb reflects the lane now exists
# ---------------------------------------------------------------------------


def test_run_help_no_longer_says_lane_unwired():
    """Round-3 P3: the help text used to claim ``query``/``tool_call``
    won't enqueue ideas "until a kernel_agent_prompt lane is wired".
    Now the lane is wired."""
    from typer.testing import CliRunner

    from brain.cli.agent_cmd import app as agent_app

    cli = CliRunner()
    result = cli.invoke(agent_app, ["run", "--help"])
    assert result.exit_code == 0
    assert "kernel_agent_prompt" in result.stdout
    assert "lane is wired" not in result.stdout
    assert "evaluator_config" in result.stdout


def test_chat_help_describes_kernel_agent_prompt_lane():
    """Round-5 P3: ``sb agent chat`` help carried generic boilerplate
    while ``sb agent run`` already pointed at the new lane. Both
    surfaces must describe the lane + provider opt-in identically so
    operators see consistent guidance whichever entry-point they use."""
    from typer.testing import CliRunner

    from brain.cli.agent_cmd import app as agent_app

    cli = CliRunner()
    result = cli.invoke(agent_app, ["chat", "--help"])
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

    schema_path = Path(__file__).resolve().parents[1] / "brain" / "ui_schema" / "cli_schema.json"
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
