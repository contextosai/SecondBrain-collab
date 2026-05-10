"""Safety/policy translation for MCP capabilities."""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Any

from .models import (
    AuthMeta,
    CanonicalCapability,
    CostMeta,
    PolicyDecision,
    RegisteredMCPServer,
    SafetyMeta,
)


def tool_safety(server: RegisteredMCPServer, annotations: dict[str, Any] | None) -> SafetyMeta:
    ann = dict(annotations or {})
    trusted = server.trust_tier in {"reviewed", "trusted", "internal"}
    read_only = trusted and ann.get("readOnlyHint") is True
    destructive = bool(ann.get("destructiveHint") is True)
    idempotent = bool(ann.get("idempotentHint") is True)
    open_world = bool(ann.get("openWorldHint") is True)
    external_side_effects = destructive or open_world or not read_only
    requires_confirmation = destructive or open_world or not read_only
    return SafetyMeta(
        read_only=read_only and not destructive,
        destructive=destructive,
        idempotent=idempotent,
        open_world=open_world,
        external_side_effects=external_side_effects,
        requires_confirmation=requires_confirmation,
    )


def resource_safety(server: RegisteredMCPServer, annotations: dict[str, Any] | None) -> SafetyMeta:
    ann = dict(annotations or {})
    open_world = bool(ann.get("openWorldHint") is True)
    return SafetyMeta(
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=open_world,
        external_side_effects=False,
        requires_confirmation=False,
    )


def prompt_safety(server: RegisteredMCPServer, annotations: dict[str, Any] | None) -> SafetyMeta:
    _ = (server, annotations)
    return SafetyMeta(
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=False,
        external_side_effects=False,
        requires_confirmation=False,
    )


def auth_meta(server: RegisteredMCPServer) -> AuthMeta:
    secret_refs = tuple(ref for ref in server.secret_refs if ref)
    if server.auth_token_env:
        secret_refs = (*secret_refs, f"env:{server.auth_token_env}")
    return AuthMeta(
        auth_mode=server.auth_mode,
        token_env=server.auth_token_env,
        scopes=tuple(server.auth_scope),
        secret_refs=secret_refs,
    )


def cost_meta(server: RegisteredMCPServer, *, write: bool) -> CostMeta:
    if server.transport == "stdio":
        latency_class = "low"
    elif server.timeout_s >= 60:
        latency_class = "high"
    else:
        latency_class = "medium"
    return CostMeta(
        latency_class=latency_class,
        cost_class="external_write" if write else "external_read",
        timeout_s=server.timeout_s,
        retries=server.retries,
    )


def matches(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in patterns)


def is_allowed(
    name: str, allow_patterns: tuple[str, ...], deny_patterns: tuple[str, ...] = ()
) -> bool:
    if matches(name, deny_patterns):
        return False
    if not allow_patterns:
        return True
    return matches(name, allow_patterns)


def requires_approval_override(server: RegisteredMCPServer, name: str) -> bool:
    return matches(name, server.require_approval)


def capability_allowed(server: RegisteredMCPServer, capability: CanonicalCapability) -> bool:
    if capability.kind.value not in server.allowed_kinds:
        return False
    general_allowed = is_allowed(
        capability.name,
        server.allowed_capabilities,
        server.denied_capabilities,
    )
    if not general_allowed:
        return False
    if capability.kind.value == "tool":
        return is_allowed(capability.name, server.allowed_tools, server.denied_tools)
    if capability.kind.value == "resource":
        return is_allowed(capability.name, server.allowed_resources, server.denied_resources)
    if capability.kind.value == "prompt":
        return is_allowed(capability.name, server.allowed_prompts, server.denied_prompts)
    return False


def name_allowed_for_kind(server: RegisteredMCPServer, *, name: str, kind: str) -> bool:
    if kind not in server.allowed_kinds:
        return False
    if not is_allowed(name, server.allowed_capabilities, server.denied_capabilities):
        return False
    if kind == "tool":
        return is_allowed(name, server.allowed_tools, server.denied_tools)
    if kind == "resource":
        return is_allowed(name, server.allowed_resources, server.denied_resources)
    if kind == "prompt":
        return is_allowed(name, server.allowed_prompts, server.denied_prompts)
    return False


def evaluate_execution_policy(
    server: RegisteredMCPServer,
    capability: CanonicalCapability,
    *,
    confirm: bool = False,
) -> PolicyDecision:
    applied_rules: list[str] = []
    if server.policy_profile == "experimental_blocked":
        return PolicyDecision(
            allowed=False,
            reason="policy_profile_blocked",
            applied_rules=("policy_profile=experimental_blocked",),
        )
    if not server.enabled:
        return PolicyDecision(
            allowed=False,
            reason="server_disabled",
            applied_rules=("server_enabled=false",),
        )
    applied_rules.append("server_enabled=true")
    if not capability_allowed(server, capability):
        return PolicyDecision(
            allowed=False,
            reason="capability_denied_by_registry",
            applied_rules=tuple(applied_rules + ["allowlist_deny"]),
        )
    applied_rules.append("allowlist_allow")
    if capability.safety.destructive:
        applied_rules.append("destructive_hint=true")
    if capability.safety.open_world:
        applied_rules.append("open_world_hint=true")
    if capability.safety.external_side_effects:
        applied_rules.append("external_side_effects=true")
    if capability.kind.value == "prompt" and not server.prompt_exposure_allowed:
        applied_rules.append("prompt_exposure=false")
        return PolicyDecision(
            allowed=False,
            reason="prompt_exposure_blocked",
            applied_rules=tuple(applied_rules),
        )
    if server.transport == "remote_http":
        applied_rules.append("transport=remote_http")
    if server.trust_tier in {"experimental", "untrusted"}:
        applied_rules.append(f"trust_tier={server.trust_tier}")
        if not capability.safety.read_only:
            capability_requires_confirmation = True
        else:
            capability_requires_confirmation = capability.safety.requires_confirmation
    else:
        capability_requires_confirmation = capability.safety.requires_confirmation
    if server.policy_profile == "approved_readonly" and not capability.safety.read_only:
        applied_rules.append("policy_profile=approved_readonly")
        return PolicyDecision(
            allowed=False,
            reason="write_blocked_by_profile",
            applied_rules=tuple(applied_rules),
        )
    if capability.safety.requires_confirmation and not confirm:
        applied_rules.append("confirmation_missing")
        return PolicyDecision(
            allowed=False,
            reason="confirmation_required",
            requires_confirmation=True,
            applied_rules=tuple(applied_rules),
        )
    if capability_requires_confirmation and not confirm:
        applied_rules.append("confirmation_missing")
        return PolicyDecision(
            allowed=False,
            reason="confirmation_required",
            requires_confirmation=True,
            applied_rules=tuple(applied_rules),
        )
    if capability_requires_confirmation and confirm:
        applied_rules.append("confirmation_granted")
    return PolicyDecision(
        allowed=True,
        reason="allowed",
        requires_confirmation=capability_requires_confirmation,
        applied_rules=tuple(applied_rules),
    )
