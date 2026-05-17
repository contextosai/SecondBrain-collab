"""Agent identity scope vocabulary and narrowing helpers."""

from __future__ import annotations

from collections.abc import Iterable
from enum import Enum


class Scope(str, Enum):
    """Initial SecondBrain scope vocabulary for agent claims."""

    TOOLS_READ = "tools:read"
    TOOLS_WRITE = "tools:write"
    TOOLS_NETWORK = "tools:network"
    TOOLS_DESTRUCTIVE = "tools:destructive"
    AGENT_SPAWN = "agent:spawn"
    A2A_SEND = "a2a:send"
    MCP_CALL = "mcp:call"
    MEMORY_READ = "memory:read"
    MEMORY_WRITE = "memory:write"
    WEB_SEARCH = "web:search"
    WEB_FETCH = "web:fetch"
    DECISION_RECORD = "decision:record"
    APPROVAL_REQUEST = "approval:request"


def permission_scope(permission: Scope | str) -> str:
    """Convert a ToolSpec permission string into an identity scope."""

    value = permission.value if isinstance(permission, Scope) else str(permission)
    value = value.strip()
    if not value:
        raise ValueError("Permission values cannot be empty.")
    if ":" in value:
        return value
    return f"permission:{value}"


def normalize_scopes(scopes: Iterable[Scope | str] | None) -> tuple[str, ...]:
    """Return sorted, deduplicated scope strings."""

    normalized: set[str] = set()
    for scope in scopes or ():
        value = scope.value if isinstance(scope, Scope) else str(scope)
        value = value.strip()
        if not value:
            raise ValueError("Scope values cannot be empty.")
        if ":" not in value:
            raise ValueError(f"Scope must use '<domain>:<action>' format: {value!r}")
        normalized.add(value)
    return tuple(sorted(normalized))


def has_required_scopes(
    granted_scopes: Iterable[Scope | str],
    required_scopes: Iterable[Scope | str],
) -> bool:
    """Return true when every required scope is present."""

    granted = set(normalize_scopes(granted_scopes))
    required = set(normalize_scopes(required_scopes))
    return required.issubset(granted)


def missing_scopes(
    granted_scopes: Iterable[Scope | str],
    required_scopes: Iterable[Scope | str],
) -> tuple[str, ...]:
    """Return required scopes that are not currently granted."""

    granted = set(normalize_scopes(granted_scopes))
    required = set(normalize_scopes(required_scopes))
    return tuple(sorted(required - granted))


def narrow_scopes(
    parent_scopes: Iterable[Scope | str],
    requested_scopes: Iterable[Scope | str],
    ceiling_scopes: Iterable[Scope | str] | None = None,
) -> tuple[str, ...]:
    """Intersect requested scopes with parent grants and an optional ceiling."""

    allowed = set(normalize_scopes(parent_scopes))
    requested = set(normalize_scopes(requested_scopes))
    narrowed = allowed & requested
    if ceiling_scopes is not None:
        narrowed &= set(normalize_scopes(ceiling_scopes))
    return tuple(sorted(narrowed))
