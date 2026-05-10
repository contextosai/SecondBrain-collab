"""Atman layer — witness / meta-cognition."""

from brain.antahkarana.atman.narrative import (
    AtmanNarrator,
    SelfNarrative,
    compute_narrative_boost,
)
from brain.antahkarana.atman.witness import AtmanReport, AtmanWitness

__all__ = [
    "AtmanWitness",
    "AtmanReport",
    "AtmanNarrator",
    "SelfNarrative",
    "compute_narrative_boost",
]
