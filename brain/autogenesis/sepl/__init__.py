"""Self-Evolution Protocol Layer (SEPL) — Layer 2 of AGP.

Implements the closed-loop operator algebra (Reflect / Select / Improve /
Evaluate / Commit) that drives safe, versioned, auditable evolution of
RSPL resources.
"""

from __future__ import annotations

from .variables import EvolvableVariable, VariableLifting
from .spaces import (
    Evaluation,
    Hypothesis,
    Modification,
    Objective,
    Trace,
)
from .operators import (
    CommitOp,
    EvaluateOp,
    ImproveOp,
    Operator,
    ReflectOp,
    SelectOp,
)
from .loop import EvolutionaryLoop, EvolutionReport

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
