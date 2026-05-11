"""AutoData lane evaluator for autotune.

The autotune ``autodata`` lane mutates ``brain/autodata/tuning.yaml`` and
this evaluator scores the resulting harness on a fixture pack of synthetic
sources. The fixture carries deterministic stub-provider responses, so the
lane runs offline and is reproducible — autotune can iterate hundreds of
times without burning real LLM cost.

Primary metric: ``autodata_acceptance_rate`` (accepted / total sources).
Guards: avg_gap, qv_pass_rate, avg_strong_score, p95_latency_ms, schema_valid.
"""

from __future__ import annotations

import time
from pathlib import Path

from brain.autodata.contracts import AutoDataConfig
from brain.autodata.fixtures import (
    AutoDataFixture,
    StubProvider,
    load_fixture,
    make_fixture_router,
)
from brain.autodata.loop import AutoDataLoop
from brain.autodata.tuning import (
    apply_autodata_tuning,
    coerce_autodata_tuning,
    load_autodata_tuning,
)
from brain.autotune.evaluators.base import BaseEvaluator
from brain.autotune.schemas import (
    BenchmarkCase,
    EvaluationCaseDetail,
    EvaluationResult,
    LaneSpec,
)


class AutoDataEvaluator(BaseEvaluator):
    """Score an AutoData tuning configuration over a fixture pack."""

    fixture_filename = "autodata.yaml"

    def evaluate(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        run_id: str,
        pack: str = "core",
        benchmark_cases: list[BenchmarkCase] | None = None,
    ) -> EvaluationResult:
        del benchmark_cases  # Not used by AutoData lane (fixtures are pre-canned).

        fixture = self._load_fixture(workspace_root=workspace_root, pack=pack)
        tuning_path = workspace_root / spec.mutable_paths[0]

        schema_valid = True
        try:
            tuning = load_autodata_tuning(tuning_path)
            tuning = coerce_autodata_tuning(tuning)
        except Exception:  # noqa: BLE001
            schema_valid = False
            tuning = {}

        config = apply_autodata_tuning(AutoDataConfig(max_rounds=4), tuning)
        provider = StubProvider(make_fixture_router(fixture))
        loop = AutoDataLoop.from_tuning(
            tuning=tuning,
            challenger=provider,
            qv=provider,
            weak=provider,
            strong=provider,
            judge=provider,
            base_config=config,
        )

        details: list[EvaluationCaseDetail] = []
        latencies: list[float] = []
        accepted_count = 0
        gaps: list[float] = []
        qv_passes = 0
        strong_avgs: list[float] = []

        for src in fixture.sources:
            started = time.perf_counter()
            try:
                result = loop.generate_for_source(
                    source_text=src.text, source_id=src.id, title=src.title
                )
            except Exception as exc:  # noqa: BLE001
                latency_ms = round((time.perf_counter() - started) * 1000, 3)
                details.append(
                    EvaluationCaseDetail(
                        case_id=src.id,
                        query=src.title,
                        score=0.0,
                        latency_ms=latency_ms,
                        schema_valid=False,
                        error=str(exc),
                        explanation="case execution failed",
                    )
                )
                latencies.append(latency_ms)
                continue
            latency_ms = round((time.perf_counter() - started) * 1000, 3)
            latencies.append(latency_ms)

            best_round = result.rounds[-1] if result.rounds else None
            if best_round is not None:
                gap = best_round.gap
                if gap is not None:
                    gaps.append(gap)
                if best_round.qv.passed:
                    qv_passes += 1
                if best_round.strong is not None:
                    strong_avgs.append(best_round.strong.average)

            if result.accepted:
                accepted_count += 1

            details.append(
                EvaluationCaseDetail(
                    case_id=src.id,
                    query=src.title,
                    score=1.0 if result.accepted else 0.0,
                    latency_ms=latency_ms,
                    schema_valid=True,
                    explanation=(
                        f"accepted in round {result.final_accepted_round}"
                        if result.accepted
                        else (
                            "rejected after "
                            f"{result.total_rounds} rounds: "
                            + (
                                "; ".join(best_round.reject_reasons)
                                if best_round and best_round.reject_reasons
                                else "no rounds executed"
                            )
                        )
                    ),
                    metadata={
                        "total_rounds": result.total_rounds,
                        "final_accepted_round": result.final_accepted_round,
                        "weak_avg": (
                            best_round.weak.average if best_round and best_round.weak else None
                        ),
                        "strong_avg": (
                            best_round.strong.average if best_round and best_round.strong else None
                        ),
                        "gap": best_round.gap if best_round else None,
                    },
                )
            )

        n = max(len(fixture.sources), 1)
        primary = round(accepted_count / n, 6) if schema_valid else 0.0
        return EvaluationResult(
            primary_metric_name="autodata_acceptance_rate",
            primary_metric_value=primary,
            guard_metrics={
                "schema_valid": schema_valid,
                "avg_gap": round(_avg(gaps), 6),
                "qv_pass_rate": round(qv_passes / n, 6),
                "avg_strong_score": round(_avg(strong_avgs), 6),
                "p95_latency_ms": round(_p95(latencies), 3),
            },
            metadata={
                "pack": pack,
                "tuning_path": str(tuning_path),
                "fixture": fixture.name,
                "tuning_snapshot": tuning,
                "n_sources": len(fixture.sources),
            },
            case_details=details,
        )

    # ── helpers ──────────────────────────────────────────────────────────────

    def _load_fixture(self, *, workspace_root: Path, pack: str) -> AutoDataFixture:
        """Resolve a fixture by pack name OR absolute path.

        Lookup order:
          1. ``pack`` is an existing file path (absolute or relative) — load directly.
          2. ``brain/autotune/fixtures/autodata.<pack>.yaml`` under workspace_root.
          3. ``brain/autotune/fixtures/autodata.yaml`` (default fallback) under workspace_root.

        Letting ``pack`` be a path enables vault-grounded fixtures emitted by
        ``sb autodata fixture-init`` to be scored without copying them into
        the repo's fixtures directory.
        """

        as_path = Path(pack) if pack else None
        if as_path is not None:
            absolute = as_path if as_path.is_absolute() else workspace_root / as_path
            if absolute.exists() and absolute.is_file():
                return load_fixture(absolute)
        candidates = [
            workspace_root / "brain" / "autotune" / "fixtures" / f"autodata.{pack}.yaml",
            workspace_root / "brain" / "autotune" / "fixtures" / self.fixture_filename,
        ]
        for path in candidates:
            if path.exists():
                return load_fixture(path)
        raise FileNotFoundError(
            f"no AutoData fixture found for pack={pack!r} under "
            f"{workspace_root}/brain/autotune/fixtures/ (also tried as a path)"
        )


def _avg(values: list[float]) -> float:
    if not values:
        return 0.0
    return sum(values) / len(values)


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((len(ordered) - 1) * 0.95)))
    return ordered[idx]


__all__ = ["AutoDataEvaluator"]
