"""Chitta layer — memory data model."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class ChittaMemory:
    """A single memory record in the Chitta multi-store substrate."""

    id: str
    store_type: str  # "episodic", "semantic", "procedural", "preference", "value"
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)
    importance: float = 0.5
    decay_rate: float = 0.01
    last_accessed: datetime | None = None
    access_count: int = 0
    strength: float = 1.0
    source_impulse_id: str | None = None
    consolidated_from: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
