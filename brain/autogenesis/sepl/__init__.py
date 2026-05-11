"""Self-Evolution Protocol Layer (SEPL) — Layer 2 of AGP.

Implements the closed-loop operator algebra (Reflect / Select / Improve /
Evaluate / Commit) that drives safe, versioned, auditable evolution of
RSPL resources.
"""

from __future__ import annotations

from .loop import EvolutionaryLoop, EvolutionReport
from .operators import (
    CommitOp,
    EvaluateOp,
    ImproveOp,
    Operator,
    ReflectOp,
    SelectOp,
)
from .spaces import (
    Evaluation,
    Hypothesis,
    Modification,
    Objective,
    Trace,
)
from .variables import EvolvableVariable, VariableLifting

__all__ = [
    "EvolvableVariable",
    "VariableLifting",
    "Trace",
    "Hypothesis",
    "Modification",
    "Objective",
    "Evaluation",
    "Operator",
    "ReflectOp",
    "SelectOp",
    "ImproveOp",
    "EvaluateOp",
    "CommitOp",
    "EvolutionaryLoop",
    "EvolutionReport",
]
