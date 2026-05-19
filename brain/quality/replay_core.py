"""Core types for executable quality replay cases."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .models import QualityReplayCase


@dataclass(frozen=True)
class ReplayExecutionRequest:
    """Execution input for a quality replay adapter."""

    replay_case: QualityReplayCase
    work_db_path: Path
    repo_root: Path = field(default_factory=Path.cwd)

    @property
    def case_id(self) -> str:
        return self.replay_case.case_id

    @property
    def lane(self) -> str:
        return str(self.replay_case.lane or "").strip()

    @property
    def source_kind(self) -> str:
        metadata = self.replay_case.metadata if isinstance(self.replay_case.metadata, dict) else {}
        return str(metadata.get("benchmark_candidate_source_type") or "").strip()

    @property
    def target_suite(self) -> str:
        return str(self.replay_case.target_suite or "").strip()


@dataclass(frozen=True)
class ReplayExecutionResult:
    """Measured result for one quality replay case execution."""

    case_id: str
    adapter: str
    status: str
    passed: bool
    runnable: bool
    score: float = 0.0
    reason: str = ""
    expected: dict[str, Any] = field(default_factory=dict)
    actual: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "adapter": self.adapter,
            "status": self.status,
            "passed": self.passed,
            "runnable": self.runnable,
            "score": self.score,
            "reason": self.reason,
            "expected": self.expected,
            "actual": self.actual,
            "metrics": self.metrics,
            "metadata": self.metadata,
        }


class ReplayAdapter(Protocol):
    """Executable adapter for one replay source kind or target suite."""

    name: str

    def supports(self, request: ReplayExecutionRequest) -> bool:
        """Return True when this adapter can execute ``request``."""

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        """Execute ``request`` and return measured replay evidence."""


class ReplayAdapterRegistry:
    """Ordered registry of replay adapters."""

    def __init__(self, adapters: list[ReplayAdapter] | None = None) -> None:
        self._adapters: list[ReplayAdapter] = []
        for adapter in adapters or []:
            self.register(adapter)

    def register(self, adapter: ReplayAdapter) -> None:
        self._adapters.append(adapter)

    def adapters_for(self, request: ReplayExecutionRequest) -> list[ReplayAdapter]:
        supported: list[ReplayAdapter] = []
        for adapter in self._adapters:
            try:
                if adapter.supports(request):
                    supported.append(adapter)
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue
        return supported

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        for adapter in self.adapters_for(request):
            return adapter.execute(request)
        return ReplayExecutionResult(
            case_id=request.case_id,
            adapter="none",
            status="not_runnable",
            passed=False,
            runnable=False,
            reason=(
                "no executable replay adapter for "
                f"target_suite={request.target_suite!r} lane={request.lane!r}"
            ),
            expected={
                "target_suite": request.target_suite,
                "failure_signatures": list(request.replay_case.failure_signatures),
            },
            actual={},
            metrics={"runnable": 0.0},
            metadata={"replay_case": request.replay_case.model_dump(mode="json")},
        )


def not_runnable(
    replay_case: QualityReplayCase,
    *,
    adapter: str,
    reason: str,
    expected: dict[str, Any] | None = None,
) -> ReplayExecutionResult:
    return ReplayExecutionResult(
        case_id=replay_case.case_id,
        adapter=adapter,
        status="not_runnable",
        passed=False,
        runnable=False,
        reason=reason,
        expected=expected
        or {
            "target_suite": replay_case.target_suite,
            "failure_signatures": list(replay_case.failure_signatures),
        },
        actual={},
        metrics={"runnable": 0.0},
    )


def safe_run_token(value: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in value)[:80] or "case"
