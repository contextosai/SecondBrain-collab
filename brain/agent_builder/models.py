"""Pydantic data models for the AgentBuilder system.

AgentManifest  — full spec for a registered agent (MCP, A2A, prompts, memory, eval).
PromptPackManifest — index record pointing to prompt files on disk.
MCPServerRef   — MCP server + tool binding declared in a manifest.
AgentRef       — reference to a sub-agent with role + dispatch hint.
A2AEnvelope    — typed wrapper for agent-to-agent message payloads.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, computed_field, field_validator

from brain.agent_identity.context import claim_to_dict
from brain.agent_identity.principal import principal_chain_from_dicts, principal_chain_to_dicts
from brain.agent_identity.scopes import normalize_scopes
from brain.agent_identity.urn import agent_urn_from_manifest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_id() -> str:
    return f"agent-{uuid4().hex[:8]}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slug(name: str) -> str:
    """Lower-case dash-separated slug from an arbitrary name."""
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "agent"


# ---------------------------------------------------------------------------
# Sub-models
# ---------------------------------------------------------------------------


class MCPServerRef(BaseModel):
    """Reference to an MCP server with an optional tool allowlist."""

    server_name: str
    tools: list[str] = Field(default_factory=list)  # empty list = all tools
    auth_profile: str | None = None
    rate_limit_rps: float | None = None


class AgentRef(BaseModel):
    """Reference to a sub-agent that this agent may delegate to."""

    agent_id: str
    role: str = ""
    when_to_call: str = ""


class A2AProtocol(BaseModel):
    schema_version: str = "1.0"
    routing_strategy: Literal["direct", "intent", "broadcast"] = "direct"
    timeout_ms: int = 30_000


class IOContract(BaseModel):
    inputs: dict[str, str] = Field(default_factory=dict)  # name → description
    outputs: dict[str, str] = Field(default_factory=dict)


class CapabilitiesSpec(BaseModel):
    intents: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    patterns: list[str] = Field(default_factory=list)
    modalities: list[str] = Field(default_factory=list)
    safety_profile: str = ""
    io_contract: IOContract = Field(default_factory=IOContract)


class PromptFilesSpec(BaseModel):
    system: str | None = None  # relative path from agent dir
    instructions: str | None = None
    examples: str | None = None
    tool_guides: str | None = None


class PromptsSpec(BaseModel):
    pack_id: str = ""
    files: PromptFilesSpec = Field(default_factory=PromptFilesSpec)
    variables: dict[str, str] = Field(default_factory=dict)


class RuntimeSpec(BaseModel):
    # Empty means "use the configured provider default" at execution time.
    model_policy: list[str] = Field(default_factory=list)
    max_turns: int = 10
    token_budget: int | None = None
    timeout_s: int = 300


class ToolsSpec(BaseModel):
    mcp_servers: list[MCPServerRef] = Field(default_factory=list)
    tool_allowlist: list[str] = Field(default_factory=list)
    tool_policies: dict[str, Any] = Field(default_factory=dict)


class SubagentsSpec(BaseModel):
    children: list[AgentRef] = Field(default_factory=list)
    a2a_protocol: A2AProtocol = Field(default_factory=A2AProtocol)


class MemorySpec(BaseModel):
    needs: list[Literal["short_term", "episodic", "long_term"]] = Field(default_factory=list)
    namespace: str = ""
    retention_days: int | None = None


class EvalSpec(BaseModel):
    golden_tests: list[str] = Field(default_factory=list)  # paths or descriptions
    smoke: list[str] = Field(default_factory=list)


class AgentOwnerKind(str, Enum):
    USER = "user"
    TEAM = "team"
    SERVICE = "service"


class AgentLifecycle(str, Enum):
    ACTIVE = "active"
    DEPRECATED = "deprecated"
    REVOKED = "revoked"


class OwnershipSpec(BaseModel):
    """Structured authority metadata for a registered agent."""

    owner_id: str = Field(min_length=1)
    owner_kind: AgentOwnerKind = AgentOwnerKind.USER
    tenant_id: str = ""
    signing_key_id: str = ""
    lifecycle: AgentLifecycle = AgentLifecycle.ACTIVE
    created_by: str = ""

    @field_validator("tenant_id", "signing_key_id", "created_by")
    @classmethod
    def _strip_optional(cls, value: str) -> str:
        return value.strip()


# ---------------------------------------------------------------------------
# AgentManifest — top-level persisted spec
# ---------------------------------------------------------------------------


class AgentManifest(BaseModel):
    """Complete specification for a SecondBrain agent.

    Persisted as JSON in the ``agent_manifests`` SQLite table and on disk at
    ``<state_dir>/agents/<id>/manifest.json``.
    """

    id: str = Field(default_factory=_make_id)
    name: str
    slug: str = ""
    version: str = "0.1.0"
    description: str = ""
    author: str | None = None
    ownership: OwnershipSpec | None = None
    identity_scopes: list[str] = Field(default_factory=list)
    entrypoint: str = "template_runtime"  # "template_runtime" or dotted Python path
    runtime: RuntimeSpec = Field(default_factory=RuntimeSpec)
    capabilities: CapabilitiesSpec = Field(default_factory=CapabilitiesSpec)
    prompts: PromptsSpec = Field(default_factory=PromptsSpec)
    tools: ToolsSpec = Field(default_factory=ToolsSpec)
    subagents: SubagentsSpec = Field(default_factory=SubagentsSpec)
    memory: MemorySpec = Field(default_factory=MemorySpec)
    eval: EvalSpec = Field(default_factory=EvalSpec)
    created_at: str = Field(default_factory=_now_iso)
    updated_at: str = Field(default_factory=_now_iso)

    @field_validator("identity_scopes", mode="before")
    @classmethod
    def _normalize_identity_scopes(cls, value: Any) -> list[str]:
        return list(normalize_scopes(value))

    def model_post_init(self, __context: Any) -> None:
        if not self.slug:
            object.__setattr__(self, "slug", _slug(self.name))
        if not self.prompts.pack_id:
            self.prompts.pack_id = f"prompts.{self.slug}"

    @property
    def lifecycle(self) -> AgentLifecycle:
        return self.ownership.lifecycle if self.ownership else AgentLifecycle.ACTIVE

    @property
    def revoked(self) -> bool:
        return self.lifecycle == AgentLifecycle.REVOKED

    @computed_field
    @property
    def agent_urn(self) -> str:
        """Canonical, stable URN for this agent identity."""

        return str(agent_urn_from_manifest(self))


# ---------------------------------------------------------------------------
# PromptPackManifest — index of prompt files on disk
# ---------------------------------------------------------------------------


class PromptPackManifest(BaseModel):
    """Points to prompt files stored under or referenced from the agent state dir."""

    pack_id: str
    agent_id: str
    version: str = "0.1.0"
    system_path: str | None = None
    instructions_path: str | None = None
    examples_path: str | None = None
    tool_guides_path: str | None = None
    checksums: dict[str, str] = Field(default_factory=dict)
    created_at: str = Field(default_factory=_now_iso)
    updated_at: str = Field(default_factory=_now_iso)


# ---------------------------------------------------------------------------
# A2AEnvelope — typed wrapper for agent-to-agent messages
# ---------------------------------------------------------------------------


class A2AEnvelope(BaseModel):
    """Enriched wrapper around an A2A message with routing metadata."""

    message_id: str = Field(default_factory=lambda: f"env_{uuid4().hex[:12]}")
    trace_id: str = Field(default_factory=lambda: f"tr_{uuid4().hex[:12]}")
    conversation_id: str | None = None
    from_agent_id: str
    to_agent_id: str
    kind: Literal["task", "response", "event", "error"] = "task"
    intent: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    on_behalf_of: list[dict[str, Any]] = Field(default_factory=list)
    identity_claim: dict[str, Any] = Field(default_factory=dict)
    sent_at: str = Field(default_factory=_now_iso)
    received_at: str | None = None

    @field_validator("on_behalf_of", mode="before")
    @classmethod
    def _normalize_on_behalf_of(cls, value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        return principal_chain_to_dicts(principal_chain_from_dicts(value))

    @field_validator("identity_claim", mode="before")
    @classmethod
    def _normalize_identity_claim(cls, value: Any) -> dict[str, Any]:
        if not value:
            return {}
        return claim_to_dict(value)
