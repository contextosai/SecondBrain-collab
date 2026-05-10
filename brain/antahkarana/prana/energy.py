"""Prana — energy cost estimation for impulses."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class Vayu(str, Enum):
    """The five vital winds governing functional energy (Vedic)."""

    PRANA = "prana"  # Intake / perception
    SAMANA = "samana"  # Digestion / assimilation / reasoning
    UDANA = "udana"  # Expression / action
    VYANA = "vyana"  # Circulation / routing / background
    APANA = "apana"  # Elimination / pruning


# Map impulse kinds to specific Vayus
_VAYU_TABLE: dict[str, Vayu] = {
    "percept": Vayu.PRANA,
    "attended": Vayu.PRANA,
    "reason": Vayu.SAMANA,
    "align": Vayu.SAMANA,
    "enrich": Vayu.SAMANA,
    "deliberate": Vayu.SAMANA,
    "refine_attention": Vayu.SAMANA,
    "action_proposal": Vayu.UDANA,
    "execute": Vayu.UDANA,
    "consolidate": Vayu.VYANA,
    "recall": Vayu.VYANA,
    "reflect": Vayu.VYANA,
    "energy_check": Vayu.VYANA,
    "focus_gate": Vayu.VYANA,
    "feedback": Vayu.SAMANA,
    "purify": Vayu.APANA,
}

# Cost table by impulse kind — higher = more energy consumed
_COST_TABLE: dict[str, float] = {
    "percept": 1.0,
    "attended": 1.5,
    "reason": 3.0,
    "action_proposal": 2.0,
    "execute": 4.0,
    "consolidate": 2.0,
    "recall": 1.5,
    "reflect": 1.0,
    "enrich": 1.0,
    "align": 1.0,
    "energy_check": 0.5,
    "focus_gate": 0.5,
    "deliberate": 3.5,
    "refine_attention": 2.0,
    "feedback": 1.0,
}

# Payload size scaling factor: energy cost increases with payload size
_SIZE_SCALE_THRESHOLD = 500  # chars — below this, no extra cost
_SIZE_SCALE_FACTOR = 0.001  # extra cost per char above threshold


@dataclass
class EnergyCost:
    """Estimated energy cost for an impulse."""

    base_cost: float
    size_penalty: float
    total: float
    vayu: Vayu


class EnergyEstimator:
    """Estimate energy cost of an impulse based on kind and payload size."""

    def __init__(self, cost_table: dict[str, float] | None = None) -> None:
        self._cost_table = cost_table or dict(_COST_TABLE)

    def estimate(self, kind: str, payload: dict[str, Any] | None = None) -> EnergyCost:
        base = self._cost_table.get(kind, 2.0)
        vayu = _VAYU_TABLE.get(kind, Vayu.VYANA)
        size_penalty = 0.0
        if payload:
            payload_str = str(payload)
            excess = max(0, len(payload_str) - _SIZE_SCALE_THRESHOLD)
            size_penalty = round(excess * _SIZE_SCALE_FACTOR, 4)
        total = round(base + size_penalty, 4)
        return EnergyCost(base_cost=base, size_penalty=size_penalty, total=total, vayu=vayu)
