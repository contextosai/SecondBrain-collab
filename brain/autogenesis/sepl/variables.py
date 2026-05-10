"""Evolvable variables (paper §3.2.1, Def. 3.4).

Variable lifting projects heterogeneous RSPL resources onto a uniform
evolvable surface. Each variable carries:

* A **handle** — `(type, name)` pointing back to the RSPL record
* An **editable payload** — the variables dict exposed by ``get_variables``
* A **learnability mask** ``g`` — binary; `g=1` means SEPL may mutate it
* A **reference to the latest version** — so commit operators can diff

The universal set ``V_evo`` is modelled as a plain list here; efficiency
is not a concern at typical SB scale (tens, not millions, of resources).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..rspl.entity import EntityType, ResourceRecord
from ..rspl.registry import ResourceRegistry


@dataclass
class EvolvableVariable:
    """One lifted variable — Eq. (4) in the paper."""

    type: EntityType
    name: str
    version: str
    payload: dict[str, Any] = field(default_factory=dict)
    trainable: bool = True
    source: str = "rspl"  # or "artifact" for execution artefacts (y)

    @property
    def handle(self) -> tuple[str, str]:
        return (self.type.value, self.name)

    @property
    def learnability(self) -> int:
        return 1 if self.trainable else 0

    def with_payload(self, payload: dict[str, Any]) -> "EvolvableVariable":
        return EvolvableVariable(
            type=self.type,
            name=self.name,
            version=self.version,
            payload=dict(payload),
            trainable=self.trainable,
            source=self.source,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type.value,
            "name": self.name,
            "version": self.version,
            "payload": dict(self.payload),
            "trainable": self.trainable,
            "source": self.source,
        }


@dataclass
class VariableSet:
    """Ordered collection of evolvable variables — the state V_evo."""

    variables: list[EvolvableVariable] = field(default_factory=list)
    artifacts: dict[str, Any] = field(default_factory=dict)  # y — outputs/traces

    def add(self, variable: EvolvableVariable) -> None:
        self.variables.append(variable)

    def trainable(self) -> list[EvolvableVariable]:
        return [v for v in self.variables if v.trainable]

    def find(self, type_: EntityType, name: str) -> EvolvableVariable | None:
        for v in self.variables:
            if v.type == type_ and v.name == name:
                return v
        return None

    def __len__(self) -> int:
        return len(self.variables)

    def to_dict(self) -> dict[str, Any]:
        return {
            "variables": [v.to_dict() for v in self.variables],
            "artifacts": dict(self.artifacts),
        }


class VariableLifting:
    """Project RSPL resources into an :class:`VariableSet`.

    Use :meth:`lift` to select which resources participate in a given
    evolution run. Non-trainable resources are included but masked so the
    operators cannot mutate them.
    """

    def __init__(self, registry: ResourceRegistry) -> None:
        self._registry = registry

    def lift(
        self,
        *,
        types: list[EntityType] | None = None,
        names: list[tuple[EntityType, str]] | None = None,
    ) -> VariableSet:
        """Lift all resources of *types*, or just the specific *names* list."""
        lifted: list[EvolvableVariable] = []

        if names:
            for type_, name in names:
                lifted.extend(self._lift_one(type_, name))
        else:
            for type_ in types or self._registry.bound_types():
                for name in self._registry.list_names(type_):
                    lifted.extend(self._lift_one(type_, name))

        return VariableSet(variables=lifted)

    # ------------------------------------------------------------------

    def _lift_one(self, type_: EntityType, name: str) -> list[EvolvableVariable]:
        try:
            manager = self._registry.manager(type_)
            record: ResourceRecord = manager.get_info(name)
        except KeyError:
            return []
        try:
            payload = manager.get_variables(name)
        except Exception:
            payload = {}
        return [
            EvolvableVariable(
                type=type_,
                name=name,
                version=record.version,
                payload=payload,
                trainable=record.trainable,
            )
        ]


__all__ = ["EvolvableVariable", "VariableSet", "VariableLifting"]
