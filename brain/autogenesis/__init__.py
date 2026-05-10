"""Autogenesis Protocol (AGP) for SecondBrain.

A two-layer self-evolution protocol that decouples *what evolves* from
*how evolution occurs* (Zhang, 2026 — arXiv:2604.15034).

Layers
------
* **RSPL** — Resource Substrate Protocol Layer. Models prompts, tools,
  memory, agents and environments as protocol-registered resources with
  explicit state, lifecycle and version lineage.
* **SEPL** — Self-Evolution Protocol Layer. Specifies the closed-loop
  operator algebra (Reflect / Select / Improve / Evaluate / Commit) that
  drives safe, auditable state transitions.

SecondBrain's existing Antahkarana AutoTune becomes one concrete SEPL
optimizer bound to the salience-weights resource; the same loop can now
target prompts, tools and other resources uniformly.
"""

from __future__ import annotations

from .rspl.entity import EntityType, ResourceEntity, ResourceRecord
from .rspl.registry import ResourceRegistry, get_default_registry
from .rspl.version import VersionManager
from .sepl.loop import EvolutionaryLoop, EvolutionReport
from .sepl.spaces import (
    Evaluation,
    Hypothesis,
    Modification,
    Objective,
    Trace,
)
from .sepl.variables import EvolvableVariable, VariableLifting

__all__ = [
    "EntityType",
    "ResourceEntity",
    "ResourceRecord",
    "ResourceRegistry",
    "get_default_registry",
    "VersionManager",
    "EvolvableVariable",
    "VariableLifting",
    "Trace",
    "Hypothesis",
    "Modification",
    "Objective",
    "Evaluation",
    "EvolutionaryLoop",
    "EvolutionReport",
]
