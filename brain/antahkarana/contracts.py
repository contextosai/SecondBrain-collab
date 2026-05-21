"""Antahkarana Stack — core data contracts.

Impulse: a signal flowing between runtime responsibilities.
Impression: a residue left by processing.
LayerID: stable wire identifiers for the runtime responsibility map.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol


class Vritti(str, Enum):
    """Vedic-inspired signal classification for an impulse."""

    PRAMANA = "pramana"  # Right knowledge / factual
    VIPARYAYA = "viparyaya"  # Misconception / contradiction
    VIKALPA = "vikalpa"  # Imagination / hypothesis
    NIDRA = "nidra"  # Sleep / passive
    SMRITI = "smriti"  # Memory / recall


class Guna(str, Enum):
    """Vedic-inspired functional-state quality for an impulse."""

    SATTVA = "sattva"  # Purity, knowledge, balance
    RAJAS = "rajas"  # Activity, passion, restlessness
    TAMAS = "tamas"  # Inertia, ignorance, darkness


class LayerID(str, Enum):
    """Stable layer identifiers.

    These values are persisted in SQLite and exposed through SDK/API surfaces,
    so they remain compatibility identifiers. Use ``layer_display_name`` and
    related helpers for operator-facing terminology.
    """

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


_LAYER_DISPLAY_NAMES: dict[str, str] = {
    LayerID.PRANA.value: "Prana",
    LayerID.INDRIYA.value: "Indriya",
    LayerID.DHYANA.value: "Dharana/Dhyana",
    LayerID.MANAS.value: "Manas",
    LayerID.AHAMKARA.value: "Ahamkara",
    LayerID.SANKALPA.value: "Sankalpa",
    LayerID.BUDDHI.value: "Buddhi",
    LayerID.VIVEKA.value: "Viveka",
    LayerID.SABHA.value: "Sabha",
    LayerID.KARMA.value: "Karma",
    LayerID.CHITTA.value: "Chitta",
    LayerID.ATMAN.value: "Witness/Sakshi",
    LayerID.BHAVA_MONITOR.value: "Bhava Monitor",
}

_LAYER_SOURCE_STATUS: dict[str, str] = {
    LayerID.PRANA.value: "engineering_metaphor",
    LayerID.INDRIYA.value: "engineering_metaphor",
    LayerID.DHYANA.value: "focus_discipline",
    LayerID.MANAS.value: "traditional_inner_faculty",
    LayerID.AHAMKARA.value: "traditional_inner_faculty",
    LayerID.SANKALPA.value: "engineering_metaphor",
    LayerID.BUDDHI.value: "traditional_inner_faculty",
    LayerID.VIVEKA.value: "engineering_metaphor",
    LayerID.SABHA.value: "runtime_extension",
    LayerID.KARMA.value: "engineering_metaphor",
    LayerID.CHITTA.value: "traditional_inner_faculty",
    LayerID.ATMAN.value: "witness_style_audit_surface",
    LayerID.BHAVA_MONITOR.value: "operational_sidecar",
}

_LAYER_RUNTIME_RESPONSIBILITIES: dict[str, str] = {
    LayerID.PRANA.value: "Track runtime budget, energy, queue pressure, and admission control.",
    LayerID.INDRIYA.value: "Normalize source intake, perception, payloads, and input provenance.",
    LayerID.DHYANA.value: "Control focus, buffer interrupts, and maintain attention lock.",
    LayerID.MANAS.value: "Assemble working memory, salience, and active context.",
    LayerID.AHAMKARA.value: "Maintain runtime identity, role, ownership, and constraints.",
    LayerID.SANKALPA.value: "Track active intent, goal commitment, and alignment score.",
    LayerID.BUDDHI.value: "Select strategy, calibrate confidence, compare alternatives, and emit decision records.",
    LayerID.VIVEKA.value: "Apply discernment, policy, risk checks, and evidence sufficiency.",
    LayerID.SABHA.value: "Run multi-role deliberation before weak or risky action.",
    LayerID.KARMA.value: "Record action ledger, outcomes, regrets, and lessons.",
    LayerID.CHITTA.value: "Consolidate memory, recall impressions, and control memory promotion.",
    LayerID.ATMAN.value: "Emit witness-style audit reflection, uncertainty, coherence, and quality reports.",
    LayerID.BHAVA_MONITOR.value: "Detect pressure, degraded reasoning conditions, and recovery needs.",
}

_LAYER_ALIASES: dict[str, str] = {
    "dharana": LayerID.DHYANA.value,
    "focus": LayerID.DHYANA.value,
    "witness": LayerID.ATMAN.value,
    "sakshi": LayerID.ATMAN.value,
    "witness_sakshi": LayerID.ATMAN.value,
    "witness/sakshi": LayerID.ATMAN.value,
    "atman_witness": LayerID.ATMAN.value,
    "functional_state": LayerID.BHAVA_MONITOR.value,
    "bhava": LayerID.BHAVA_MONITOR.value,
    "bhava-monitor": LayerID.BHAVA_MONITOR.value,
}


def normalize_layer_identifier(layer_id: str) -> str:
    """Normalize user-facing layer names to stable ``LayerID`` values."""

    normalized = layer_id.strip().lower().replace("-", "_").replace(" ", "_")
    return _LAYER_ALIASES.get(normalized, normalized)


def layer_display_name(layer_id: LayerID | str) -> str:
    """Return the operator-facing display name for a layer."""

    value = (
        layer_id.value if isinstance(layer_id, LayerID) else normalize_layer_identifier(layer_id)
    )
    return _LAYER_DISPLAY_NAMES.get(value, value)


def layer_source_status(layer_id: LayerID | str) -> str:
    """Return the blog-aligned source-status class for a layer."""

    value = (
        layer_id.value if isinstance(layer_id, LayerID) else normalize_layer_identifier(layer_id)
    )
    return _LAYER_SOURCE_STATUS.get(value, "unknown")


def layer_runtime_responsibility(layer_id: LayerID | str) -> str:
    """Return the runtime responsibility represented by a layer."""

    value = (
        layer_id.value if isinstance(layer_id, LayerID) else normalize_layer_identifier(layer_id)
    )
    return _LAYER_RUNTIME_RESPONSIBILITIES.get(value, "")


def layer_metadata(layer_id: LayerID | str) -> dict[str, str]:
    """Return display metadata for SDK, CLI, and trace projections."""

    value = (
        layer_id.value if isinstance(layer_id, LayerID) else normalize_layer_identifier(layer_id)
    )
    return {
        "layer_id": value,
        "display_name": layer_display_name(value),
        "source_status": layer_source_status(value),
        "runtime_responsibility": layer_runtime_responsibility(value),
    }


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Impulse:
    """A signal flowing between runtime responsibilities."""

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
    """A residue left by processing."""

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
