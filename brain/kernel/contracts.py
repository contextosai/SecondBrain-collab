"""Kernel contracts — Pydantic v2 models for ToolSpec, ToolResult, and friends.

These are the stable data contracts the kernel uses for tool governance,
provenance, and error taxonomy.  Agents and adapters implement these contracts;
the kernel enforces them.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from brain.kernel.sandbox import SandboxablePreference

# Wave 4C — :class:`SandboxablePreference` is defined in
# :mod:`brain.kernel.sandbox` (the consumer) and re-exported here so
# ToolSpec authors can pull it from the same module as SafetyClass.
# Re-export is intentional — keeps the import surface narrow for
# spec-authoring sites that don't otherwise need the sandbox module.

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
# Tool capability hints
# ---------------------------------------------------------------------------


# Heuristic name fragments for the @tool decorator's default-capability inference.
# Used when a tool definition supplies no explicit ``capabilities=`` — names that
# look like read operations get :meth:`ToolCapabilities.safe_read`. Kept tiny on
# purpose; richer routing belongs in the (Wave 4) ExecPolicy DSL.
_READ_NAME_FRAGMENTS: tuple[str, ...] = (
    "search",
    "list",
    "get",
    "find",
    "read",
    "fetch",
    "lookup",
    "show",
    "inspect",
    "describe",
    "status",
    "view",
    "query",
    "peek",
    "head",
)


@dataclass(frozen=True)
class ToolCapabilities:
    """Advisory hints describing what a tool does. Consumed by policy layers.

    Modelled on the MCP ``ToolAnnotations`` spec
    (``destructiveHint``/``idempotentHint``/``readOnlyHint``/``openWorldHint``)
    so kernel tools, governed ToolSpecs, and externally-published MCP
    tools all carry the same vocabulary. These are *hints*, not enforcement:
    the actual gate is the ExecPolicy DSL, which consults them when no
    explicit rule matches a tool.

    Attributes:
        is_destructive: Tool mutates external state in non-trivial ways
            (e.g. deletes files, sends emails, posts to an API).
        is_idempotent: Repeated calls with the same args produce the
            same observable effect — safe to retry.
        is_read_only: Never mutates state; safe to invoke speculatively
            for previews, plans, or caching.
        is_open_world: Interacts with services outside the local machine
            (network, third-party APIs). Affects sandbox/offline modes.
    """

    is_destructive: bool = False
    is_idempotent: bool = True
    is_read_only: bool = False
    is_open_world: bool = False

    # ------------------------------------------------------------------
    # Factory presets — keep narrow; the four bools cover every case.
    # ------------------------------------------------------------------

    @classmethod
    def safe_read(cls) -> ToolCapabilities:
        """Local, idempotent, read-only operation (e.g. ``vault.search``)."""
        return cls(
            is_destructive=False,
            is_idempotent=True,
            is_read_only=True,
            is_open_world=False,
        )

    @classmethod
    def destructive_write(cls) -> ToolCapabilities:
        """Local mutation that is neither idempotent nor read-only.

        Used as the default for ``needs_approval=True`` tools and for the
        :class:`SafetyClass.DESTRUCTIVE` bucket.
        """
        return cls(
            is_destructive=True,
            is_idempotent=False,
            is_read_only=False,
            is_open_world=False,
        )

    @classmethod
    def local_write(cls) -> ToolCapabilities:
        """Mutates *local* state only; non-idempotent but not destructive.

        Used for :class:`SafetyClass.LOCAL_WRITE` (e.g. ``vault.write``).
        """
        return cls(
            is_destructive=False,
            is_idempotent=False,
            is_read_only=False,
            is_open_world=False,
        )

    @classmethod
    def network_read(cls) -> ToolCapabilities:
        """Idempotent read against a network resource (e.g. ``web.fetch``)."""
        return cls(
            is_destructive=False,
            is_idempotent=True,
            is_read_only=True,
            is_open_world=True,
        )

    @classmethod
    def network_write(cls) -> ToolCapabilities:
        """Non-idempotent network mutation (e.g. ``slack.post``)."""
        return cls(
            is_destructive=True,
            is_idempotent=False,
            is_read_only=False,
            is_open_world=True,
        )

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, bool]:
        """Return a plain-dict representation suitable for JSON/audit."""
        return {
            "is_destructive": self.is_destructive,
            "is_idempotent": self.is_idempotent,
            "is_read_only": self.is_read_only,
            "is_open_world": self.is_open_world,
        }

    def to_mcp_annotations(self) -> dict[str, bool]:
        """Return the MCP-spec ``annotations`` dict (camelCase keys).

        Wire format for the MCP ``ToolAnnotations`` type so SecondBrain's
        own MCP server can advertise capability hints to remote clients
        (Claude Code etc.) for approval-prompt rendering.
        """
        return {
            "destructiveHint": self.is_destructive,
            "readOnlyHint": self.is_read_only,
            "idempotentHint": self.is_idempotent,
            "openWorldHint": self.is_open_world,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ToolCapabilities:
        """Inverse of :meth:`to_dict`; tolerates missing keys (defaults applied)."""
        if not data:
            return cls()
        return cls(
            is_destructive=bool(data.get("is_destructive", False)),
            is_idempotent=bool(data.get("is_idempotent", True)),
            is_read_only=bool(data.get("is_read_only", False)),
            is_open_world=bool(data.get("is_open_world", False)),
        )

    @classmethod
    def from_mcp_annotations(cls, annotations: dict[str, Any] | None) -> ToolCapabilities:
        """Read MCP ``annotations`` (camelCase keys) into a ToolCapabilities.

        Missing hints are conservative defaults (matches the field defaults):
        a tool with no annotations is treated as a non-destructive, idempotent,
        non-read-only, closed-world operation. Only fields the server *explicitly*
        sets override the defaults — never invent richer claims than the MCP
        descriptor supports.
        """
        if not annotations:
            return cls()
        return cls(
            is_destructive=bool(annotations.get("destructiveHint", False)),
            is_idempotent=bool(annotations.get("idempotentHint", True)),
            is_read_only=bool(annotations.get("readOnlyHint", False)),
            is_open_world=bool(annotations.get("openWorldHint", False)),
        )

    @classmethod
    def from_safety_class(
        cls,
        safety_class: SafetyClass,
        *,
        idempotent: bool = True,
    ) -> ToolCapabilities:
        """Derive capabilities from a :class:`SafetyClass` + idempotency flag.

        Used by the toolspec → FunctionTool adapter so existing
        ToolSpec-based governed tools automatically grow a sensible
        ToolCapabilities without each call site having to author one
        explicitly. Callers may still override with an explicit value.
        """
        if safety_class is SafetyClass.READ_ONLY:
            return cls(
                is_destructive=False,
                is_idempotent=idempotent,
                is_read_only=True,
                is_open_world=False,
            )
        if safety_class is SafetyClass.LOCAL_WRITE:
            return cls(
                is_destructive=False,
                is_idempotent=idempotent,
                is_read_only=False,
                is_open_world=False,
            )
        if safety_class is SafetyClass.NETWORK:
            return cls(
                is_destructive=False,
                is_idempotent=idempotent,
                is_read_only=True,
                is_open_world=True,
            )
        if safety_class is SafetyClass.DESTRUCTIVE:
            return cls(
                is_destructive=True,
                is_idempotent=False,
                is_read_only=False,
                is_open_world=False,
            )
        # New SafetyClass values must explicitly add a mapping above; we
        # don't silently default to "destructive" because the existing
        # safety-class ladder is the contract — a missing branch is a bug.
        raise ValueError(f"Unknown safety class: {safety_class!r}")


def infer_capabilities_from_name(
    name: str,
    *,
    needs_approval: bool = False,
) -> ToolCapabilities:
    """Heuristic default for :func:`@tool` when the caller passes no capabilities.

    * ``needs_approval=True`` → :meth:`ToolCapabilities.destructive_write`
      (mirrors what the toolspec_adapter does for ``SafetyClass.DESTRUCTIVE``).
    * Otherwise, if *name* contains a read-operation fragment
      (``search``, ``list``, ``get``, ``find``, ``read``, ...) →
      :meth:`ToolCapabilities.safe_read`.
    * Otherwise → conservative default ``ToolCapabilities()``.

    Heuristic is deliberately tiny — for tools where the inference is wrong
    callers must pass ``capabilities=...`` explicitly. See
    ``brain/kernel/tools/`` for examples.
    """
    if needs_approval:
        return ToolCapabilities.destructive_write()
    lower = name.lower()
    for fragment in _READ_NAME_FRAGMENTS:
        if fragment in lower:
            return ToolCapabilities.safe_read()
    return ToolCapabilities()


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

    # Advisory capability hints. ``None`` means "derive from ``safety_class``
    # + ``idempotent``"; resolve via :meth:`resolved_capabilities`. Stored as
    # ``None`` rather than the derived default so equality across
    # legacy/new ToolSpecs remains predictable when the safety class flips.
    capabilities: ToolCapabilities | None = None

    # Wave 4C — sandbox preference for this tool. AUTO defers to the
    # ToolExecutor's policy (SafetyClass.DESTRUCTIVE in safe/strict
    # mode → wrap in platform sandbox). REQUIRE forces sandboxing
    # everywhere; FORBID disables it (tool needs host access).
    sandbox_preference: SandboxablePreference = SandboxablePreference.AUTO
    # Named profile picked from :mod:`brain.kernel.sandbox` factories
    # (``workspace_write`` / ``read_only`` / ``network_read``) when the
    # executor wraps the call. Authors can extend with custom names by
    # passing a :class:`SandboxProfile` through executor metadata.
    sandbox_profile_name: str = "workspace_write"

    # Pydantic v2: allow the frozen dataclass through model validation.
    model_config = {"arbitrary_types_allowed": True}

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

    def resolved_capabilities(self) -> ToolCapabilities:
        """Return the explicit capabilities, falling back to safety_class-derived defaults.

        Adapters and policy layers should call this instead of reading
        ``self.capabilities`` directly so a spec authored before the
        capability field landed still produces sensible hints.
        """
        if self.capabilities is not None:
            return self.capabilities
        return ToolCapabilities.from_safety_class(self.safety_class, idempotent=self.idempotent)

    def contract_payload(self) -> dict[str, Any]:
        """Return the stable contract fields covered by the tool fingerprint."""

        metadata = {
            key: self.metadata[key]
            for key in _CONTRACT_METADATA_KEYS
            if key in self.metadata and self.metadata[key] is not None
        }
        # NOTE: ToolCapabilities are *not* included in the fingerprint at the
        # v1 contract version — adding them would force every approved
        # baseline to re-approve as we backfill the field. They are advisory
        # hints consumed by the policy layer (which has its own audit trail);
        # capability changes will be added to the fingerprint at the next
        # contract-version bump (sb-tool-contract/v2).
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
