"""Antahkarana Stack — Vedic-inspired cognitive architecture for SecondBrain.

This package is intentionally public but still experimental. It is better
treated as a research/runtime surface than a stability-guaranteed API.

The stack coordinates twelve layers:

    Indriya   → perception / sensory input
    Manas     → attention routing / salience scoring
    Buddhi    → reasoning / judgment / planning
    Chitta    → multi-store memory (episodic, semantic, procedural, preference, value)
    Ahamkara  → identity / self-model / preferences
    Prana     → runtime energy / scheduling / budget
    Atman     → witness / meta-cognition / reflection
    Sankalpa  → intention / goal registry
    Karma     → action-outcome learning ledger
    Viveka    → ethics / guardrails / "should I?" gate
    Dhyana    → focus mode / deep work sessions
    Sabha     → multi-agent consensus / deliberation

Data flows as Impulses between layers and leaves Impressions (residues).
The canonical loop is: Prana → Indriya → Dhyana → Manas → Ahamkara → Sankalpa → Buddhi → Viveka → Sabha → Karma → Chitta → Atman.
"""  # noqa: E501

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import (
    Impression,
    Impulse,
    LayerHandler,
    LayerID,
)
from brain.antahkarana.decision_bridge import AntahkaranaDecisionBridge
from brain.antahkarana.functional_state import BhavaMonitor
from brain.antahkarana.stack import AntahkaranaStack
from brain.antahkarana.tuning import apply_antahkarana_tuning, load_antahkarana_tuning

__all__ = [
    "AntahkaranaConfig",
    "AntahkaranaDecisionBridge",
    "AntahkaranaStack",
    "BhavaMonitor",
    "Impulse",
    "Impression",
    "LayerHandler",
    "LayerID",
    "apply_antahkarana_tuning",
    "load_antahkarana_tuning",
]
