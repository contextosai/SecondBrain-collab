"""Context graph models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class GraphNode:
    node_id: str
    node_type: str
    name: str
    source_path: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class GraphEdge:
    edge_id: str
    from_node_id: str
    to_node_id: str
    edge_type: str
    evidence_path: str | None = None
    evidence_line: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
