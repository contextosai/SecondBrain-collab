"""DeterministicOptimizer — a rule-based SEPL improve operator.

Used as a cheap baseline and test harness. It rewrites each selected
variable using a caller-supplied transform function — no LLM involvement.
"""

from __future__ import annotations

from typing import Callable

from ..spaces import Hypothesis, Modification, Trace, VariableEdit
from ..variables import VariableSet
from ..operators import ImproveOp


TransformFn = Callable[[dict], dict]


class DeterministicOptimizer(ImproveOp):
    """Apply a fixed transform to every selected variable's payload.

    The transform must be pure (no hidden state) — same input always yields
    the same output, and neighbouring runs don't interfere.
    """

    name = "improve.deterministic"

    def __init__(self, transform: TransformFn, *, rationale: str = "") -> None:
        self._transform = transform
        self._rationale = rationale or "deterministic transform"

    def __call__(
        self,
        selected: VariableSet,
        trace: Trace,
        hypothesis: Hypothesis,
    ) -> Modification:
        edits = []
        for variable in selected.variables:
            new_payload = self._transform(dict(variable.payload))
            if new_payload == variable.payload:
                continue
            edits.append(
                VariableEdit(
                    type=variable.type,
                    name=variable.name,
                    payload=new_payload,
                    rationale=self._rationale,
                )
            )
        return Modification(edits=edits, summary=self._rationale)


__all__ = ["DeterministicOptimizer"]
