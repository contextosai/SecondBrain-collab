"""Router evaluator placeholder for future deterministic router lanes."""

from __future__ import annotations

from pathlib import Path

from brain.autotune.evaluators.base import BaseEvaluator
from brain.autotune.schemas import BenchmarkCase, EvaluationResult, LaneSpec


class RouterEvaluator(BaseEvaluator):
    """Reserved for future router-lane evals."""

    def evaluate(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        run_id: str,
        pack: str = "core",
        benchmark_cases: list[BenchmarkCase] | None = None,
    ) -> EvaluationResult:
        _ = (workspace_root, run_id, pack, benchmark_cases)
        raise NotImplementedError(
            f"Router evaluator is not implemented for lane {spec.name!r}; keep the lane disabled until a fixture suite exists."  # noqa: E501
        )
