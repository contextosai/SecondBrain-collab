"""Kernel contracts — Pydantic v2 models for ToolSpec, ToolResult, and friends.

These are the stable data contracts the kernel uses for tool governance,
provenance, and error taxonomy.  Agents and adapters implement these contracts;
the kernel enforces them.
"""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Safety classes
# ---------------------------------------------------------------------------


class SafetyClass(str, Enum):
    """Risk level for a tool call."""

    READ_ONLY = "read_only"  # safe in all modes
    LOCAL_WRITE = "local_write"  # writes to local storage only
    NETWORK = "network"  # makes external network calls
    DESTRUCTIVE = "destructive"  # irreversible side-effects


# ---------------------------------------------------------------------------
# ToolSpec
# ---------------------------------------------------------------------------


class ToolArgSchema(BaseModel):
    """Schema for a single tool argument."""

    name: str
    type: str = "string"
    required: bool = True
    description: str = ""
    default: Any = None


class ToolReturnSchema(BaseModel):
    """Schema for a tool's return value."""

    type: str = "object"
    description: str = ""
    schema_ref: str = ""  # JSON Schema ref if complex


_CONTRACT_METADATA_KEYS = (
    "adapter_kind",
    "approval_reason",
    "capability_class",
    "graph_permissions",
    "required_identity_scopes",
    "risk_tags",
    "risk_tier",
    "side_effect_level",
    "tool_family",
    "transport",
    "workflow_or_app",
)


def stable_contract_value(value: Any) -> Any:
    """Return a deterministic JSON-compatible representation for fingerprints."""

    if isinstance(value, Enum):
        return value.value
    if isinstance(value, BaseModel):
        return stable_contract_value(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {
            str(key): stable_contract_value(value[key])
            for key in sorted(value, key=lambda item: str(item))
        }
    if isinstance(value, list | tuple):
        return [stable_contract_value(item) for item in value]
    if isinstance(value, set | frozenset):
        return [stable_contract_value(item) for item in sorted(value, key=str)]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    if callable(value):
        module = getattr(value, "__module__", "")
        qualname = getattr(value, "__qualname__", getattr(value, "__name__", "callable"))
        return f"{module}.{qualname}".strip(".")
    return str(value)


_stable_contract_value = stable_contract_value


class ToolSpec(BaseModel):
    """Declarative specification for a governed tool.

    Registered in ToolRegistry; evaluated by ToolExecutor before every call.
    """

    tool_id: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_\-\.]+$")
    name: str
    description: str = ""
    safety_class: SafetyClass = SafetyClass.READ_ONLY
    idempotent: bool = True
    args_schema: list[ToolArgSchema] = Field(default_factory=list)
    returns_schema: ToolReturnSchema = Field(default_factory=ToolReturnSchema)
    metadata: dict[str, Any] = Field(default_factory=dict)

    # Permissions
    requires_permission: list[str] = Field(default_factory=list)  # e.g. ["calendar.read"]
    allowlisted_agents: list[str] = Field(default_factory=list)  # empty = all agents OK

    # Availability — env vars / services that must be present for this tool to work
    requires_env: list[str] = Field(default_factory=list)  # e.g. ["GOOGLE_API_KEY"]

    # Observability
    emit_trace: bool = True
    emit_metric: bool = True

    # Governance
    max_retries: int = Field(ge=0, le=5, default=2)
    timeout_ms: int = Field(ge=100, le=60_000, default=5_000)

    def is_allowed_for_agent(self, agent_name: str) -> bool:
        if not self.allowlisted_agents:
            return True
        return "*" in self.allowlisted_agents or agent_name in self.allowlisted_agents

    def is_safe_for_mode(self, mode: str) -> bool:
        if mode in ("safe", "strict"):
            return self.safety_class == SafetyClass.READ_ONLY
        return True

    def contract_payload(self) -> dict[str, Any]:
        """Return the stable contract fields covered by the tool fingerprint."""

        metadata = {
            key: self.metadata[key]
            for key in _CONTRACT_METADATA_KEYS
            if key in self.metadata and self.metadata[key] is not None
        }
        return stable_contract_value(
            {
                "schema_version": "sb-tool-contract/v1",
                "tool_id": self.tool_id,
                "name": self.name,
                "description": self.description,
                "safety_class": self.safety_class,
                "idempotent": self.idempotent,
                "args_schema": self.args_schema,
                "returns_schema": self.returns_schema,
                "requires_permission": self.requires_permission,
                "allowlisted_agents": self.allowlisted_agents,
                "metadata": metadata,
            }
        )

    def contract_fingerprint(self) -> str:
        """Return a deterministic hash for the governed tool contract."""

        payload = json.dumps(
            self.contract_payload(),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        return f"sha256:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"


# ---------------------------------------------------------------------------
# ToolResult
# ---------------------------------------------------------------------------


class ToolErrorCode(str, Enum):
    """Taxonomy of tool execution errors."""

    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"
    PERMISSION_DENIED = "permission_denied"
    TIMEOUT = "timeout"
    VALIDATION_ERROR = "validation_error"
    NETWORK_ERROR = "network_error"
    RATE_LIMITED = "rate_limited"
    UNEXPECTED = "unexpected"
    BUDGET_EXCEEDED = "budget_exceeded"


class ToolProvenance(BaseModel):
    """Provenance for a tool result."""

    source_uri: str = ""
    retrieved_at: str = ""
    content_hash: str = ""
    freshness_s: int = 0  # 0 = unknown


class ToolResult(BaseModel):
    """Structured result from a governed tool execution."""

    call_id: str = Field(default_factory=lambda: f"tc_{uuid4().hex[:12]}")
    tool_id: str
    success: bool
    data: dict[str, Any] = Field(default_factory=dict)

    # Error taxonomy
    error_code: ToolErrorCode | None = None
    error_message: str = ""

    # Observability
    latency_ms: float = 0.0
    retries: int = 0
    trace_id: str = ""
    span_id: str = ""

    # Provenance
    provenance: ToolProvenance = Field(default_factory=ToolProvenance)

    @classmethod
    def ok(
        cls,
        tool_id: str,
        data: dict[str, Any],
        *,
        latency_ms: float = 0.0,
        trace_id: str = "",
        span_id: str = "",
        provenance: ToolProvenance | None = None,
    ) -> "ToolResult":
        return cls(
            tool_id=tool_id,
            success=True,
            data=data,
            latency_ms=latency_ms,
            trace_id=trace_id,
            span_id=span_id,
            provenance=provenance or ToolProvenance(),
        )

    @classmethod
    def error(
        cls,
        tool_id: str,
        code: ToolErrorCode,
        message: str,
        *,
        latency_ms: float = 0.0,
        retries: int = 0,
        trace_id: str = "",
        span_id: str = "",
    ) -> "ToolResult":
        return cls(
            tool_id=tool_id,
            success=False,
            error_code=code,
            error_message=message,
            latency_ms=latency_ms,
            retries=retries,
            trace_id=trace_id,
            span_id=span_id,
        )


# ---------------------------------------------------------------------------
# CompiledContextItem (output of the context compiler)
# ---------------------------------------------------------------------------


class CompiledContextItem(BaseModel):
    """A single compiled context item ready for injection."""

    item_id: str = Field(default_factory=lambda: f"ci_{uuid4().hex[:12]}")
    pack_type: str
    content: dict[str, Any] = Field(default_factory=dict)
    content_text: str = ""
    priority: int = Field(ge=0, le=100, default=50)
    token_estimate: int = 0
    provenance_ref: str = ""
    freshness_s: int = 0
    redaction_applied: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# AgentCapabilities (declared by agents at registration time)
# ---------------------------------------------------------------------------


class AgentCapabilities(BaseModel):
    """Static declaration of what an agent needs and provides."""

    agent_name: str
    description: str = ""
    required_packs: list[str] = Field(default_factory=list)
    optional_packs: list[str] = Field(default_factory=list)
    tool_allowlist: list[str] = Field(default_factory=list)  # tool_ids
    decision_keys: list[str] = Field(default_factory=list)  # decision keys it emits
    safety_class_ceiling: SafetyClass = SafetyClass.NETWORK
    version: str = "1.0.0"
