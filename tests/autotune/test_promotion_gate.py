from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from brain.autotune.promotion_gate import evaluate_promotion_gate
from brain.autotune.review import build_blocked_promotions_summary, build_promotions_summary
from brain.autotune.schemas import (
    CandidateRun,
    ConfirmationResult,
    EnsembleResult,
    JudgeResult,
    LaneHealth,
)
from brain.autotune.store import AutotuneStore
from brain.state import run_migrations


def _store(tmp_path: Path) -> AutotuneStore:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    return AutotuneStore(db_path=db_path, artifacts_root=tmp_path / "artifacts")


def _run(**overrides: object) -> CandidateRun:
    values = {
        "run_id": "run-gate-1",
        "lane": "repl_prompt",
        "status": "kept",
        "parent_commit": "abc",
        "candidate_commit": "def",
        "primary_metric_name": "prompt_task_success_rate",
        "primary_metric_value": 0.85,
        "baseline_primary_value": 0.75,
        "idea_summary": "test idea",
        "duration_sec": 1.0,
        "guard_metrics": {"schema_valid": True},
    }
    values.update(overrides)
    return CandidateRun(**values)


def _ensemble(*, disagreement: bool, confidence: float = 0.9) -> EnsembleResult:
    return EnsembleResult(
        accepted=True,
        required_passed=True,
        score=0.85,
        confidence=confidence,
        disagreement=disagreement,
        judges=[JudgeResult(judge="metric", status="pass", score=0.85, confidence=confidence)],
    )


def _passed_confirmation() -> ConfirmationResult:
    return ConfirmationResult(status="passed", triggered=True)


def _ready_scientific_evidence() -> dict[str, object]:
    return {
        "required": True,
        "promotion_ready": True,
        "paired_case_count": 3,
        "min_paired_cases": 2,
        "primary_delta": 0.1,
        "mean_case_delta": 0.1,
        "lower_confidence_bound": 0.1,
        "reasons": [],
    }


def test_promotion_gate_blocks_missing_baseline() -> None:
    result = evaluate_promotion_gate(_run(baseline_primary_value=None))

    assert result.allowed is False
    assert result.checks["has_baseline"] is False
    assert any("missing_baseline" in reason for reason in result.reasons)


def test_promotion_gate_blocks_disagreement_without_passed_confirmation() -> None:
    blocked = evaluate_promotion_gate(_run(judge_summary=_ensemble(disagreement=True)))
    allowed = evaluate_promotion_gate(
        _run(
            judge_summary=_ensemble(disagreement=True),
            confirmation_result=_passed_confirmation(),
        )
    )

    assert blocked.allowed is False
    assert any("judge_disagreement_without_confirmation" in reason for reason in blocked.reasons)
    assert allowed.allowed is True


def test_promotion_gate_warns_on_low_confidence_without_blocking() -> None:
    result = evaluate_promotion_gate(
        _run(judge_summary=_ensemble(disagreement=False, confidence=0.3))
    )

    assert result.allowed is True
    assert any("low_judge_confidence" in warning for warning in result.warnings)


def test_promotion_gate_blocks_explicit_failed_smoke_evidence() -> None:
    for metadata in (
        {"smoke_failed": True},
        {"smoke_evidence": "failed"},
        {"smoke_status": "error"},
        {"smoke_passed": False},
    ):
        result = evaluate_promotion_gate(_run(metadata=metadata))

        assert result.allowed is False
        assert any("smoke_failed_evidence" in reason for reason in result.reasons)


def test_promotion_gate_blocks_insufficient_scientific_evidence() -> None:
    result = evaluate_promotion_gate(
        _run(
            metadata={
                "scientific_evidence": {
                    "required": True,
                    "promotion_ready": False,
                    "paired_case_count": 1,
                    "min_paired_cases": 2,
                    "primary_delta": 0.1,
                    "lower_confidence_bound": 0.1,
                    "reasons": ["paired_case_count_below_min:1<2"],
                }
            }
        )
    )

    assert result.allowed is False
    assert result.checks["scientific_evidence"]["paired_case_count"] == 1
    assert any("insufficient_scientific_evidence" in reason for reason in result.reasons)


def test_promotion_gate_allows_ready_scientific_evidence() -> None:
    result = evaluate_promotion_gate(
        _run(metadata={"scientific_evidence": _ready_scientific_evidence()})
    )

    assert result.allowed is True
    assert result.checks["scientific_evidence"]["promotion_ready"] is True


def test_promotion_gate_blocks_missing_source_replay_obligation() -> None:
    result = evaluate_promotion_gate(
        _run(
            metadata={
                "scientific_evidence": _ready_scientific_evidence(),
                "effective_pack": "recent_failures",
                "target_execution_plan": {
                    "required_pack": "recent_failures",
                    "source_replay_case_ids": ["qrc_1"],
                },
                "replayed_case_ids": [],
                "passed_replay_case_ids": [],
            }
        )
    )

    assert result.allowed is False
    assert any("missing_replay_reexecution" in reason for reason in result.reasons)
    assert result.checks["replay_obligations"]["required_replay_case_ids"] == ["qrc_1"]


def test_promotion_gate_allows_passed_source_replay_obligation() -> None:
    result = evaluate_promotion_gate(
        _run(
            metadata={
                "scientific_evidence": _ready_scientific_evidence(),
                "effective_pack": "recent_failures",
                "target_execution_plan": {
                    "required_pack": "recent_failures",
                    "source_replay_case_ids": ["qrc_1"],
                },
                "replayed_case_ids": ["qrc_1"],
                "passed_replay_case_ids": ["qrc_1"],
            }
        )
    )

    assert result.allowed is True
    assert result.checks["replay_obligations"]["passed_replay_case_ids"] == ["qrc_1"]


def test_promotion_gate_blocks_missing_candidate_coverage_record() -> None:
    result = evaluate_promotion_gate(
        _run(
            metadata={
                "scientific_evidence": _ready_scientific_evidence(),
                "effective_pack": "recent_failures",
                "target_execution_plan": {
                    "required_pack": "recent_failures",
                    "source_candidate_ids": ["bc_1"],
                },
            }
        )
    )

    assert result.allowed is False
    assert any("had no coverage record: bc_1" in reason for reason in result.reasons)


def test_promotion_gate_blocks_paused_and_invalidated_lanes() -> None:
    paused = LaneHealth(
        lane="repl_prompt",
        status="paused",
        paused_until=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    invalidated = LaneHealth(
        lane="repl_prompt",
        status="invalidated",
        invalidated_by=["vault_retrieval"],
    )

    paused_result = evaluate_promotion_gate(_run(), paused)
    invalidated_result = evaluate_promotion_gate(_run(), invalidated)

    assert paused_result.allowed is False
    assert any("lane_paused" in reason for reason in paused_result.reasons)
    assert invalidated_result.allowed is False
    assert any("lane_invalidated" in reason for reason in invalidated_result.reasons)


def test_promotion_gate_expired_pause_is_warning_only() -> None:
    health = LaneHealth(
        lane="repl_prompt",
        status="paused",
        paused_until=datetime.now(timezone.utc) - timedelta(minutes=5),
    )

    result = evaluate_promotion_gate(_run(), health)

    assert result.allowed is True
    assert any("lane_was_paused" in warning for warning in result.warnings)


def test_blocked_promotion_summary_surfaces_gate_metadata(tmp_path: Path) -> None:
    store = _store(tmp_path)
    run = _run(run_id="blocked-review-run", baseline_primary_value=None)
    run.metadata["promotion_gate"] = evaluate_promotion_gate(run).to_metadata()
    store.save_run(run)

    summary = build_blocked_promotions_summary(store=store)
    promotions = build_promotions_summary(store=store)

    assert summary["blocked_count"] == 1
    assert summary["items"][0]["run_id"] == "blocked-review-run"
    assert any("missing_baseline" in reason for reason in summary["items"][0]["gate_reasons"])
    assert promotions["blocked_count"] == 1
    assert promotions["blocked_items"][0]["run_id"] == "blocked-review-run"


def test_allowed_or_legacy_runs_are_not_blocked_summary_items(tmp_path: Path) -> None:
    store = _store(tmp_path)
    allowed = _run(run_id="allowed-run")
    allowed.metadata["promotion_gate"] = evaluate_promotion_gate(allowed).to_metadata()
    legacy = _run(run_id="legacy-run")
    store.save_run(allowed)
    store.save_run(legacy)

    summary = build_blocked_promotions_summary(store=store)

    assert summary == {"blocked_count": 0, "items": []}
