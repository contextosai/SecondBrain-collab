"""Typed plugin manifests shared by CLI, connectors, and tool registration."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from brain.kernel.contracts import SafetyClass


class PluginCapabilityKind(str, Enum):
    """Capability kinds a plugin can contribute."""

    CONNECTOR = "connector"
    KERNEL_TOOL = "kernel_tool"
    MCP_SERVER = "mcp_server"
    SKILL = "skill"
    RESOURCE = "resource"


class PluginSideEffect(str, Enum):
    """Side-effect classification independent of kernel safety mapping."""

    READ_ONLY = "read_only"
    LOCAL_WRITE = "local_write"
    NETWORK_READ = "network_read"
    EXTERNAL_WRITE = "external_write"
    DESTRUCTIVE = "destructive"


class PluginCapability(BaseModel):
    """One capability surfaced by a plugin manifest."""

    capability_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    kind: PluginCapabilityKind
    safety_class: SafetyClass = SafetyClass.READ_ONLY
    side_effect: PluginSideEffect = PluginSideEffect.READ_ONLY
    tool_id: str = ""
    requires_env: list[str] = Field(default_factory=list)
    enabled_by_default: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def approval_required(self) -> bool:
        return self.safety_class == SafetyClass.DESTRUCTIVE or self.side_effect in {
            PluginSideEffect.EXTERNAL_WRITE,
            PluginSideEffect.DESTRUCTIVE,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "name": self.name,
            "description": self.description,
            "kind": self.kind.value,
            "safety_class": self.safety_class.value,
            "side_effect": self.side_effect.value,
            "tool_id": self.tool_id,
            "requires_env": list(self.requires_env),
            "enabled_by_default": self.enabled_by_default,
            "approval_required": self.approval_required,
            "metadata": dict(self.metadata),
        }


class PluginManifest(BaseModel):
    """Declarative description of an installed or built-in plugin."""

    plugin_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    version: str = "0.1.0"
    provider: str = ""
    description: str = ""
    source: str = "builtin"
    categories: list[str] = Field(default_factory=list)
    setup_hint: str = ""
    enabled_by_default: bool = True
    capabilities: list[PluginCapability] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def external_write_count(self) -> int:
        return sum(1 for item in self.capabilities if item.approval_required)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "name": self.name,
            "version": self.version,
            "provider": self.provider,
            "description": self.description,
            "source": self.source,
            "categories": list(self.categories),
            "setup_hint": self.setup_hint,
            "enabled_by_default": self.enabled_by_default,
            "capability_count": len(self.capabilities),
            "external_write_count": self.external_write_count,
            "capabilities": [item.to_dict() for item in self.capabilities],
            "metadata": dict(self.metadata),
        }
