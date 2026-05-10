"""Base evaluator contracts for autotune."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from brain.autotune.schemas import BenchmarkCase, EvaluationResult, LaneSpec


class BaseEvaluator(ABC):
    """Frozen evaluator contract for one lane family."""

    @abstractmethod
    def evaluate(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        run_id: str,
        pack: str = "core",
        benchmark_cases: list[BenchmarkCase] | None = None,
    ) -> EvaluationResult:
        raise NotImplementedError
