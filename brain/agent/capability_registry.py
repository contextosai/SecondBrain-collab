"""Indriya capability metadata for agent-facing tools.

This module normalizes planner-facing metadata across:
- native/core chat tools
- local platform tools
- modular tool-set tools
- MCP-backed tools and aliases
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

from brain.contracts.paths import registry_contract_path
from brain.contracts.toolspecs import FunctionToolSpec
from brain.mcp.models import CanonicalCapability, CapabilityKind


_DEFAULT_REGISTRY_PATH = registry_contract_path("indriya_capabilities.yaml")

_READ_SENSITIVE_TOKENS = (
    "calendar",
    "mail",
    "email",
    "contact",
    "slack",
    "teams",
    "jira",
    "github",
    "sentry",
    "task",
    "memory",
)
_VERIFY_TOKENS = ("verify", "validate", "check", "test", "health", "eval")
_THINK_SUPPORT_TOKENS = (
    "inspect",
    "extract",
    "analyze",
    "diff",
    "summarize",
    "compare",
    "report",
    "prompt",
    "query",
)
_RECALL_TOOL_NAMES = {"get_context_pack", "local_search", "open_loops", "memory_recall"}


@dataclass(frozen=True)
class CapabilityDescriptor:
    tool_name: str
    capability_id: str
    capability_class: str
    risk_level: str
    transport: str
    locality: str
    provenance_mode: str = "full"
    preferred_for: tuple[str, ...] = ()
    source: str = "inferred"
    owner: str = "indriya"
    read_only: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "capability_id": self.capability_id,
            "capability_class": self.capability_class,
            "risk_level": self.risk_level,
            "transport": self.transport,
            "locality": self.locality,
            "provenance_mode": self.provenance_mode,
            "preferred_for": list(self.preferred_for),
            "source": self.source,
            "owner": self.owner,
            "read_only": self.read_only,
        }


@dataclass(frozen=True)
class CapabilityRule:
    tool_name: str | None = None
    tool_prefix: str | None = None
    capability_class: str | None = None
    risk_level: str | None = None
    transport: str | None = None
    locality: str | None = None
    provenance_mode: str | None = None
    preferred_for: tuple[str, ...] = ()
    source: str = "registry"
    owner: str = "indriya"

    @property
    def priority(self) -> int:
        if self.tool_name:
            return 2
        if self.tool_prefix:
            return 1
        return 0

    def matches(self, tool_name: str) -> bool:
        if self.tool_name and tool_name == self.tool_name:
            return True
        if self.tool_prefix and tool_name.startswith(self.tool_prefix):
            return True
        return False


def _coerce_string_tuple(values: Any) -> tuple[str, ...]:
    if not isinstance(values, list):
        return ()
    items = [str(value).strip() for value in values if str(value).strip()]
    return tuple(items)


def _normalize_metadata_dict(metadata: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    normalized = dict(metadata)
    normalized["preferred_for"] = list(_coerce_string_tuple(metadata.get("preferred_for")))
    return normalized


class CapabilityRegistry:
    """Resolve normalized capability metadata for agent tools."""

    def __init__(self, rules: list[CapabilityRule]) -> None:
        self._rules = sorted(rules, key=lambda rule: rule.priority, reverse=True)

    @classmethod
    def from_yaml(cls, path: Path) -> "CapabilityRegistry":
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        items = raw.get("capabilities") or []
        rules: list[CapabilityRule] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            match = item.get("match") or {}
            if not isinstance(match, dict):
                match = {}
            rules.append(
                CapabilityRule(
                    tool_name=str(match.get("tool_name")).strip() or None
                    if match.get("tool_name") is not None
                    else None,
                    tool_prefix=str(match.get("tool_prefix")).strip() or None
                    if match.get("tool_prefix") is not None
                    else None,
                    capability_class=str(item.get("capability_class")).strip() or None
                    if item.get("capability_class") is not None
                    else None,
                    risk_level=str(item.get("risk_level")).strip() or None
                    if item.get("risk_level") is not None
                    else None,
                    transport=str(item.get("transport")).strip() or None
                    if item.get("transport") is not None
                    else None,
                    locality=str(item.get("locality")).strip() or None
                    if item.get("locality") is not None
                    else None,
                    provenance_mode=str(item.get("provenance_mode")).strip() or None
                    if item.get("provenance_mode") is not None
                    else None,
                    preferred_for=_coerce_string_tuple(item.get("preferred_for")),
                    source=str(item.get("source") or "registry"),
                    owner=str(item.get("owner") or "indriya"),
                )
            )
        return cls(rules)

    @classmethod
    def default(cls) -> "CapabilityRegistry":
        return cls.from_yaml(_DEFAULT_REGISTRY_PATH)

    def describe_tool(
        self,
        tool_name: str,
        spec: FunctionToolSpec,
        *,
        is_write_surface: bool,
        read_only: bool | None = None,
    ) -> CapabilityDescriptor:
        descriptor = self._infer_tool(
            tool_name, spec, is_write_surface=is_write_surface, read_only=read_only
        )
        for rule in self._rules:
            if not rule.matches(tool_name):
                continue
            descriptor = self._apply_rule(descriptor, rule)
            break
        descriptor = self._apply_spec_metadata(descriptor, spec.metadata)
        return descriptor

    def describe_mcp_capability(
        self, capability: CanonicalCapability, *, alias_name: str | None = None
    ) -> CapabilityDescriptor:
        tool_name = alias_name or f"mcp_{capability.server_id}_{capability.name}"
        descriptor = CapabilityDescriptor(
            tool_name=tool_name,
            capability_id=f"mcp.{capability.server_id}.{capability.name}",
            capability_class=self._infer_mcp_class(capability),
            risk_level=self._infer_mcp_risk(capability),
            transport="mcp",
            locality="remote_api",
            preferred_for=self._infer_preferred_for(capability.name),
            source="mcp_dynamic",
            read_only=capability.safety.read_only,
        )
        for rule in self._rules:
            if not rule.matches(tool_name) and not rule.matches(capability.name):
                continue
            descriptor = self._apply_rule(descriptor, rule)
            break
        return descriptor

    def _apply_rule(
        self, descriptor: CapabilityDescriptor, rule: CapabilityRule
    ) -> CapabilityDescriptor:
        return replace(
            descriptor,
            capability_class=rule.capability_class or descriptor.capability_class,
            risk_level=rule.risk_level or descriptor.risk_level,
            transport=rule.transport or descriptor.transport,
            locality=rule.locality or descriptor.locality,
            provenance_mode=rule.provenance_mode or descriptor.provenance_mode,
            preferred_for=rule.preferred_for or descriptor.preferred_for,
            source=rule.source or descriptor.source,
            owner=rule.owner or descriptor.owner,
        )

    def _apply_spec_metadata(
        self,
        descriptor: CapabilityDescriptor,
        metadata: dict[str, Any] | None,
    ) -> CapabilityDescriptor:
        normalized = _normalize_metadata_dict((metadata or {}).get("capability"))
        if not normalized:
            return descriptor
        preferred_for = (
            _coerce_string_tuple(normalized.get("preferred_for")) or descriptor.preferred_for
        )
        return replace(
            descriptor,
            capability_id=str(normalized.get("capability_id") or descriptor.capability_id),
            capability_class=str(normalized.get("capability_class") or descriptor.capability_class),
            risk_level=str(normalized.get("risk_level") or descriptor.risk_level),
            transport=str(normalized.get("transport") or descriptor.transport),
            locality=str(normalized.get("locality") or descriptor.locality),
            provenance_mode=str(normalized.get("provenance_mode") or descriptor.provenance_mode),
            preferred_for=preferred_for,
            source=str(normalized.get("source") or descriptor.source),
            owner=str(normalized.get("owner") or descriptor.owner),
            read_only=normalized.get("read_only", descriptor.read_only),
        )

    def _infer_tool(
        self,
        tool_name: str,
        spec: FunctionToolSpec,
        *,
        is_write_surface: bool,
        read_only: bool | None,
    ) -> CapabilityDescriptor:
        transport = self._infer_transport(tool_name, spec.metadata)
        locality = self._infer_locality(tool_name, transport=transport)
        capability_class = self._infer_class(tool_name, spec, is_write_surface=is_write_surface)
        risk_level = self._infer_risk(
            tool_name,
            is_write_surface=is_write_surface,
            transport=transport,
            locality=locality,
        )
        return CapabilityDescriptor(
            tool_name=tool_name,
            capability_id=f"tool.{tool_name}",
            capability_class=capability_class,
            risk_level=risk_level,
            transport=transport,
            locality=locality,
            preferred_for=self._infer_preferred_for(tool_name),
            source="inferred",
            read_only=read_only if read_only is not None else (False if is_write_surface else True),
        )

    def _infer_class(
        self,
        tool_name: str,
        spec: FunctionToolSpec,
        *,
        is_write_surface: bool,
    ) -> str:
        _ = spec
        if tool_name in _RECALL_TOOL_NAMES:
            return "recall"
        if is_write_surface:
            return "act"
        lowered = tool_name.lower()
        if any(token in lowered for token in _VERIFY_TOKENS):
            return "verify"
        if any(token in lowered for token in _THINK_SUPPORT_TOKENS):
            return "think_support"
        return "observe"

    def _infer_risk(
        self,
        tool_name: str,
        *,
        is_write_surface: bool,
        transport: str,
        locality: str,
    ) -> str:
        lowered = tool_name.lower()
        if not is_write_surface:
            if any(token in lowered for token in _READ_SENSITIVE_TOKENS):
                return "read_sensitive"
            return "read_safe"
        if any(token in lowered for token in ("delete", "destroy", "remove")):
            return "write_irreversible"
        if transport in {"mcp", "http_profile", "browser_automation"} or locality == "remote_api":
            return "write_external"
        return "write_reversible"

    def _infer_transport(self, tool_name: str, metadata: dict[str, Any] | None) -> str:
        raw = dict(metadata or {})
        capability = raw.get("capability")
        if isinstance(capability, dict) and capability.get("transport"):
            return str(capability["transport"])
        family = str(raw.get("tool_family") or "").strip().lower()
        if tool_name.startswith("mcp_"):
            return "mcp"
        if tool_name.startswith("skill_"):
            return "skill_alias"
        if tool_name == "browser_run_flow":
            return "browser_automation"
        if family == "http_profile":
            return "http_profile"
        if family == "platform":
            return "platform"
        if family:
            return "toolset"
        if tool_name in {
            "local_search",
            "get_context_pack",
            "inspect_data",
            "preview_file",
            "validate_join_keys",
            "web_search",
            "ingest_path",
            "ask_data_agent",
            "memory_recall",
            "memory_store",
            "memory_update",
        }:
            return "native"
        return "toolset"

    def _infer_locality(self, tool_name: str, *, transport: str) -> str:
        if transport in {"platform", "native"}:
            return "local_first"
        if transport in {"mcp", "http_profile"}:
            return "remote_api"
        if transport == "browser_automation":
            return "hybrid"
        if tool_name.startswith(("git_", "read_", "write_", "edit_", "list_")):
            return "local_first"
        return "hybrid"

    def _infer_preferred_for(self, tool_name: str) -> tuple[str, ...]:
        lowered = tool_name.lower()
        if "calendar" in lowered:
            return ("calendar",)
        if "mail" in lowered or "email" in lowered:
            return ("email",)
        if "git" in lowered or "code" in lowered:
            return ("repo",)
        if "memory" in lowered:
            return ("memory",)
        if "task" in lowered:
            return ("tasks",)
        if "browser" in lowered:
            return ("browser",)
        if "extract" in lowered or "document" in lowered:
            return ("documents",)
        if "http" in lowered or "openapi" in lowered:
            return ("api",)
        if "web" in lowered:
            return ("web",)
        return ()

    def _infer_mcp_class(self, capability: CanonicalCapability) -> str:
        if capability.kind == CapabilityKind.RESOURCE:
            return "observe"
        if capability.kind == CapabilityKind.PROMPT:
            return "think_support"
        if capability.safety.read_only:
            lowered = capability.name.lower()
            if any(token in lowered for token in _VERIFY_TOKENS):
                return "verify"
            if any(token in lowered for token in _THINK_SUPPORT_TOKENS):
                return "think_support"
            return "observe"
        return "act"

    def _infer_mcp_risk(self, capability: CanonicalCapability) -> str:
        if capability.safety.read_only:
            lowered = capability.name.lower()
            if any(token in lowered for token in _READ_SENSITIVE_TOKENS):
                return "read_sensitive"
            return "read_safe"
        if capability.safety.destructive:
            return "write_irreversible"
        if capability.safety.external_side_effects or capability.kind == CapabilityKind.TOOL:
            return "write_external"
        return "write_reversible"


__all__ = ["CapabilityDescriptor", "CapabilityRegistry"]
