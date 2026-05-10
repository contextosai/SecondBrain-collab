"""Tool adapter — projects kernel :class:`ToolRegistry` entries as RSPL tools.

The kernel already owns the *execution* surface (ToolPolicy, ToolExecutor,
hooks). AGP owns *governance*: version lineage for every spec mutation and
contract generation for the type. The live callable stays in the kernel;
the RSPL record carries the spec metadata and schema.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from ..entity import EntityType, ResourceEntity, ResourceRecord
from ..manager import ContextManager
from ..version import VersionManager

log = logging.getLogger(__name__)


class ToolResourcePhi:
    """Callable wrapper exposing a kernel tool as ``phi(args) → result``."""

    def __init__(self, kernel_registry: Any, tool_id: str) -> None:
        self._registry = kernel_registry
        self._tool_id = tool_id

    def __call__(self, **kwargs: Any) -> Any:
        fn = self._registry.get_callable(self._tool_id)
        if fn is None:
            raise LookupError(f"no callable for tool {self._tool_id}")
        return fn(**kwargs)


class ToolAdapter(ContextManager):
    """Bind the kernel's default ToolRegistry into RSPL."""

    type = EntityType.TOOL

    def __init__(
        self,
        version_manager: VersionManager,
        *,
        registry_factory: Callable[[], Any] | None = None,
    ) -> None:
        super().__init__(version_manager)
        self._registry_factory = registry_factory or _default_tool_registry
        self._registry: Any | None = None
        self._seeded = False

    # ------------------------------------------------------------------
    # Seeding
    # ------------------------------------------------------------------

    def _ensure_registry(self) -> Any:
        if self._registry is None:
            self._registry = self._registry_factory()
        return self._registry

    def _seed_once(self) -> None:
        if self._seeded:
            return
        self._seeded = True
        registry = self._ensure_registry()
        try:
            specs = registry.list_all()
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("agp tool adapter: list_all() failed: %s", exc)
            return
        for spec in specs:
            existing = self._vm.latest(self.type, spec.tool_id)
            if existing is not None:
                continue
            record = ResourceRecord(
                entity=ResourceEntity(
                    type=EntityType.TOOL,
                    name=spec.tool_id,
                    description=spec.description or "",
                    trainable=True,
                    metadata={
                        "safety_class": spec.safety_class.value,
                        "idempotent": spec.idempotent,
                        "allowlisted_agents": list(spec.allowlisted_agents),
                    },
                ),
                version="v1.0.0",
                impl_descriptor=f"kernel_tool:{spec.tool_id}",
                init_params={"requires_env": list(spec.requires_env)},
                exported_schemas={
                    "name": spec.name,
                    "description": spec.description,
                    "args": [arg.model_dump() for arg in spec.args_schema],
                    "returns": spec.returns_schema.model_dump(),
                },
            )
            self._vm.commit(record)

    # ------------------------------------------------------------------
    # ContextManager overrides
    # ------------------------------------------------------------------

    def list(self) -> list[str]:  # noqa: A003
        self._seed_once()
        return super().list()

    def _materialise(self, record: ResourceRecord) -> Any:
        return ToolResourcePhi(self._ensure_registry(), record.name)

    def _extract_variables(self, record: ResourceRecord) -> dict[str, Any]:
        schemas = record.exported_schemas
        return {
            "description": schemas.get("description", ""),
            "args": list(schemas.get("args", []) or []),
        }

    def _apply_variables(
        self,
        current: ResourceRecord,
        variables: dict[str, Any],
    ) -> ResourceRecord:
        merged = dict(current.exported_schemas)
        if "description" in variables:
            merged["description"] = str(variables["description"])
        if "args" in variables:
            merged["args"] = list(variables["args"] or [])
        return ResourceRecord(
            entity=current.entity,
            version=current.version,
            impl_descriptor=current.impl_descriptor,
            init_params=dict(current.init_params),
            exported_schemas=merged,
            parent_version=current.version,
            tags=[*current.tags, "sepl_variable_update"],
        )


# ----------------------------------------------------------------------
# Factory
# ----------------------------------------------------------------------


def _default_tool_registry() -> Any:
    """Return the kernel's shared ToolRegistry."""
    try:
        from brain.kernel import get_default_registry

        return get_default_registry()
    except Exception as exc:  # pragma: no cover - test fallback
        log.debug("agp tool adapter: using empty registry (%s)", exc)

        class _NullRegistry:
            def list_all(self):  # noqa: D401
                return []

            def get_callable(self, _tool_id: str):  # noqa: D401
                return None

        return _NullRegistry()


__all__ = ["ToolAdapter", "ToolResourcePhi"]
