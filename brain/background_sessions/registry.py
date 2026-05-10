"""Engine adapter registry for background sessions.

A thread-safe map of engine name → adapter factory that allows third-party
engines to be plugged in at runtime without touching core dispatch logic.
"""

from __future__ import annotations

import threading
from typing import Callable

from .bridges import ClaudeSessionAdapter, CodexSessionAdapter, ExternalBridgeAdapter


AdapterFactory = Callable[[], ExternalBridgeAdapter]


class SessionEngineRegistry:
    """Thread-safe registry mapping engine names to adapter factories.

    Allows engines to be registered at import time or at runtime, and
    looked up without holding the lock during the actual adapter construction.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._factories: dict[str, AdapterFactory] = {}

    def register(self, name: str, factory: AdapterFactory) -> None:
        """Register an engine by name. Replaces any prior registration."""
        with self._lock:
            self._factories[name] = factory

    def unregister(self, name: str) -> None:
        """Remove a registered engine. No-op if not present."""
        with self._lock:
            self._factories.pop(name, None)

    def build(self, name: str) -> ExternalBridgeAdapter:
        """Instantiate an adapter for the given engine name.

        Raises ValueError for unknown engines.
        """
        with self._lock:
            factory = self._factories.get(name)
        if factory is None:
            known = self.names()
            raise ValueError(f"Unknown session engine: {name!r}. Registered engines: {known}")
        return factory()

    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._factories

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._factories)


def _build_default_registry() -> SessionEngineRegistry:
    registry = SessionEngineRegistry()
    registry.register("claude", ClaudeSessionAdapter)
    registry.register("codex", CodexSessionAdapter)
    return registry


_registry: SessionEngineRegistry | None = None
_registry_lock = threading.Lock()


def get_engine_registry() -> SessionEngineRegistry:
    """Return the process-global engine registry, initialising defaults on first call."""
    global _registry
    with _registry_lock:
        if _registry is None:
            _registry = _build_default_registry()
        return _registry
