"""ContextManager — the management plane for each RSPL resource type.

Implements the operator set from paper Table 7 (Context Manager & Server):

* Lifecycle & Registration — ``init, build, register, unregister``
* Retrieval & Inspection   — ``get, get_info, list, retrieve, get_state``
* Evolution & Versioning   — ``update, copy, restore, get_variables, set_variables``
* Execution & Contract     — ``run, save_contract, load_contract``
* Serialisation            — ``save_to_json, load_from_json``

Subclasses override hooks to connect RSPL to an existing backing store
(PromptStore, ToolRegistry, MemoryBundle etc.). The base class handles
version lineage via :class:`VersionManager` and is safe to use directly
for synthetic tests.
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Iterable

from .entity import EntityType, ResourceEntity, ResourceRecord
from .version import VersionManager

log = logging.getLogger(__name__)


class ContextManager(ABC):
    """Per-type management plane.

    The adapter for each concrete resource type implements ``_materialise``,
    ``_extract_variables`` and ``_apply_variables`` to integrate with the
    existing backing store; the rest is inherited.
    """

    type: EntityType  # subclasses must set

    def __init__(self, version_manager: VersionManager) -> None:
        if not hasattr(self, "type"):
            raise TypeError(f"{self.__class__.__name__} must set class attribute `type`")
        self._vm = version_manager
        self._materialised: dict[str, Any] = {}  # name → live object

    # ------------------------------------------------------------------
    # Lifecycle & Registration
    # ------------------------------------------------------------------

    def register(self, record: ResourceRecord) -> ResourceRecord:
        """Register a new record. Assigns a version if blank."""
        if record.type != self.type:
            raise ValueError(f"expected type {self.type.value}, got {record.type.value}")
        if not record.version:
            record.version = self._vm.next_version(self.type, record.name, kind="minor")
        return self._vm.commit(record)

    def unregister(self, name: str) -> bool:
        """Mark a resource inactive in the materialised cache.

        We never delete version-history rows — SecondBrain's first principle
        is *never delete user data*.
        """
        return self._materialised.pop(name, None) is not None

    def build(self, name: str, *, version: str | None = None) -> Any:
        """Materialise the resource into a live object. Cached per version."""
        record = self._resolve(name, version)
        key = f"{record.name}@{record.version}"
        live = self._materialised.get(key)
        if live is None:
            live = self._materialise(record)
            self._materialised[key] = live
        return live

    # ------------------------------------------------------------------
    # Retrieval & Inspection
    # ------------------------------------------------------------------

    def get(self, name: str, *, version: str | None = None) -> Any:
        return self.build(name, version=version)

    def get_info(self, name: str, *, version: str | None = None) -> ResourceRecord:
        return self._resolve(name, version)

    def list(self) -> list[str]:  # noqa: A003 — mirrors paper API
        return self._vm.all_names(self.type)

    def retrieve(self, query: str, *, limit: int = 5) -> list[ResourceRecord]:
        """Naive token-overlap semantic search.

        Adapters can override with a proper vector-store-backed implementation.
        This default is intentionally simple so the base class works with
        zero external dependencies.
        """
        tokens = {t.lower() for t in query.split() if t}
        scored: list[tuple[int, ResourceRecord]] = []
        for name in self.list():
            latest = self._vm.latest(self.type, name)
            if latest is None:
                continue
            haystack = f"{latest.name} {latest.entity.description}".lower()
            score = sum(1 for tok in tokens if tok in haystack)
            if score:
                scored.append((score, latest))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [rec for _, rec in scored[:limit]]

    def get_state(self, name: str, *, version: str | None = None) -> dict[str, Any]:
        record = self._resolve(name, version)
        return {
            "name": record.name,
            "version": record.version,
            "trainable": record.trainable,
            "parent_version": record.parent_version,
            "tags": list(record.tags),
            "schemas": dict(record.exported_schemas),
        }

    # ------------------------------------------------------------------
    # Evolution & Versioning
    # ------------------------------------------------------------------

    def update(
        self,
        name: str,
        *,
        impl_descriptor: str | None = None,
        init_params: dict[str, Any] | None = None,
        exported_schemas: dict[str, Any] | None = None,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
        tags: Iterable[str] | None = None,
        bump: str = "minor",
    ) -> ResourceRecord:
        """Commit a new version with the supplied changes applied."""
        current = self._vm.latest(self.type, name)
        if current is None:
            raise KeyError(f"no such resource {self.type.value}/{name}")

        entity = current.entity
        if description is not None or metadata is not None:
            entity = ResourceEntity(
                type=entity.type,
                name=entity.name,
                description=entity.description if description is None else description,
                trainable=entity.trainable,
                metadata={
                    **entity.metadata,
                    **(metadata or {}),
                },
            )

        new_record = ResourceRecord(
            entity=entity,
            version=self._vm.next_version(self.type, name, kind=bump),
            impl_descriptor=(
                impl_descriptor if impl_descriptor is not None else current.impl_descriptor
            ),
            init_params=dict(init_params if init_params is not None else current.init_params),
            exported_schemas=dict(
                exported_schemas if exported_schemas is not None else current.exported_schemas
            ),
            parent_version=current.version,
            tags=list(tags) if tags is not None else list(current.tags),
        )
        self._vm.commit(new_record)
        self._materialised.pop(f"{name}@{current.version}", None)
        return new_record

    def copy(self, name: str, new_name: str) -> ResourceRecord:
        """Duplicate a resource under a new name (new v1.0.0 lineage)."""
        current = self._vm.latest(self.type, name)
        if current is None:
            raise KeyError(f"no such resource {self.type.value}/{name}")
        new_record = ResourceRecord(
            entity=ResourceEntity(
                type=current.type,
                name=new_name,
                description=current.entity.description,
                trainable=current.entity.trainable,
                metadata=dict(current.entity.metadata),
            ),
            version="v1.0.0",
            impl_descriptor=current.impl_descriptor,
            init_params=dict(current.init_params),
            exported_schemas=dict(current.exported_schemas),
            parent_version=None,
            tags=[*current.tags, f"copied_from:{name}@{current.version}"],
        )
        return self._vm.commit(new_record)

    def restore(self, name: str, version: str) -> ResourceRecord:
        record = self._vm.restore(self.type, name, version)
        self._materialised.pop(f"{name}@{record.parent_version}", None)
        return record

    def get_variables(self, name: str, *, version: str | None = None) -> dict[str, Any]:
        """Expose the resource's evolvable variables for SEPL to rewrite."""
        record = self._resolve(name, version)
        return self._extract_variables(record)

    def set_variables(
        self,
        name: str,
        variables: dict[str, Any],
        *,
        bump: str = "minor",
    ) -> ResourceRecord:
        """Apply variable updates and commit a new version."""
        current = self._vm.latest(self.type, name)
        if current is None:
            raise KeyError(f"no such resource {self.type.value}/{name}")
        new_record = self._apply_variables(current, variables)
        new_record.version = self._vm.next_version(self.type, name, kind=bump)
        new_record.parent_version = current.version
        self._vm.commit(new_record)
        self._materialised.pop(f"{name}@{current.version}", None)
        return new_record

    # ------------------------------------------------------------------
    # Execution & Contract
    # ------------------------------------------------------------------

    def run(self, name: str, *args: Any, version: str | None = None, **kwargs: Any) -> Any:
        """Invoke the live resource. Default assumes the built object is callable."""
        live = self.build(name, version=version)
        if not callable(live):
            raise TypeError(
                f"resource {self.type.value}/{name}@{version or 'latest'} is not callable"
            )
        return live(*args, **kwargs)

    def save_contract(self, path: str | Path) -> Path:
        """Write the type-level contract to *path*. Returns the Path written."""
        from .contracts import render_contract

        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_contract(self), encoding="utf-8")
        return target

    def load_contract(self) -> str:
        from .contracts import render_contract

        return render_contract(self)

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def save_to_json(self, path: str | Path) -> Path:
        payload = {
            "type": self.type.value,
            "records": [
                {
                    "name": name,
                    "versions": [rec.to_dict() for rec in self._vm.lineage(self.type, name)],
                }
                for name in self.list()
            ],
        }
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        return target

    def load_from_json(self, path: str | Path) -> int:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if payload.get("type") != self.type.value:
            raise ValueError(f"type mismatch: file={payload.get('type')} manager={self.type.value}")
        count = 0
        for entry in payload.get("records", []):
            for version_payload in entry.get("versions", []):
                self._vm.commit(ResourceRecord.from_dict(version_payload))
                count += 1
        return count

    # ------------------------------------------------------------------
    # Hooks subclasses override
    # ------------------------------------------------------------------

    @abstractmethod
    def _materialise(self, record: ResourceRecord) -> Any:
        """Build a live object from a record. Adapter-specific."""

    def _extract_variables(self, record: ResourceRecord) -> dict[str, Any]:
        """Return the resource's evolvable surface. Defaults to exported_schemas."""
        return dict(record.exported_schemas)

    def _apply_variables(
        self,
        current: ResourceRecord,
        variables: dict[str, Any],
    ) -> ResourceRecord:
        """Fold SEPL-proposed variable updates back into a ResourceRecord."""
        merged_schemas = {**current.exported_schemas, **variables}
        return ResourceRecord(
            entity=current.entity,
            version=current.version,  # overwritten by set_variables
            impl_descriptor=current.impl_descriptor,
            init_params=dict(current.init_params),
            exported_schemas=merged_schemas,
            parent_version=current.version,
            tags=list(current.tags),
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _resolve(self, name: str, version: str | None) -> ResourceRecord:
        record = (
            self._vm.record(self.type, name, version)
            if version is not None
            else self._vm.latest(self.type, name)
        )
        if record is None:
            raise KeyError(
                f"no such record {self.type.value}/{name}" + (f"@{version}" if version else "")
            )
        return record

    @property
    def version_manager(self) -> VersionManager:
        return self._vm


class SimpleContextManager(ContextManager):
    """A concrete manager used for tests and adapter-less resources.

    ``_materialise`` just returns the record itself — useful when the
    "live object" is a plain config dict.
    """

    def __init__(self, type_: EntityType, version_manager: VersionManager) -> None:
        self.type = type_
        super().__init__(version_manager)

    def _materialise(self, record: ResourceRecord) -> Any:
        return record


__all__ = ["ContextManager", "SimpleContextManager"]
