from __future__ import annotations

from pathlib import Path

from brain.antahkarana.config import AntahkaranaConfig
from brain.autotune.registry import LaneRegistry
from brain.autotune.runner import AutotuneRunner
from brain.autotune.schemas import (
    BenchmarkCandidate,
    EvaluationCaseDetail,
    EvaluationResult,
    LaneState,
    MutationProposal,
)
from brain.autotune.store import AutotuneStore
from brain.state import run_migrations


class _TestRegistry:
    def __init__(self, spec, evaluator):
        self._spec = spec
        self._evaluator = evaluator

    def get(self, lane: str):
        assert lane == self._spec.name
        return self._spec

    def list(self):
        return [self._spec]

    def evaluator_exists(self, name: str) -> bool:
        return name == self._spec.evaluator

    def evaluator_for(self, spec):
        assert spec.name == self._spec.name
        return self._evaluator


class _StaticEvaluator:
    def evaluate(self, *, spec, workspace_root, run_id, pack="core", benchmark_cases=None):
        _ = (spec, workspace_root, benchmark_cases)
        score = 0.52 if "baseline" in run_id else 0.56
        return EvaluationResult(
            primary_metric_name="prompt_task_success_rate",
            primary_metric_value=score,
            guard_metrics={"schema_valid": True, "prompt_word_count": 20},
            metadata={"pack": pack},
            case_details=[EvaluationCaseDetail(case_id="case-1", query="q", score=score)],
        )


class _OverbroadMutation:
    def propose_mutation(self, *, spec, workspace_root, attempt_index, idea=None, context=None):
        _ = (workspace_root, attempt_index, idea, context)
        return MutationProposal(
            strategy="overbroad",
            summary="touch mutable and forbidden file",
            files=[spec.mutable_paths[0], "brain/autotune/runner.py"],
            metadata={},
        )

    def apply_mutation(self, *, proposal, workspace_root):
        raise AssertionError("apply_mutation should not be reached when Viveka blocks the proposal")

    def summarize_mutation(self, *, proposal):
        return proposal.summary


def _store(temp_dir) -> AutotuneStore:
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    return AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")


def test_runner_persists_antahkarana_trace_and_reflection(temp_dir) -> None:
    store = _store(temp_dir)
    runner = AutotuneRunner(
        repo_root=Path.cwd(),
        registry=LaneRegistry(),
        store=store,
        global_parallel_limit=1,
    )

    result = runner.run(
        lane="vault_retrieval",
        attempts_override=1,
        dry_run=True,
        pack="smoke",
    )

    run = result.runs[0]
    assert run.trace_id is not None
    assert run.trace_id.startswith("autotune-")
    assert "atman_reflection" in run.cognitive_summary
    stored = store.get_run(run.run_id)
    assert stored is not None
    assert stored.trace_id == run.trace_id
    assert stored.cognitive_summary["atman_reflection"]
    report = store.build_report(lane="vault_retrieval", last=5)
    assert report.atman_reflection
    health = store.get_lane_health("vault_retrieval")
    assert health is not None
    assert health.atman_reflection


def test_prana_can_block_attempt_before_workspace_creation(temp_dir) -> None:
    store = _store(temp_dir)
    runner = AutotuneRunner(
        repo_root=Path.cwd(),
        registry=LaneRegistry(),
        store=store,
        global_parallel_limit=1,
        antahkarana_config=AntahkaranaConfig(overload_threshold=0),
    )

    result = runner.run(
        lane="vault_retrieval",
        attempts_override=1,
        dry_run=True,
        pack="smoke",
    )

    run = result.runs[0]
    assert run.status == "failed"
    assert run.blocked_stage == "prana"
    assert run.failure_class == "prana_blocked"
    assert run.worktree_path is None


def test_viveka_blocks_overbroad_proposal(monkeypatch, temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    store = _store(temp_dir)
    runner = AutotuneRunner(
        repo_root=Path.cwd(),
        registry=_TestRegistry(spec, _StaticEvaluator()),
        store=store,
        global_parallel_limit=1,
    )
    monkeypatch.setattr(
        "brain.autotune.runner._mutation_strategy", lambda kind: _OverbroadMutation()
    )

    result = runner.run(
        lane="repl_prompt",
        attempts_override=1,
        dry_run=True,
        pack="smoke",
    )

    run = result.runs[0]
    assert run.status == "failed"
    assert run.blocked_stage == "viveka"
    assert run.failure_class == "viveka_blocked"


def test_benchmark_pressure_escalates_prompt_pack(temp_dir) -> None:
    store = _store(temp_dir)
    store.save_lane_state(
        LaneState(
            lane="repl_prompt",
            best_primary_value=1.0,
        )
    )
    store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-pack-1",
            lane="repl_prompt",
            source="repl",
            source_type="repl_transcript",
            query="Need exact JSON object output",
            user_input="Need exact JSON object output",
            normalized_input="need exact json object output",
            origin="real_failure",
            failure_type="schema_violation",
            severity=4,
            status="pending_triage",
            pack_suggestions=["recent_failures"],
        )
    )
    runner = AutotuneRunner(
        repo_root=Path.cwd(),
        registry=LaneRegistry(),
        store=store,
        global_parallel_limit=1,
    )

    result = runner.run(
        lane="repl_prompt",
        attempts_override=1,
        dry_run=True,
        pack="smoke",
    )

    run = result.runs[0]
    assert run.pack == "recent_failures"
    assert run.cognitive_summary["effective_pack"] == "recent_failures"
