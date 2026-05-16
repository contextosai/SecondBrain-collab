"""Typed capability-bundle models.

Capability bundles are a read-only composition contract. They let operators
describe related agents, workflows, tools, protocols, middleware, prompts, and
eval coverage in one place without replacing the existing runtime registries.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from brain.kernel.contracts import SafetyClass
from brain.plugins.models import PluginSideEffect

_ID_RE = re.compile(r"^[a-zA-Z0-9_.-]+$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SPEC_VERSION_RE = re.compile(r"^\d+\.\d+$")


class CapabilityContributionKind(str, Enum):
    """Kinds a capability bundle can describe."""

    AGENT = "agent"
    WORKFLOW = "workflow"
    TOOL = "tool"
    TOOLSET = "toolset"
    PROMPT_PACK = "prompt_pack"
    PLUGIN = "plugin"
    MCP_SERVER = "mcp_server"
    A2A_AGENT = "a2a_agent"
    MIDDLEWARE = "middleware"
    EVAL_SUITE = "eval_suite"


class CapabilityContributionBase(BaseModel):
    """Shared metadata for one bundle contribution."""

    id: str = Field(min_length=1)
    title: str = ""
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    path: str | None = None
    requires_env: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        value = value.strip()
        if not _ID_RE.match(value):
            raise ValueError("id must match [a-zA-Z0-9_.-]+")
        return value

    @field_validator("tags", "requires_env")
    @classmethod
    def _normalize_string_list(cls, values: list[str]) -> list[str]:
        return sorted({str(item).strip() for item in values if str(item).strip()})


class AgentContribution(CapabilityContributionBase):
    """Reference to an AgentBuilder manifest or future bundle-defined agent."""

    kind: Literal[CapabilityContributionKind.AGENT] = CapabilityContributionKind.AGENT
    agent_id: str | None = None
    entrypoint: str = ""
    safety_profile: str = ""


class WorkflowContribution(CapabilityContributionBase):
    """Reference to a workflow spec contributed by this bundle."""

    kind: Literal[CapabilityContributionKind.WORKFLOW] = CapabilityContributionKind.WORKFLOW
    workflow_id: str | None = None
    version: str | None = None
    tool_policy: dict[str, Any] = Field(default_factory=dict)


class ToolContribution(CapabilityContributionBase):
    """Reference to a local/kernel tool exposed by this bundle."""

    kind: Literal[CapabilityContributionKind.TOOL] = CapabilityContributionKind.TOOL
    tool_id: str | None = None
    safety_class: SafetyClass = SafetyClass.READ_ONLY
    side_effect: PluginSideEffect = PluginSideEffect.READ_ONLY
    resource_keys: list[str] = Field(default_factory=list)

    @field_validator("resource_keys")
    @classmethod
    def _normalize_resource_keys(cls, values: list[str]) -> list[str]:
        return sorted({str(item).strip() for item in values if str(item).strip()})


class ToolsetContribution(CapabilityContributionBase):
    """Reference to an AgentToolRegistry toolset."""

    kind: Literal[CapabilityContributionKind.TOOLSET] = CapabilityContributionKind.TOOLSET
    toolset: str | None = None


class PromptPackContribution(CapabilityContributionBase):
    """Prompt files that should travel with a bundle."""

    kind: Literal[CapabilityContributionKind.PROMPT_PACK] = CapabilityContributionKind.PROMPT_PACK
    pack_id: str | None = None
    files: dict[str, str] = Field(default_factory=dict)
    variables: dict[str, str] = Field(default_factory=dict)
    checksums: dict[str, str] = Field(default_factory=dict)


class PluginContribution(CapabilityContributionBase):
    """Reference to a plugin manifest contribution."""

    kind: Literal[CapabilityContributionKind.PLUGIN] = CapabilityContributionKind.PLUGIN
    plugin_id: str | None = None


class MCPServerContribution(CapabilityContributionBase):
    """MCP server reference for protocol publication or tool import."""

    kind: Literal[CapabilityContributionKind.MCP_SERVER] = CapabilityContributionKind.MCP_SERVER
    server_name: str | None = None
    transport: Literal["stdio", "streamable_http", "sse", "in_process", "unknown"] = "unknown"
    url: str | None = None
    tools: list[str] = Field(default_factory=list)

    @field_validator("tools")
    @classmethod
    def _normalize_tools(cls, values: list[str]) -> list[str]:
        return sorted({str(item).strip() for item in values if str(item).strip()})


class A2AAgentContribution(CapabilityContributionBase):
    """A2A agent-card or endpoint reference for this bundle."""

    kind: Literal[CapabilityContributionKind.A2A_AGENT] = CapabilityContributionKind.A2A_AGENT
    agent_id: str | None = None
    endpoint: str | None = None
    card_path: str | None = None


MiddlewareHook = Literal[
    "before_model_call",
    "after_model_call",
    "before_tool_call",
    "after_tool_call",
    "on_tool_error",
    "before_workflow_step",
    "after_workflow_step",
    "on_observation",
]


class MiddlewareContribution(CapabilityContributionBase):
    """Middleware hook declaration for future runtime adapters."""

    kind: Literal[CapabilityContributionKind.MIDDLEWARE] = CapabilityContributionKind.MIDDLEWARE
    hook_points: list[MiddlewareHook] = Field(default_factory=list)
    dotted_path: str = ""
    enabled: bool = True

    @field_validator("hook_points")
    @classmethod
    def _normalize_hook_points(cls, values: list[MiddlewareHook]) -> list[MiddlewareHook]:
        return sorted({item for item in values})


class EvalSuiteContribution(CapabilityContributionBase):
    """Eval or smoke suite that should cover this bundle."""

    kind: Literal[CapabilityContributionKind.EVAL_SUITE] = CapabilityContributionKind.EVAL_SUITE
    suite_id: str | None = None
    family: str = "scenario"
    cases: str | None = None
    coverage_targets: list[str] = Field(default_factory=list)
    gate_required: bool = False

    @field_validator("coverage_targets")
    @classmethod
    def _normalize_coverage_targets(cls, values: list[str]) -> list[str]:
        return sorted({str(item).strip() for item in values if str(item).strip()})


class QualityDeclaration(BaseModel):
    """Bundle-level quality expectations."""

    smoke_required: bool = True
    release_gate: bool = False
    coverage_targets: list[str] = Field(default_factory=list)
    notes: str = ""

    @field_validator("coverage_targets")
    @classmethod
    def _normalize_coverage_targets(cls, values: list[str]) -> list[str]:
        return sorted({str(item).strip() for item in values if str(item).strip()})


class CapabilityBundle(BaseModel):
    """Top-level NeMo-inspired composition manifest for SecondBrain."""

    spec_version: str = "1.0"
    id: str = Field(min_length=1, max_length=120)
    version: str = "0.1.0"
    title: str = Field(min_length=1)
    description: str = ""
    owner: str | None = None
    tags: list[str] = Field(default_factory=list)
    agents: list[AgentContribution] = Field(default_factory=list)
    workflows: list[WorkflowContribution] = Field(default_factory=list)
    tools: list[ToolContribution] = Field(default_factory=list)
    toolsets: list[ToolsetContribution] = Field(default_factory=list)
    prompt_packs: list[PromptPackContribution] = Field(default_factory=list)
    plugins: list[PluginContribution] = Field(default_factory=list)
    mcp_servers: list[MCPServerContribution] = Field(default_factory=list)
    a2a_agents: list[A2AAgentContribution] = Field(default_factory=list)
    middleware: list[MiddlewareContribution] = Field(default_factory=list)
    eval_suites: list[EvalSuiteContribution] = Field(default_factory=list)
    quality: QualityDeclaration = Field(default_factory=QualityDeclaration)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        value = value.strip()
        if not _ID_RE.match(value):
            raise ValueError("id must match [a-zA-Z0-9_.-]+")
        return value

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        value = value.strip()
        if not _SEMVER_RE.match(value):
            raise ValueError("version must be semver (for example 1.2.0)")
        return value

    @field_validator("spec_version")
    @classmethod
    def _validate_spec_version(cls, value: str) -> str:
        value = value.strip()
        if not _SPEC_VERSION_RE.match(value):
            raise ValueError("spec_version must match major.minor (for example 1.0)")
        return value

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, values: list[str]) -> list[str]:
        return sorted({str(item).strip() for item in values if str(item).strip()})

    @model_validator(mode="after")
    def _validate_unique_contribution_ids(self) -> "CapabilityBundle":
        seen: set[str] = set()
        duplicates: list[str] = []
        for contribution in self.contributions:
            key = f"{contribution.kind}:{contribution.id}"
            if key in seen:
                duplicates.append(key)
            seen.add(key)
        if duplicates:
            raise ValueError(f"Duplicate contribution ids: {', '.join(sorted(duplicates))}")
        return self

    @property
    def contributions(self) -> tuple[CapabilityContributionBase, ...]:
        """Return all contribution rows in stable kind order."""
        return (
            *self.agents,
            *self.workflows,
            *self.tools,
            *self.toolsets,
            *self.prompt_packs,
            *self.plugins,
            *self.mcp_servers,
            *self.a2a_agents,
            *self.middleware,
            *self.eval_suites,
        )

    def counts_by_kind(self) -> dict[str, int]:
        """Count bundle contributions by kind."""
        counts = {
            "agent": len(self.agents),
            "workflow": len(self.workflows),
            "tool": len(self.tools),
            "toolset": len(self.toolsets),
            "prompt_pack": len(self.prompt_packs),
            "plugin": len(self.plugins),
            "mcp_server": len(self.mcp_servers),
            "a2a_agent": len(self.a2a_agents),
            "middleware": len(self.middleware),
            "eval_suite": len(self.eval_suites),
        }
        return {key: value for key, value in counts.items() if value}


class CapabilityBundleSummary(BaseModel):
    """Compact bundle summary for CLIs and validation output."""

    id: str
    version: str
    title: str
    source_path: str = ""
    counts: dict[str, int] = Field(default_factory=dict)
    total_contributions: int = 0

    @classmethod
    def from_bundle(
        cls,
        bundle: CapabilityBundle,
        *,
        source_path: str = "",
    ) -> "CapabilityBundleSummary":
        counts = bundle.counts_by_kind()
        return cls(
            id=bundle.id,
            version=bundle.version,
            title=bundle.title,
            source_path=source_path,
            counts=counts,
            total_contributions=sum(counts.values()),
        )
