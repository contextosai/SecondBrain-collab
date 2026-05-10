"""SEPL auxiliary spaces (paper §3.2.2).

Five typed spaces connect the operators:

* **Trace (Z)**         — what happened during execution
* **Hypothesis (H)**    — candidate variable subsets to edit, with rationale
* **Modification (D)**  — concrete proposed variable rewrites
* **Objective (G)**     — task + metrics + rubric the run is optimising
* **Evaluation (S)**    — scored outcome across one or more rubrics

Each space is a small dataclass with ``to_dict`` so every step of the loop
is persistable and LLM-legible. SEPL operators consume and produce these
values; nothing else couples them together.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..rspl.entity import EntityType
from .variables import EvolvableVariable, VariableSet


# ----------------------------------------------------------------------
# Trace (Z) — captured execution
# ----------------------------------------------------------------------


@dataclass
class Trace:
    """Execution evidence Reflect (ρ) reasons over.

    Populated from SB's EventLog, tool traces, and optimiser-supplied
    artefacts (y).
    """

    run_id: str
    events: list[dict[str, Any]] = field(default_factory=list)
    artifacts: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)
    notes: str = ""

    def add_event(self, kind: str, payload: dict[str, Any]) -> None:
        self.events.append({"kind": kind, "payload": dict(payload)})

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "events": list(self.events),
            "artifacts": dict(self.artifacts),
            "metrics": dict(self.metrics),
            "notes": self.notes,
        }


# ----------------------------------------------------------------------
# Hypothesis (H) — reflection output
# ----------------------------------------------------------------------


@dataclass
class HypothesisTarget:
    """One variable the Reflect operator wants to explore."""

    type: EntityType
    name: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type.value, "name": self.name, "reason": self.reason}


@dataclass
class Hypothesis:
    """Reflection output: targets + rationale (paper Def. 3.6).

    Sent into Select (σ) to resolve a concrete, prioritised edit set.
    """

    targets: list[HypothesisTarget] = field(default_factory=list)
    rationale: str = ""
    confidence: float = 0.5  # 0..1 — LLM-provided if available

    def to_dict(self) -> dict[str, Any]:
        return {
            "targets": [t.to_dict() for t in self.targets],
            "rationale": self.rationale,
            "confidence": self.confidence,
        }


# ----------------------------------------------------------------------
# Modification (D) — concrete edits Improve (ι) proposes
# ----------------------------------------------------------------------


@dataclass
class VariableEdit:
    """One concrete edit: full replacement payload for the variable."""

    type: EntityType
    name: str
    payload: dict[str, Any] = field(default_factory=dict)
    rationale: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type.value,
            "name": self.name,
            "payload": dict(self.payload),
            "rationale": self.rationale,
        }


@dataclass
class Modification:
    """Collection of variable edits ready to try (paper Def. 3.7)."""

    edits: list[VariableEdit] = field(default_factory=list)
    summary: str = ""

    def apply_to(self, variables: VariableSet) -> VariableSet:
        """Produce a new VariableSet with edits applied (non-destructive)."""
        updated: list[EvolvableVariable] = []
        by_handle = {(e.type, e.name): e for e in self.edits}
        for v in variables.variables:
            edit = by_handle.get((v.type, v.name))
            if edit is None:
                updated.append(v)
            else:
                updated.append(v.with_payload(edit.payload))
        return VariableSet(variables=updated, artifacts=dict(variables.artifacts))

    def to_dict(self) -> dict[str, Any]:
        return {
            "edits": [e.to_dict() for e in self.edits],
            "summary": self.summary,
        }


# ----------------------------------------------------------------------
# Objective (G) — task & rubric
# ----------------------------------------------------------------------


@dataclass
class Objective:
    """Task description + rubric used by Evaluate (paper Def. 3.8)."""

    task: str
    metrics: list[str] = field(default_factory=list)  # named scalar scores
    rubric: str = ""  # freeform, used by LLM judge
    higher_is_better: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "metrics": list(self.metrics),
            "rubric": self.rubric,
            "higher_is_better": self.higher_is_better,
        }


# ----------------------------------------------------------------------
# Evaluation (S) — scored outcome
# ----------------------------------------------------------------------


@dataclass
class Evaluation:
    """Score plus component breakdown + judge note (paper Def. 3.9).

    ``score`` is the primary scalar used by Commit (κ). The ``components``
    dict stores per-metric breakdowns for debugging / later statistical
    comparison.
    """

    score: float = 0.0
    components: dict[str, float] = field(default_factory=dict)
    judgement: str = ""
    passed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "components": dict(self.components),
            "judgement": self.judgement,
            "passed": self.passed,
        }


__all__ = [
    "Trace",
    "HypothesisTarget",
    "Hypothesis",
    "VariableEdit",
    "Modification",
    "Objective",
    "Evaluation",
]
