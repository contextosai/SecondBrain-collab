"""Typed resource entities and registration records — RSPL definitions 3.1–3.3.

Equation (1): e_{τ,i} = (n, d, ϕ, g, m)
Equation (2): c_{τ,i} = (e_{τ,i}, v, η, θ, F)

* **n**  — unique resource name
* **d**  — human-readable description
* **ϕ**  — input→output mapping (not stored; resolved by adapter at run time)
* **g**  — trainable marker (0/1)
* **m**  — metadata dictionary

* **v**  — version string (auto-incremented semver by the VersionManager)
* **η**  — implementation descriptor (import path, source, ref)
* **θ**  — instantiation parameters
* **F**  — exported schemas (function-calling, prompt text, argument schema)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class EntityType(str, Enum):
    """Five canonical RSPL entity types (paper §3.1.1)."""

    PROMPT = "prompt"
    AGENT = "agent"
    TOOL = "tool"
    ENV = "env"
    MEM = "mem"


@dataclass(frozen=True)
class ResourceEntity:
    """Immutable resource entity tuple — RSPL Def. 3.1 / C.1.

    Frozen so callers cannot mutate registered entities in place; evolution
    always produces a *new* entity via VersionManager.
    """

    type: EntityType
    name: str
    description: str = ""
    trainable: bool = True  # g_v in the paper
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:  # pragma: no cover - defensive
        if not self.name or not isinstance(self.name, str):
            raise ValueError("ResourceEntity.name must be a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type.value,
            "name": self.name,
            "description": self.description,
            "trainable": self.trainable,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ResourceEntity":
        return cls(
            type=EntityType(payload["type"]),
            name=str(payload["name"]),
            description=str(payload.get("description", "")),
            trainable=bool(payload.get("trainable", True)),
            metadata=dict(payload.get("metadata", {})),
        )


@dataclass
class ResourceRecord:
    """Full registration record — RSPL Def. 3.2 / C.2.

    Stored in the ResourceRegistry and persisted to `agp_resource_records`.
    One record per (name, version) pair.
    """

    entity: ResourceEntity
    version: str  # v_{τ,i} — semantic version
    impl_descriptor: str  # η_{τ,i} — import path / source / ref
    init_params: dict[str, Any] = field(default_factory=dict)  # θ_{τ,i}
    exported_schemas: dict[str, Any] = field(default_factory=dict)  # F_{τ,i}
    parent_version: str | None = None  # lineage pointer
    created_at: float = 0.0
    tags: list[str] = field(default_factory=list)

    # Convenience accessors --------------------------------------------------

    @property
    def name(self) -> str:
        return self.entity.name

    @property
    def type(self) -> EntityType:
        return self.entity.type

    @property
    def trainable(self) -> bool:
        return self.entity.trainable

    # Serialisation ----------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity": self.entity.to_dict(),
            "version": self.version,
            "impl_descriptor": self.impl_descriptor,
            "init_params": dict(self.init_params),
            "exported_schemas": dict(self.exported_schemas),
            "parent_version": self.parent_version,
            "created_at": self.created_at,
            "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ResourceRecord":
        return cls(
            entity=ResourceEntity.from_dict(payload["entity"]),
            version=str(payload["version"]),
            impl_descriptor=str(payload.get("impl_descriptor", "")),
            init_params=dict(payload.get("init_params", {})),
            exported_schemas=dict(payload.get("exported_schemas", {})),
            parent_version=payload.get("parent_version"),
            created_at=float(payload.get("created_at", 0.0)),
            tags=list(payload.get("tags", [])),
        )
