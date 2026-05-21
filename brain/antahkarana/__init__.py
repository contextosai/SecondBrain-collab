"""Antahkarana Stack — Vedic-inspired runtime responsibilities for SecondBrain.

This package is intentionally public but still experimental. It is better
treated as a research/runtime surface than a stability-guaranteed API.

The stack coordinates stable implementation identifiers. Operator-facing
terminology should use the display metadata in ``brain.antahkarana.contracts``
so the traditional four-faculty inspiration stays distinct from modern runtime
extensions.

    Indriya   -> source intake and provenance
    Manas     -> attention routing and salience scoring
    Buddhi    -> reasoning, judgment, and planning
    Chitta    -> memory consolidation and recall
    Ahamkara  -> identity, role, and constraint frame
    Prana     -> runtime energy, scheduling, and budget
    Atman     -> compatibility id for Witness/Sakshi audit reflection
    Sankalpa  -> intention and goal registry
    Karma     -> action-outcome learning ledger
    Viveka    -> policy and guardrail gate
    Dhyana    -> compatibility id for Dharana/Dhyana focus control
    Sabha     -> multi-agent consensus and deliberation

Data flows as Impulses between layers and leaves Impressions (residues).
The canonical loop is: Prana -> Indriya -> Dharana/Dhyana -> Manas ->
Ahamkara/Sankalpa -> Buddhi -> Viveka -> Sabha -> Karma -> Chitta ->
Witness/Sakshi, with Bhava Monitor as the pressure sidecar.
"""

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import (
    Impression,
    Impulse,
    LayerHandler,
    LayerID,
    layer_display_name,
    layer_metadata,
    layer_runtime_responsibility,
    layer_source_status,
    normalize_layer_identifier,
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
    "layer_display_name",
    "layer_metadata",
    "layer_runtime_responsibility",
    "layer_source_status",
    "load_antahkarana_tuning",
    "normalize_layer_identifier",
]
