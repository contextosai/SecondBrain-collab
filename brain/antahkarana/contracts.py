"""Antahkarana Stack — core data contracts.

Impulse: a signal flowing between layers (Vedic: vritti).
Impression: a residue left by processing (Vedic: samskara).
LayerID: the twelve cognitive layers.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol


class Vritti(str, Enum):
    """The five mental modifications (Patanjali / Vedic)."""

    PRAMANA = "pramana"  # Right knowledge / factual
    VIPARYAYA = "viparyaya"  # Misconception / contradiction
    VIKALPA = "vikalpa"  # Imagination / hypothesis
    NIDRA = "nidra"  # Sleep / passive
    SMRITI = "smriti"  # Memory / recall


class Guna(str, Enum):
    """The three constituents of Prakriti (Patanjali / Vedic)."""

    SATTVA = "sattva"  # Purity, knowledge, balance
    RAJAS = "rajas"  # Activity, passion, restlessness
    TAMAS = "tamas"  # Inertia, ignorance, darkness


class LayerID(str, Enum):
    """The twelve layers of the Antahkarana Stack."""

    INDRIYA = "indriya"  # perception
    MANAS = "manas"  # attention + routing
    BUDDHI = "buddhi"  # reasoning + judgment
    CHITTA = "chitta"  # memory substrate
    AHAMKARA = "ahamkara"  # identity / self-model
    PRANA = "prana"  # runtime energy
    ATMAN = "atman"  # witness / meta-cognition
    SANKALPA = "sankalpa"  # intention + goals
    KARMA = "karma"  # action + learning
    VIVEKA = "viveka"  # ethics + guardrails
    DHYANA = "dhyana"  # focus mode
    SABHA = "sabha"  # multi-agent consensus
    BHAVA_MONITOR = "bhava_monitor"  # functional state / pressure monitoring


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Impulse:
    """A signal flowing between layers (Vedic: vritti)."""

    source: LayerID
    target: LayerID
    kind: str  # "percept", "salience", "judgment", "recall", …
    payload: dict[str, Any]
    trace_id: str
    impulse_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    timestamp: datetime = field(default_factory=_utcnow)
    priority: float = 0.5  # 0=background, 1=urgent
    ttl_ms: int = 30_000
    vritti: Vritti | None = None
    guna: Guna = Guna.RAJAS  # Default to active state

    def to_dict(self) -> dict[str, Any]:
        return {
            "impulse_id": self.impulse_id,
            "source": self.source.value,
            "target": self.target.value,
            "kind": self.kind,
            "payload": self.payload,
            "trace_id": self.trace_id,
            "priority": self.priority,
            "ttl_ms": self.ttl_ms,
            "timestamp": self.timestamp.isoformat(),
            "vritti": self.vritti.value if self.vritti else None,
            "guna": self.guna.value,
        }


@dataclass
class Impression:
    """A residue left by processing (Vedic: samskara)."""

    impulse_id: str
    layer: LayerID
    outcome: str  # "accepted", "rejected", "deferred", "transformed"
    residue: dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.5
    impression_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    created_at: datetime = field(default_factory=_utcnow)

    def to_dict(self) -> dict[str, Any]:
        return {
            "impression_id": self.impression_id,
            "impulse_id": self.impulse_id,
            "layer": self.layer.value,
            "outcome": self.outcome,
            "residue": self.residue,
            "confidence": self.confidence,
            "created_at": self.created_at.isoformat(),
        }


class LayerHandler(Protocol):
    """Protocol that every Antahkarana layer must implement."""

    layer_id: LayerID

    def handle(self, impulse: Impulse, ctx: Any) -> Impression:
        """Process an impulse and return an impression."""
        ...

    def health(self) -> dict[str, Any]:
        """Return health/status information for this layer."""
        ...
