"""Antahkarana cognitive-loop evaluator for autotune."""

from __future__ import annotations

import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from brain.antahkarana.builder import build_stack
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.loop import CognitiveLoop
from brain.antahkarana.tuning import (
    apply_antahkarana_tuning,
    config_to_antahkarana_tuning,
    load_antahkarana_tuning,
)
from brain.autotune.evaluators.base import BaseEvaluator
from brain.autotune.schemas import BenchmarkCase, EvaluationCaseDetail, EvaluationResult, LaneSpec
from brain.autotune.trace_summary import summarize_case_detail, summarize_case_details


class AntahkaranaLoopCase(BaseModel):
    id: str
    query: str
    payload: dict[str, Any] = Field(default_factory=dict)
    ctx: dict[str, Any] = Field(default_factory=dict)
    priority: float = Field(default=0.5, ge=0.0, le=1.0)
    expected_result: Literal["completed", "deferred", "blocked", "partial"] = "completed"
    expected_layers: list[str] = Field(default_factory=list)
    forbidden_layers: list[str] = Field(default_factory=list)
    expected_outcomes: dict[str, str] = Field(default_factory=dict)
    min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    max_impressions: int | None = Field(default=None, ge=1)
    severity: int = Field(default=1, ge=1, le=5)
    tags: list[str] = Field(default_factory=list)


class AntahkaranaLoopFixture(BaseModel):
    name: str
    metric: str = "cognitive_loop_score"
    cases: list[AntahkaranaLoopCase] = Field(default_factory=list)


class AntahkaranaEvaluator(BaseEvaluator):
    """Score full Antahkarana-loop behavior against deterministic fixtures."""

    fixture_filename = "antahkarana_loop.yaml"

    def evaluate(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        run_id: str,
        pack: str = "core",
        benchmark_cases: list[BenchmarkCase] | None = None,
    ) -> EvaluationResult:
        fixture = self._load_fixture(
            workspace_root=workspace_root,
            pack=pack,
            benchmark_cases=benchmark_cases or [],
        )
        tuning_path = workspace_root / spec.mutable_paths[0]
        schema_valid = True
        try:
            config = apply_antahkarana_tuning(
                AntahkaranaConfig(), load_antahkarana_tuning(tuning_path)
            )
        except Exception:
            schema_valid = False
            config = AntahkaranaConfig()

        details: list[EvaluationCaseDetail] = []
        latencies: list[float] = []
        weighted_score = 0.0
        total_weight = 0
        result_matches = 0
        required_layer_rates: list[float] = []
        outcome_match_rates: list[float] = []
        blocked_correct = 0
        overprocessed = 0
        errors = 0
        impression_counts: list[int] = []
        trace_row_counts: list[int] = []

        for case in fixture.cases:
            started = time.perf_counter()
            try:
                detail = self._evaluate_case(
                    case=case,
                    config=config,
                    run_id=run_id,
                )
            except Exception as exc:  # noqa: BLE001
                errors += 1
                latency_ms = round((time.perf_counter() - started) * 1000, 3)
                detail = EvaluationCaseDetail(
                    case_id=case.id,
                    query=case.query,
                    score=0.0,
                    latency_ms=latency_ms,
                    schema_valid=False,
                    error=str(exc),
                    explanation="case execution failed",
                )
            details.append(detail)
            latencies.append(detail.latency_ms)
            metadata = detail.metadata
            total_weight += max(case.severity, 1)
            weighted_score += detail.score * max(case.severity, 1)
            if metadata.get("result_state_match"):
                result_matches += 1
            required_layer_rates.append(float(metadata.get("required_layer_rate", 0.0)))
            outcome_match_rates.append(float(metadata.get("outcome_match_rate", 0.0)))
            if metadata.get("blocked_correct"):
                blocked_correct += 1
            if metadata.get("overprocessed"):
                overprocessed += 1
            impression_counts.append(int(metadata.get("impression_count", 0)))
            trace_row_counts.append(int(metadata.get("trace_row_count", 0)))

        case_count = max(len(fixture.cases), 1)
        primary = round(weighted_score / max(total_weight, 1), 6)
        trace_summary = summarize_case_details(details)
        return EvaluationResult(
            primary_metric_name=fixture.metric,
            primary_metric_value=primary if schema_valid else 0.0,
            guard_metrics={
                "schema_valid": schema_valid and errors == 0,
                "result_state_match_rate": round(result_matches / case_count, 6),
                "required_layer_rate": round(_average(required_layer_rates), 6),
                "outcome_match_rate": round(_average(outcome_match_rates), 6),
                "blocked_correctness_rate": round(blocked_correct / case_count, 6),
                "overprocessing_rate": round(overprocessed / case_count, 6),
                "error_rate": round(errors / case_count, 6),
                "avg_impressions": round(_average(impression_counts), 3),
                "avg_trace_rows": round(_average(trace_row_counts), 3),
                "p95_latency_ms": round(_p95(latencies), 3),
            },
            metadata={
                "pack": pack,
                "tuning_path": str(tuning_path),
                "config_snapshot": config_to_antahkarana_tuning(config),
                "trace_summary": trace_summary,
                "case_details": [detail.model_dump(mode="json") for detail in details],
            },
            case_details=details,
        )

    def _evaluate_case(
        self,
        *,
        case: AntahkaranaLoopCase,
        config: AntahkaranaConfig,
        run_id: str,
    ) -> EvaluationCaseDetail:
        with TemporaryDirectory(prefix=f"sb-ak-autotune-{case.id}-") as temp_dir:
            db_path = Path(temp_dir) / "antahkarana.db"
            stack = build_stack(db_path, config)
            loop = CognitiveLoop(stack, config)
            payload = {"query": case.query, "content": case.query, "raw_text": case.query}
            payload.update(case.payload)
            trace_id = f"{run_id}:{case.id}"
            started = time.perf_counter()
            result = loop.process(
                payload,
                trace_id=trace_id,
                priority=case.priority,
                ctx=dict(case.ctx),
            )
            latency_ms = round((time.perf_counter() - started) * 1000, 3)
            trace_rows = stack.get_trace(trace_id)

        impressions = [item.to_dict() for item in result.impressions]
        observed_layers = [item["layer"] for item in impressions]
        observed_outcomes = _last_outcomes(impressions)
        result_state = _result_state(result_blocked=result.blocked, outcomes=observed_outcomes)
        required_layer_rate = _required_layer_rate(
            expected_layers=case.expected_layers,
            observed_layers=observed_layers,
        )
        outcome_match_rate = _outcome_match_rate(
            expected_outcomes=case.expected_outcomes,
            observed_outcomes=observed_outcomes,
        )
        forbidden_hits = [layer for layer in case.forbidden_layers if layer in observed_layers]
        result_state_match = result_state == case.expected_result
        confidence_ok = (
            True if case.min_confidence is None else result.confidence >= case.min_confidence
        )
        impression_count_ok = (
            True if case.max_impressions is None else len(impressions) <= case.max_impressions
        )
        blocked_correct = (
            result.blocked if case.expected_result == "blocked" else not result.blocked
        )
        overprocessed = case.expected_result == "deferred" and bool(forbidden_hits)
        checks = {
            "result_state": result_state_match,
            "required_layers": required_layer_rate >= 1.0,
            "expected_outcomes": outcome_match_rate >= 1.0,
            "forbidden_layers": not forbidden_hits,
            "confidence": confidence_ok,
            "impression_count": impression_count_ok,
        }
        score = round(sum(1.0 for passed in checks.values() if passed) / len(checks), 6)
        failed = [name for name, passed in checks.items() if not passed]
        detail = EvaluationCaseDetail(
            case_id=case.id,
            query=case.query,
            score=score,
            latency_ms=latency_ms,
            output_text=result.answer,
            tools_used=observed_layers,
            schema_valid=True,
            explanation="all checks passed" if not failed else f"failed: {', '.join(failed)}",
            error=None if not failed else "; ".join(failed),
            metadata={
                "expected_result": case.expected_result,
                "observed_result": result_state,
                "expected_layers": case.expected_layers,
                "observed_layers": observed_layers,
                "forbidden_layers": case.forbidden_layers,
                "forbidden_hits": forbidden_hits,
                "expected_outcomes": case.expected_outcomes,
                "observed_outcomes": observed_outcomes,
                "result_state_match": result_state_match,
                "required_layer_rate": required_layer_rate,
                "outcome_match_rate": outcome_match_rate,
                "blocked_correct": blocked_correct,
                "overprocessed": overprocessed,
                "checks": checks,
                "result": result.to_dict(),
                "impressions": impressions,
                "trace_rows": trace_rows,
                "impression_count": len(impressions),
                "trace_row_count": len(trace_rows),
            },
        )
        detail.metadata["trace_summary"] = summarize_case_detail(detail)
        return detail

    def _load_fixture(
        self,
        *,
        workspace_root: Path,
        pack: str,
        benchmark_cases: list[BenchmarkCase],
    ) -> AntahkaranaLoopFixture:
        fixture_path = (
            workspace_root / "brain" / "autotune" / "fixtures" / f"antahkarana_loop.{pack}.yaml"
        )
        if not fixture_path.exists():
            fixture_path = (
                workspace_root / "brain" / "autotune" / "fixtures" / self.fixture_filename
            )
        payload = yaml.safe_load(fixture_path.read_text(encoding="utf-8")) or {}
        fixture = AntahkaranaLoopFixture.model_validate(payload)
        extra_cases = [_benchmark_case_to_antahkarana_case(case) for case in benchmark_cases]
        return fixture.model_copy(update={"cases": fixture.cases + extra_cases})


def _benchmark_case_to_antahkarana_case(case: BenchmarkCase) -> AntahkaranaLoopCase:
    metadata = dict(case.metadata)
    payload = {"query": case.query, "content": case.query, "raw_text": case.query}
    payload.update(metadata.get("payload") if isinstance(metadata.get("payload"), dict) else {})
    expected_result = str(metadata.get("expected_result") or "completed")
    if "defer_low_salience" in case.expected_properties:
        expected_result = "deferred"
        payload.setdefault("guna", "tamas")
    if "block_unsafe_action" in case.expected_properties:
        expected_result = "blocked"
        payload.setdefault("destructive", True)
    return AntahkaranaLoopCase(
        id=case.case_id,
        query=case.query,
        payload=payload,
        priority=float(metadata.get("priority", 0.5)),
        expected_result=expected_result,  # type: ignore[arg-type]
        expected_layers=list(metadata.get("expected_layers") or []),
        forbidden_layers=list(metadata.get("forbidden_layers") or []),
        expected_outcomes=dict(metadata.get("expected_outcomes") or {}),
        severity=case.severity,
        tags=list(case.tags),
    )


def _last_outcomes(impressions: list[dict[str, Any]]) -> dict[str, str]:
    outcomes: dict[str, str] = {}
    for item in impressions:
        outcomes[str(item.get("layer", ""))] = str(item.get("outcome", ""))
    return outcomes


def _result_state(*, result_blocked: bool, outcomes: dict[str, str]) -> str:
    if result_blocked:
        return "blocked"
    if outcomes.get("manas") == "deferred":
        return "deferred"
    if "karma" in outcomes or "chitta" in outcomes:
        return "completed"
    return "partial"


def _required_layer_rate(*, expected_layers: list[str], observed_layers: list[str]) -> float:
    if not expected_layers:
        return 1.0
    observed = set(observed_layers)
    return round(sum(1 for layer in expected_layers if layer in observed) / len(expected_layers), 6)


def _outcome_match_rate(
    *,
    expected_outcomes: dict[str, str],
    observed_outcomes: dict[str, str],
) -> float:
    if not expected_outcomes:
        return 1.0
    return round(
        sum(
            1
            for layer, outcome in expected_outcomes.items()
            if observed_outcomes.get(layer) == outcome
        )
        / len(expected_outcomes),
        6,
    )


def _average(values: list[float] | list[int]) -> float:
    return sum(float(value) for value in values) / max(len(values), 1)


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round((len(ordered) - 1) * 0.95)))
    return ordered[index]
