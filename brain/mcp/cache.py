"""Lightweight in-process caches for MCP discovery and runtime state."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from .models import DiscoveryResult, ServerRuntimeState

_DISCOVERY_CACHE: dict[str, DiscoveryResult] = {}
_RUNTIME_STATE: dict[str, ServerRuntimeState] = {}


def get_discovery(cache_key: str) -> DiscoveryResult | None:
    cached = _DISCOVERY_CACHE.get(cache_key)
    if cached is None:
        return None
    return DiscoveryResult(
        server_id=cached.server_id,
        capabilities=cached.capabilities,
        errors=cached.errors,
        cached=True,
    )


def set_discovery(cache_key: str, result: DiscoveryResult) -> None:
    _DISCOVERY_CACHE[cache_key] = DiscoveryResult(
        server_id=result.server_id,
        capabilities=result.capabilities,
        errors=result.errors,
        cached=False,
    )


def reset_cache() -> None:
    _DISCOVERY_CACHE.clear()
    _RUNTIME_STATE.clear()


def get_runtime_state(server_id: str) -> ServerRuntimeState:
    return _RUNTIME_STATE.get(server_id, ServerRuntimeState(server_id=server_id))


def update_runtime_state(server_id: str, **changes: Any) -> ServerRuntimeState:
    current = get_runtime_state(server_id)
    updated = replace(current, **changes)
    _RUNTIME_STATE[server_id] = updated
    return updated
