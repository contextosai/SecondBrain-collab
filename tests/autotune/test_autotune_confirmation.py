from __future__ import annotations

from pathlib import Path

from brain.autotune.registry import LaneRegistry
from brain.autotune.runner import AutotuneRunner
from brain.autotune.schemas import ConfirmationPolicy, EvaluationCaseDetail, EvaluationResult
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


class _ConfirmationEvaluator:
    def __init__(self, *, confirmation_score: float):
        self.confirmation_score = confirmation_score

    def evaluate(self, *, spec, workspace_root, run_id, pack="core", benchmark_cases=None):
        _ = (spec, workspace_root, benchmark_cases)
        if "baseline" in run_id:
            score = 0.50
        elif "confirm" in run_id:
            score = self.confirmation_score
        else:
            score = 0.53
        return EvaluationResult(
            primary_metric_name="prompt_task_success_rate",
            primary_metric_value=score,
            guard_metrics={"schema_valid": True, "prompt_word_count": 20},
            metadata={"pack": pack},
            case_details=[EvaluationCaseDetail(case_id="case-1", query="q", score=score)],
        )


class _SamePackHybridEvaluator:
    def evaluate(self, *, spec, workspace_root, run_id, pack="core", benchmark_cases=None):
        _ = (spec, workspace_root, benchmark_cases)
        if run_id.endswith("-baseline"):
            score = 0.50
        elif "confirm" in run_id:
            score = 0.53
        else:
            score = 0.53
        return EvaluationResult(
            primary_metric_name="prompt_task_success_rate",
            primary_metric_value=score,
            guard_metrics={"schema_valid": True, "prompt_word_count": 20},
            metadata={"pack": pack},
            case_details=[EvaluationCaseDetail(case_id="case-1", query="q", score=score)],
        )


def _store(temp_dir):
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    return AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")


def test_confirmation_rerun_persists_passed_attempts(temp_dir) -> None:
    spec = (
        LaneRegistry()
        .get("repl_prompt")
        .model_copy(
            update={
                "acceptance": LaneRegistry()
                .get("repl_prompt")
                .acceptance.model_copy(
                    update={"min_primary_gain": 0.005, "complexity_tax_weight": 0.0}
                ),
                "confirmation_policy": ConfirmationPolicy(
                    mode="rerun",
                    trigger="always",
                    rerun_count=1,
                    require_same_or_better_on_confirmation=True,
                ),
            }
        )
    )
    store = _store(temp_dir)
    runner = AutotuneRunner(
        repo_root=Path.cwd(),
        registry=_TestRegistry(spec, _ConfirmationEvaluator(confirmation_score=0.53)),
        store=store,
        global_parallel_limit=1,
    )

    result = runner.run(
        lane="repl_prompt",
        attempts_override=1,
        dry_run=True,
        pack="smoke",
    )

    assert result.runs
    run = result.runs[0]
    assert run.status == "kept"
    assert run.confirmation_result is not None
    assert run.confirmation_result.status == "passed"
    attempts = store.list_confirmation_attempts(run_id=run.run_id)
    assert len(attempts) == 1
    assert attempts[0].status == "passed"


def test_confirmation_failure_reverts_candidate(temp_dir) -> None:
    spec = (
        LaneRegistry()
        .get("repl_prompt")
        .model_copy(
            update={
                "acceptance": LaneRegistry()
                .get("repl_prompt")
                .acceptance.model_copy(
                    update={"min_primary_gain": 0.005, "complexity_tax_weight": 0.0}
                ),
                "confirmation_policy": ConfirmationPolicy(
                    mode="expanded_pack",
                    trigger="always",
                    expanded_pack_name="regression",
                    require_same_or_better_on_confirmation=True,
                ),
            }
        )
    )
    store = _store(temp_dir)
    runner = AutotuneRunner(
        repo_root=Path.cwd(),
        registry=_TestRegistry(spec, _ConfirmationEvaluator(confirmation_score=0.50)),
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
    assert run.status == "reverted"
    assert run.failure_class == "nondeterminism_detected"
    assert run.confirmation_result is not None
    assert run.confirmation_result.status == "failed"
    report = store.build_report(lane="repl_prompt", last=5)
    assert report.confirmation_required_count >= 1
    assert report.confirmation_failed_count >= 1


def test_confirmation_hybrid_same_pack_reuses_original_baseline(temp_dir) -> None:
    spec = (
        LaneRegistry()
        .get("repl_prompt")
        .model_copy(
            update={
                "acceptance": LaneRegistry()
                .get("repl_prompt")
                .acceptance.model_copy(
                    update={"min_primary_gain": 0.02, "complexity_tax_weight": 0.0}
                ),
                "confirmation_policy": ConfirmationPolicy(
                    mode="hybrid",
                    trigger="always",
                    expanded_pack_name="recent_failures",
                    rerun_count=1,
                    require_same_or_better_on_confirmation=True,
                ),
            }
        )
    )
    store = _store(temp_dir)
    runner = AutotuneRunner(
        repo_root=Path.cwd(),
        registry=_TestRegistry(spec, _SamePackHybridEvaluator()),
        store=store,
        global_parallel_limit=1,
    )

    result = runner.run(
        lane="repl_prompt",
        attempts_override=1,
        dry_run=True,
        pack="recent_failures",
    )

    run = result.runs[0]
    assert run.status == "kept"
    assert run.confirmation_result is not None
    assert run.confirmation_result.status == "passed"


def test_confirmation_hybrid_without_pairwise_judge_can_still_pass(temp_dir) -> None:
    spec = (
        LaneRegistry()
        .get("repl_prompt")
        .model_copy(
            update={
                "acceptance": LaneRegistry()
                .get("repl_prompt")
                .acceptance.model_copy(
                    update={"min_primary_gain": 0.02, "complexity_tax_weight": 0.0}
                ),
                "confirmation_policy": ConfirmationPolicy(
                    mode="hybrid",
                    trigger="always",
                    expanded_pack_name="recent_failures",
                    rerun_count=1,
                    require_same_or_better_on_confirmation=True,
                ),
            }
        )
    )
    store = _store(temp_dir)
    runner = AutotuneRunner(
        repo_root=Path.cwd(),
        registry=_TestRegistry(spec, _SamePackHybridEvaluator()),
        store=store,
        global_parallel_limit=1,
    )

    result = runner.run(
        lane="repl_prompt",
        attempts_override=1,
        dry_run=True,
        pack="recent_failures",
    )

    run = result.runs[0]
    assert run.status == "kept"
    assert run.confirmation_result is not None
    assert run.confirmation_result.status == "passed"
