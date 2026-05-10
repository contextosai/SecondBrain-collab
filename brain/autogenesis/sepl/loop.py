"""EvolutionaryLoop — orchestrates the ρ/σ/ι/ε/κ cycle (paper Algorithm 1).

Input:
    * ``ResourceRegistry``  — where variables live and versions are committed
    * ``Objective``         — what we are optimising
    * ``Trace``             — evidence from the just-completed run

Output:
    * ``EvolutionReport``   — full audit trail of a single evolution step

The loop is deliberately synchronous and single-iteration. Callers drive
multi-step evolution by calling ``run()`` repeatedly — this keeps the
operator algebra testable and makes each step independently auditable.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..rspl.entity import EntityType, ResourceRecord
from ..rspl.registry import ResourceRegistry
from ..rspl.tracer import AGPTracer
from .operators import (
    CommitOp,
    EvaluateOp,
    ImproveOp,
    ReflectOp,
    SelectOp,
)
from .spaces import Evaluation, Hypothesis, Modification, Objective, Trace
from .variables import VariableLifting, VariableSet

log = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# Report
# ----------------------------------------------------------------------


@dataclass
class EvolutionReport:
    """Every artifact produced during one loop iteration."""

    run_id: str
    objective: Objective
    hypothesis: Hypothesis
    selected: VariableSet
    modification: Modification
    baseline: Evaluation
    evaluation: Evaluation
    committed: list[ResourceRecord] = field(default_factory=list)
    started_at: float = 0.0
    ended_at: float = 0.0
    status: str = "ok"  # "ok" | "rejected" | "error"
    error: str | None = None

    @property
    def committed_count(self) -> int:
        return len(self.committed)

    @property
    def delta(self) -> float:
        return self.evaluation.score - self.baseline.score

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "delta": self.delta,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "objective": self.objective.to_dict(),
            "hypothesis": self.hypothesis.to_dict(),
            "selected": self.selected.to_dict(),
            "modification": self.modification.to_dict(),
            "baseline": self.baseline.to_dict(),
            "evaluation": self.evaluation.to_dict(),
            "committed": [
                {"type": r.type.value, "name": r.name, "version": r.version} for r in self.committed
            ],
            "error": self.error,
        }


# ----------------------------------------------------------------------
# Loop
# ----------------------------------------------------------------------


class EvolutionaryLoop:
    """Bind operators and the registry into one callable loop.

    ``reflect`` and ``select`` default to the deterministic implementations
    in ``operators.py``; ``improve`` and ``evaluate`` MUST be supplied by
    the caller (they are optimisation-specific and typically invoke an
    LLM, judge, or real-environment rollout).
    """

    def __init__(
        self,
        registry: ResourceRegistry,
        *,
        reflect: ReflectOp | None = None,
        select: SelectOp | None = None,
        improve: ImproveOp,
        evaluate: EvaluateOp,
        commit: CommitOp | None = None,
        tracer: AGPTracer | None = None,
    ) -> None:
        self._registry = registry
        self._reflect = reflect or ReflectOp()
        self._select = select or SelectOp()
        self._improve = improve
        self._evaluate = evaluate
        self._commit = commit or CommitOp(registry)
        self._tracer = tracer or AGPTracer(namespace="agp.sepl")
        self._lifting = VariableLifting(registry)

    # ------------------------------------------------------------------
    # Public entrypoints
    # ------------------------------------------------------------------

    def run(
        self,
        *,
        objective: Objective,
        trace: Trace,
        scope_types: list[EntityType] | None = None,
        scope_names: list[tuple[EntityType, str]] | None = None,
        bump: str = "minor",
    ) -> EvolutionReport:
        """Execute one ρ→σ→ι→ε→κ iteration and return a full report."""
        run_id = trace.run_id or f"sepl-{uuid.uuid4().hex[:10]}"
        report_stub = {
            "run_id": run_id,
            "objective": objective.to_dict(),
        }
        self._tracer.emit("loop.start", report_stub)

        started = time.time()
        try:
            variables = self._lifting.lift(types=scope_types, names=scope_names)
            baseline = self._evaluate(variables, objective)

            hypothesis = self._reflect(variables, trace)
            self._tracer.emit("loop.reflect", hypothesis.to_dict())

            selected = self._select(hypothesis, variables)
            self._tracer.emit(
                "loop.select",
                {"count": len(selected), "handles": [v.handle for v in selected.variables]},
            )

            modification = self._improve(selected, trace, hypothesis)
            self._tracer.emit("loop.improve", modification.to_dict())

            candidate = modification.apply_to(variables)
            evaluation = self._evaluate(candidate, objective, baseline=baseline)
            self._tracer.emit("loop.evaluate", evaluation.to_dict())

            committed = self._commit(
                evaluation,
                modification,
                baseline=baseline,
                objective=objective,
                bump=bump,
            )

            status = "ok" if committed else "rejected"
            report = EvolutionReport(
                run_id=run_id,
                objective=objective,
                hypothesis=hypothesis,
                selected=selected,
                modification=modification,
                baseline=baseline,
                evaluation=evaluation,
                committed=committed,
                started_at=started,
                ended_at=time.time(),
                status=status,
            )
            self._tracer.emit("loop.end", report.to_dict())
            return report

        except Exception as exc:  # pragma: no cover - defensive
            log.exception("sepl loop failed: %s", exc)
            report = EvolutionReport(
                run_id=run_id,
                objective=objective,
                hypothesis=Hypothesis(),
                selected=VariableSet(),
                modification=Modification(),
                baseline=Evaluation(),
                evaluation=Evaluation(),
                started_at=started,
                ended_at=time.time(),
                status="error",
                error=str(exc),
            )
            self._tracer.emit("loop.error", {"error": str(exc), "run_id": run_id})
            return report

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @property
    def registry(self) -> ResourceRegistry:
        return self._registry

    @property
    def tracer(self) -> AGPTracer:
        return self._tracer


__all__ = ["EvolutionaryLoop", "EvolutionReport"]
