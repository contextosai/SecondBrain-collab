"""Normalized adapter inventory models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AdapterCapability:
    name: str
    description: str = ""
    read_only: bool = True
    produces_artifacts: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "read_only": self.read_only,
            "produces_artifacts": self.produces_artifacts,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class AdapterManifest:
    adapter_id: str
    kind: str
    title: str
    description: str = ""
    transport: str = "local"
    enabled: bool = True
    tags: tuple[str, ...] = ()
    capabilities: tuple[AdapterCapability, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "kind": self.kind,
            "title": self.title,
            "description": self.description,
            "transport": self.transport,
            "enabled": self.enabled,
            "tags": list(self.tags),
            "capabilities": [item.to_dict() for item in self.capabilities],
            "metadata": dict(self.metadata),
        }
