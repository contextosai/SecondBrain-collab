"""Global ResourceRegistry — routes per-type ContextManagers.

Equivalent to the registry in paper Def. 3.3 (R = ∪_τ R_τ). One
`VersionManager` backs all types, so lineage for every resource lives in
the same SQLite file (simpler ops, one place to audit).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterable

from brain.config import get_settings

from .entity import EntityType, ResourceRecord
from .manager import ContextManager, SimpleContextManager
from .version import VersionManager

log = logging.getLogger(__name__)


class ResourceRegistry:
    """Global registry binding each EntityType to a ContextManager."""

    def __init__(self, db_path: str | Path) -> None:
        self._vm = VersionManager(db_path)
        self._managers: dict[EntityType, ContextManager] = {}

    # ------------------------------------------------------------------
    # Manager registration
    # ------------------------------------------------------------------

    def bind(self, manager: ContextManager) -> None:
        """Bind a ContextManager for its declared type. Overwrites any prior binding."""
        self._managers[manager.type] = manager

    def manager(self, type_: EntityType) -> ContextManager:
        """Return the bound manager. Auto-creates a SimpleContextManager if none."""
        if type_ not in self._managers:
            self._managers[type_] = SimpleContextManager(type_, self._vm)
        return self._managers[type_]

    def bound_types(self) -> list[EntityType]:
        return list(self._managers.keys())

    # ------------------------------------------------------------------
    # Delegation helpers (server interface, paper §3.1.3)
    # ------------------------------------------------------------------

    def get(self, type_: EntityType, name: str, *, version: str | None = None):
        return self.manager(type_).get(name, version=version)

    def get_info(
        self,
        type_: EntityType,
        name: str,
        *,
        version: str | None = None,
    ) -> ResourceRecord:
        return self.manager(type_).get_info(name, version=version)

    def list_names(self, type_: EntityType) -> list[str]:
        return self.manager(type_).list()

    def list_all(self) -> list[ResourceRecord]:
        out: list[ResourceRecord] = []
        for type_ in list(self._managers.keys()) or list(EntityType):
            mgr = self.manager(type_)
            for name in mgr.list():
                latest = self._vm.latest(type_, name)
                if latest is not None:
                    out.append(latest)
        return out

    def register(self, record: ResourceRecord) -> ResourceRecord:
        return self.manager(record.type).register(record)

    def update(self, type_: EntityType, name: str, **kwargs) -> ResourceRecord:
        return self.manager(type_).update(name, **kwargs)

    def restore(self, type_: EntityType, name: str, version: str) -> ResourceRecord:
        return self.manager(type_).restore(name, version)

    def lineage(self, type_: EntityType, name: str) -> list[ResourceRecord]:
        return self._vm.lineage(type_, name)

    # ------------------------------------------------------------------
    # Bulk ops
    # ------------------------------------------------------------------

    def init(self, auto_bind: Iterable[EntityType] | None = None) -> None:
        """Auto-create SimpleContextManagers for requested types.

        Adapter-based managers (Prompt, Tool) are expected to be bound
        explicitly by the caller — this just fills in the boilerplate types.
        """
        for type_ in auto_bind or []:
            if type_ not in self._managers:
                self._managers[type_] = SimpleContextManager(type_, self._vm)

    @property
    def version_manager(self) -> VersionManager:
        return self._vm


# ----------------------------------------------------------------------
# Default registry
# ----------------------------------------------------------------------


_DEFAULT_REGISTRY: ResourceRegistry | None = None


def get_default_registry() -> ResourceRegistry:
    """Return the process-wide default registry, lazily constructed.

    Persists to ``settings.paths.db_path`` so lineage survives across runs.
    """
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        settings = get_settings()
        db_path = settings.paths.db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        _DEFAULT_REGISTRY = ResourceRegistry(db_path)
        _bind_builtin_adapters(_DEFAULT_REGISTRY)
    return _DEFAULT_REGISTRY


def _bind_builtin_adapters(registry: ResourceRegistry) -> None:
    """Bind prompt + tool adapters to the shared registry on first use.

    Failures are logged but non-fatal — callers that only need the
    registry skeleton should still get a usable object.
    """
    try:
        from .adapters.prompt_adapter import PromptAdapter

        registry.bind(PromptAdapter(registry.version_manager))
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("agp: failed to bind PromptAdapter: %s", exc)

    try:
        from .adapters.tool_adapter import ToolAdapter

        registry.bind(ToolAdapter(registry.version_manager))
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("agp: failed to bind ToolAdapter: %s", exc)


__all__ = ["ResourceRegistry", "get_default_registry"]
