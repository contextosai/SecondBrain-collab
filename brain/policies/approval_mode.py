"""Approval-level aliases layered on top of legacy permission modes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .engine import PermissionMode


class ApprovalMode(str, Enum):
    """User-facing approval levels for tool execution."""

    READ_ONLY = "read_only"
    LOCAL_WRITE = "local_write"
    NETWORK = "network"
    DELEGATED = "delegated"
    DESTRUCTIVE = "destructive"

    # Legacy execution-mode shorthands.  These remain accepted at user-facing
    # surfaces, while runtime contracts should use ``canonical_approval_mode``.
    SAFE = "safe"
    FULL = "full"


@dataclass(frozen=True)
class ResolvedExecutionMode:
    """Resolved execution mode with both compatibility views."""

    permission_mode: PermissionMode
    approval_mode: ApprovalMode
    source: str
    bypass_enabled: bool = False


_APPROVAL_ALIASES: dict[str, ApprovalMode] = {
    "read_only": ApprovalMode.READ_ONLY,
    "read-only": ApprovalMode.READ_ONLY,
    "readonly": ApprovalMode.READ_ONLY,
    "ro": ApprovalMode.READ_ONLY,
    "plan_only": ApprovalMode.READ_ONLY,
    "plan-only": ApprovalMode.READ_ONLY,
    "auto_read": ApprovalMode.READ_ONLY,
    "auto-read": ApprovalMode.READ_ONLY,
    "local_write": ApprovalMode.LOCAL_WRITE,
    "local-write": ApprovalMode.LOCAL_WRITE,
    "localwrite": ApprovalMode.LOCAL_WRITE,
    "write": ApprovalMode.LOCAL_WRITE,
    "network": ApprovalMode.NETWORK,
    "delegated": ApprovalMode.DELEGATED,
    "destructive": ApprovalMode.DESTRUCTIVE,
    "dangerous": ApprovalMode.DESTRUCTIVE,
    "safe": ApprovalMode.SAFE,
    "auto_safe": ApprovalMode.SAFE,
    "auto-safe": ApprovalMode.SAFE,
    "dangerous_requires_approval": ApprovalMode.SAFE,
    "dangerous-requires-approval": ApprovalMode.SAFE,
    "full": ApprovalMode.FULL,
}

_PERMISSION_ALIASES: dict[str, PermissionMode] = {
    "ask": PermissionMode.ASK,
    "plan": PermissionMode.PLAN,
    "plan_only": PermissionMode.PLAN,
    "plan-only": PermissionMode.PLAN,
    "auto_read": PermissionMode.PLAN,
    "auto-read": PermissionMode.PLAN,
    "auto_edit": PermissionMode.AUTO_EDIT,
    "auto-edit": PermissionMode.AUTO_EDIT,
    "autoedit": PermissionMode.AUTO_EDIT,
    "auto_edit_local": PermissionMode.AUTO_EDIT,
    "auto-edit-local": PermissionMode.AUTO_EDIT,
    "auto": PermissionMode.AUTO,
    "auto_safe": PermissionMode.AUTO,
    "auto-safe": PermissionMode.AUTO,
    "dangerous_requires_approval": PermissionMode.ASK,
    "dangerous-requires-approval": PermissionMode.ASK,
    "bypass": PermissionMode.BYPASS,
}

_APPROVAL_TO_PERMISSION: dict[ApprovalMode, PermissionMode] = {
    ApprovalMode.READ_ONLY: PermissionMode.PLAN,
    ApprovalMode.LOCAL_WRITE: PermissionMode.ASK,
    ApprovalMode.NETWORK: PermissionMode.ASK,
    ApprovalMode.DELEGATED: PermissionMode.ASK,
    ApprovalMode.DESTRUCTIVE: PermissionMode.ASK,
    ApprovalMode.SAFE: PermissionMode.ASK,
    ApprovalMode.FULL: PermissionMode.AUTO_EDIT,
}

_PERMISSION_TO_APPROVAL: dict[PermissionMode, ApprovalMode] = {
    PermissionMode.PLAN: ApprovalMode.READ_ONLY,
    PermissionMode.ASK: ApprovalMode.SAFE,
    PermissionMode.AUTO_EDIT: ApprovalMode.FULL,
    PermissionMode.BYPASS: ApprovalMode.FULL,
    PermissionMode.AUTO: ApprovalMode.SAFE,  # auto behaves like safe for approval display
}

_CANONICAL_APPROVAL_MODES: tuple[ApprovalMode, ...] = (
    ApprovalMode.READ_ONLY,
    ApprovalMode.LOCAL_WRITE,
    ApprovalMode.NETWORK,
    ApprovalMode.DELEGATED,
    ApprovalMode.DESTRUCTIVE,
)

_CANONICAL_APPROVAL_ALIASES: dict[ApprovalMode, ApprovalMode] = {
    ApprovalMode.READ_ONLY: ApprovalMode.READ_ONLY,
    ApprovalMode.LOCAL_WRITE: ApprovalMode.LOCAL_WRITE,
    ApprovalMode.NETWORK: ApprovalMode.NETWORK,
    ApprovalMode.DELEGATED: ApprovalMode.DELEGATED,
    ApprovalMode.DESTRUCTIVE: ApprovalMode.DESTRUCTIVE,
    ApprovalMode.SAFE: ApprovalMode.LOCAL_WRITE,
    ApprovalMode.FULL: ApprovalMode.DESTRUCTIVE,
}


def parse_approval_mode(value: str) -> ApprovalMode:
    normalized = str(value).strip().lower()
    mode = _APPROVAL_ALIASES.get(normalized)
    if mode is None:
        raise ValueError(f"Invalid approval mode: {value}")
    return mode


def canonical_approval_mode(value: ApprovalMode | str) -> ApprovalMode:
    """Return the five-tier ContextOS-compatible approval mode for *value*."""

    mode = value if isinstance(value, ApprovalMode) else parse_approval_mode(str(value))
    return _CANONICAL_APPROVAL_ALIASES[mode]


def is_canonical_approval_mode(value: ApprovalMode | str) -> bool:
    """Return whether *value* already belongs to the five-tier approval taxonomy."""

    try:
        mode = value if isinstance(value, ApprovalMode) else parse_approval_mode(str(value))
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return False
    return mode in _CANONICAL_APPROVAL_MODES


def parse_permission_mode(value: str) -> PermissionMode:
    normalized = str(value).strip().lower()
    mode = _PERMISSION_ALIASES.get(normalized)
    if mode is not None:
        return mode
    return PermissionMode(normalized)


def parse_mode_token(value: str) -> PermissionMode:
    """Parse a slash/CLI mode token as permission or approval shorthand."""
    try:
        return parse_permission_mode(value)
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass
    approval_mode = parse_approval_mode(value)
    return _APPROVAL_TO_PERMISSION[approval_mode]


def approval_mode_for_permission(permission_mode: PermissionMode) -> ApprovalMode:
    return _PERMISSION_TO_APPROVAL[permission_mode]


def resolve_execution_mode(
    *,
    requested_permission_mode: str | None,
    requested_approval_mode: str | None,
    default_permission_mode: str,
) -> ResolvedExecutionMode:
    if requested_permission_mode:
        permission_mode = parse_permission_mode(requested_permission_mode)
        return _resolved(permission_mode, source="permission_mode")
    if requested_approval_mode:
        approval_mode = parse_approval_mode(requested_approval_mode)
        permission_mode = _APPROVAL_TO_PERMISSION[approval_mode]
        return _resolved(permission_mode, source="approval_mode")
    permission_mode = parse_permission_mode(default_permission_mode)
    return _resolved(permission_mode, source="default")


def _resolved(permission_mode: PermissionMode, *, source: str) -> ResolvedExecutionMode:
    return ResolvedExecutionMode(
        permission_mode=permission_mode,
        approval_mode=approval_mode_for_permission(permission_mode),
        source=source,
        bypass_enabled=permission_mode == PermissionMode.BYPASS,
    )
