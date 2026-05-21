"""Witness/Sakshi audit layer.

The package name and class names keep the historical Atman identifiers for
compatibility. User-facing surfaces should describe this as witness-style audit
reflection, not machine consciousness.
"""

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
