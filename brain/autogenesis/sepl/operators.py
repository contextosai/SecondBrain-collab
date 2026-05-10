"""SEPL operators — the five-verb closed-loop algebra (paper §3.2.3).

* **ρ (Reflect)**  : (V_evo, Z)          → H
* **σ (Select)**   : (H, V_evo)          → V_sub
* **ι (Improve)**  : (V_sub, Z, H)       → D
* **ε (Evaluate)** : (V_evo ⊕ D, G)      → S
* **κ (Commit)**   : (S, V_evo, D)       → V_evo'  (via ResourceRegistry)

Each operator is an abstract base with a concrete default implementation
used in tests; pluggable subclasses live under ``sepl.optimizers``.

All operators are pure in the sense that they do not mutate the passed
arguments — Commit is the only operator with side effects (it writes
through RSPL) and it returns the new version record so callers can audit.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, Callable

from ..rspl.entity import ResourceRecord
from ..rspl.registry import ResourceRegistry
from .spaces import (
    Evaluation,
    Hypothesis,
    HypothesisTarget,
    Modification,
    Objective,
    Trace,
    VariableEdit,
)
from .variables import VariableSet

log = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# Base Operator
# ----------------------------------------------------------------------


class Operator(ABC):
    """Tagged base class so the loop can ask each step for its name."""

    name: str = "operator"

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "class": self.__class__.__name__}


# ----------------------------------------------------------------------
# ρ — Reflect
# ----------------------------------------------------------------------


class ReflectOp(Operator):
    """Produce a Hypothesis from (variables, trace).

    The default heuristic picks every trainable variable and marks them
    equally — concrete optimisers (LLM reflection, credit assignment)
    override ``__call__``.
    """

    name = "reflect"

    def __call__(self, variables: VariableSet, trace: Trace) -> Hypothesis:
        targets = [
            HypothesisTarget(type=v.type, name=v.name, reason="trainable")
            for v in variables.trainable()
        ]
        return Hypothesis(
            targets=targets,
            rationale="default reflection: all trainable variables in scope",
            confidence=0.25,
        )


# ----------------------------------------------------------------------
# σ — Select
# ----------------------------------------------------------------------


class SelectOp(Operator):
    """Resolve the Hypothesis into a concrete sub-set of variables.

    Default: intersect hypothesis targets with trainable variables and
    cap the count (``max_targets``). Only trainable variables are ever
    selected — the learnability mask is load-bearing.
    """

    name = "select"

    def __init__(self, *, max_targets: int = 4) -> None:
        self._max = max_targets

    def __call__(self, hypothesis: Hypothesis, variables: VariableSet) -> VariableSet:
        if not hypothesis.targets:
            # Fall back to all trainable variables
            return VariableSet(
                variables=list(variables.trainable()),
                artifacts=dict(variables.artifacts),
            )
        wanted = {(t.type, t.name) for t in hypothesis.targets}
        picked = [v for v in variables.variables if v.trainable and (v.type, v.name) in wanted]
        return VariableSet(
            variables=picked[: self._max],
            artifacts=dict(variables.artifacts),
        )


# ----------------------------------------------------------------------
# ι — Improve
# ----------------------------------------------------------------------


class ImproveOp(Operator):
    """Propose concrete edits to the selected sub-set."""

    name = "improve"

    @abstractmethod
    def __call__(
        self,
        selected: VariableSet,
        trace: Trace,
        hypothesis: Hypothesis,
    ) -> Modification:
        """Return a Modification. Subclasses MUST implement."""


class NoOpImprove(ImproveOp):
    """Test-only Improve operator: returns identity edits.

    Useful for shape-testing the loop without invoking an LLM.
    """

    name = "improve.noop"

    def __call__(
        self,
        selected: VariableSet,
        trace: Trace,
        hypothesis: Hypothesis,
    ) -> Modification:
        edits = [
            VariableEdit(
                type=v.type,
                name=v.name,
                payload=dict(v.payload),
                rationale="no-op (identity)",
            )
            for v in selected.variables
        ]
        return Modification(edits=edits, summary="no-op")


# ----------------------------------------------------------------------
# ε — Evaluate
# ----------------------------------------------------------------------


class EvaluateOp(Operator):
    """Score a candidate VariableSet against an Objective."""

    name = "evaluate"

    @abstractmethod
    def __call__(
        self,
        candidate: VariableSet,
        objective: Objective,
        *,
        baseline: Evaluation | None = None,
    ) -> Evaluation:
        """Return an Evaluation. Subclasses MUST implement."""


class CallableEvaluator(EvaluateOp):
    """Wrap a user-supplied scoring function into an EvaluateOp.

    The function signature is ``fn(candidate, objective) -> Evaluation | float``.
    If a float is returned, it is wrapped into an Evaluation automatically.
    """

    name = "evaluate.callable"

    def __init__(
        self,
        fn: Callable[[VariableSet, Objective], Evaluation | float],
        *,
        accept_threshold: float = 0.0,
    ) -> None:
        self._fn = fn
        self._threshold = accept_threshold

    def __call__(
        self,
        candidate: VariableSet,
        objective: Objective,
        *,
        baseline: Evaluation | None = None,
    ) -> Evaluation:
        result = self._fn(candidate, objective)
        if isinstance(result, Evaluation):
            evaluation = result
        else:
            evaluation = Evaluation(
                score=float(result),
                components={"score": float(result)},
                judgement="callable-evaluator",
                passed=float(result) >= self._threshold,
            )
        if baseline is not None and not evaluation.judgement:
            delta = evaluation.score - baseline.score
            evaluation.judgement = f"delta={delta:+.4f}"
        return evaluation


# ----------------------------------------------------------------------
# κ — Commit
# ----------------------------------------------------------------------


class CommitOp(Operator):
    """Write accepted edits back into the ResourceRegistry.

    Default accepts edits when Evaluate says ``passed`` **and** (optionally)
    the score strictly beats the baseline. Writes every accepted edit as a
    new version via ``ContextManager.set_variables``.
    """

    name = "commit"

    def __init__(
        self,
        registry: ResourceRegistry,
        *,
        strict_improvement: bool = True,
    ) -> None:
        self._registry = registry
        self._strict = strict_improvement

    def should_commit(
        self,
        evaluation: Evaluation,
        *,
        baseline: Evaluation | None = None,
        objective: Objective | None = None,
    ) -> bool:
        if not evaluation.passed:
            return False
        if baseline is None:
            return True
        if not self._strict:
            return True
        higher_is_better = True if objective is None else objective.higher_is_better
        return (
            evaluation.score > baseline.score
            if higher_is_better
            else evaluation.score < baseline.score
        )

    def __call__(
        self,
        evaluation: Evaluation,
        modification: Modification,
        *,
        baseline: Evaluation | None = None,
        objective: Objective | None = None,
        bump: str = "minor",
    ) -> list[ResourceRecord]:
        if not self.should_commit(evaluation, baseline=baseline, objective=objective):
            log.debug(
                "sepl commit: rejected (score=%s baseline=%s passed=%s)",
                evaluation.score,
                baseline.score if baseline else None,
                evaluation.passed,
            )
            return []

        committed: list[ResourceRecord] = []
        for edit in modification.edits:
            try:
                mgr = self._registry.manager(edit.type)
                record = mgr.set_variables(edit.name, edit.payload, bump=bump)
                committed.append(record)
            except KeyError:
                log.warning(
                    "sepl commit: missing resource %s/%s — skipping",
                    edit.type.value,
                    edit.name,
                )
            except Exception as exc:  # pragma: no cover - defensive
                log.warning(
                    "sepl commit: failed on %s/%s: %s",
                    edit.type.value,
                    edit.name,
                    exc,
                )
        return committed


__all__ = [
    "Operator",
    "ReflectOp",
    "SelectOp",
    "ImproveOp",
    "NoOpImprove",
    "EvaluateOp",
    "CallableEvaluator",
    "CommitOp",
]
