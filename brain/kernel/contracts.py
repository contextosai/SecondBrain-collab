"""Kernel contracts — Pydantic v2 models for ToolSpec, ToolResult, and friends.

These are the stable data contracts the kernel uses for tool governance,
provenance, and error taxonomy.  Agents and adapters implement these contracts;
the kernel enforces them.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from brain.kernel.sandbox import SandboxablePreference

# Tool execution budget.
#
# The previous default was 5s with a 60s ceiling, chosen for cheap local tools.
# That is below the floor of model inference: SecondBrain runs model-backed
# tools, and one local generation on a small model measures several seconds,
# with larger models and loaded hardware well past that. With a 5s budget
# `sb ask --provider ollama` could not complete a synthesis at all -- it
# reported "[LLM unavailable: Tool execution exceeded timeout of 5000ms.]" and
# fell back to listing context, with no answer.
#
# The budget must accommodate the slowest sanctioned backend, and a local model
# is a first-class backend here. Raising it does not make cheap tools slower; it
# only delays how quickly a genuinely stuck one is cut off. Operators who want
# the tighter bound back can set SB_TOOL_TIMEOUT_MS.
DEFAULT_TOOL_TIMEOUT_MS = 120_000
MIN_TOOL_TIMEOUT_MS = 100
MAX_TOOL_TIMEOUT_MS = 600_000


def default_tool_timeout_ms() -> int:
    """Default per-tool wall-clock budget, overridable via SB_TOOL_TIMEOUT_MS.

    An unparseable or out-of-range override falls back to the default rather
    than raising, so a stray environment value cannot break tool registration.
    """
    raw = os.environ.get("SB_TOOL_TIMEOUT_MS")
    if raw is None or not raw.strip():
        return DEFAULT_TOOL_TIMEOUT_MS
    try:
        value = int(raw.strip())
    except ValueError:
        return DEFAULT_TOOL_TIMEOUT_MS
    if value < MIN_TOOL_TIMEOUT_MS or value > MAX_TOOL_TIMEOUT_MS:
        return DEFAULT_TOOL_TIMEOUT_MS
    return value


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


# ---------------------------------------------------------------------------
# Reversibility contracts
# ---------------------------------------------------------------------------
#
# Prevention (the ExecPolicy / sandbox / approvals layer) shrinks the *chance*
# of a bad action. Reversibility bounds its *cost* once committed:
#
#     expected_harm ≈ P(unintended) × blast_radius × recovery_cost
#
# A :class:`ReversalSpec` declared on a :class:`ToolSpec` says *how* (and
# whether) an action can be undone. At execution the ToolExecutor binds a
# typed :class:`MutationRef` — an executable recovery pointer, not a log
# breadcrumb — whose reversal args are captured *now* rather than
# reconstructed later. The actual compensation *execution* (Recovery Loop)
# is intentionally NOT here; it lands in the Recovery Loop. This module only declares,
# binds, and accounts.


class ReversalClass(str, Enum):
    """How a committed side-effect can be undone."""

    REVERSIBLE = "reversible"  # an exact inverse exists (unset flag, soft-delete)
    COMPENSABLE = "compensable"  # no exact inverse; equivalent state restorable (refund)
    IRREVERSIBLE = "irreversible"  # cannot be undone post-commit; gate or commit-hold


class RecoveryApprovalMode(str, Enum):
    """Approval regime for *running a compensation* — independent of the
    original action's approval mode. Reversing a refund can be *more*
    sensitive than issuing it. Kept a local enum so the kernel leaf does
    not import :mod:`brain.policies.approval_mode` upward.
    """

    AUTO = "auto"  # compensation may run as a governed network call
    HUMAN = "human"  # compensation requires a human signature
    DUAL_CONTROL = "dual_control"  # compensation requires two distinct approvers


class MutationState(str, Enum):
    """Lifecycle of a single committed mutation.

    This layer *sets* these states (PLANNED → COMMITTED → REVERSAL_AVAILABLE /
    REVERSAL_EXPIRED); the Recovery Loop *drives* the rest
    (COMPENSATING → COMPENSATED / COMPENSATION_FAILED / MANUAL_RESOLUTION).
    """

    PLANNED = "planned"
    PENDING_COMMIT = "pending_commit"
    COMMITTED = "committed"
    REVERSAL_AVAILABLE = "reversal_available"
    REVERSAL_EXPIRED = "reversal_expired"
    COMPENSATING = "compensating"
    COMPENSATED = "compensated"
    COMPENSATION_FAILED = "compensation_failed"
    MANUAL_RESOLUTION_REQUIRED = "manual_resolution_required"


class BlastRadius(BaseModel):
    """Per-run caps that bound damage *before* recovery even runs.

    ``None`` on any limit means "unbounded on that axis". Enforced by the
    ToolExecutor at claim time (``reversibility="enforce"``).
    """

    max_calls_per_run: int | None = None
    max_value_per_run: float | None = None
    max_subjects_per_run: int | None = None
    scope: Literal["single_subject", "tenant", "cross_tenant"] = "single_subject"


class ReversalVerification(BaseModel):
    """How a reversal confirms success — by *observation*, not by ``200 OK``.

    Consumed by the Recovery Loop; declared here so a tool author
    states the success contract alongside the reversal itself.
    """

    verify_capability: str = ""
    success_condition: str = ""
    max_attempts: int = Field(default=3, ge=1, le=10)


class ReversalSpec(BaseModel):
    """Declares how a tool's side-effect can be undone.

    Mandatory-in-spirit for side-effecting tools, but optional on the model
    so legacy specs keep validating; :meth:`ToolSpec.resolved_reversal`
    derives a conservative default from ``safety_class`` when unset. Kept out
    of the v1 contract fingerprint (see :meth:`ToolSpec.contract_payload`).
    """

    reversal_class: ReversalClass
    inverse_capability: str = ""  # tool_id of the exact inverse (REVERSIBLE)
    compensation_capability: str = ""  # tool_id of the compensator (COMPENSABLE)
    recovery_approval_mode: RecoveryApprovalMode = RecoveryApprovalMode.HUMAN
    recovery_policy_ref: str = ""
    commit_hold_ms: int | None = None  # pre-commit cancellation window
    reversal_window_ms: int | None = None  # post-commit recovery window
    requires_prior_value_capture: bool = False
    requires_external_handle: bool = False
    verification: ReversalVerification | None = None
    blast_radius: BlastRadius = Field(default_factory=BlastRadius)


class MutationRef(BaseModel):
    """A typed, executable pointer to recovery metadata, bound at execution.

    Unlike an opaque audit string, a MutationRef carries the *bound* reversal
    args and assumption refs captured at commit time, so the Recovery Loop
    never has to reconstruct intent from logs.
    """

    mutation_id: str = Field(default_factory=lambda: f"mut_{uuid4().hex[:16]}")
    original_call_id: str
    tool_id: str
    subject_ref: str = ""
    reversal_class: ReversalClass
    reversal_capability: str = ""  # inverse_capability or compensation_capability
    reversal_args: dict[str, Any] = Field(default_factory=dict)
    assumption_refs: list[str] = Field(default_factory=list)
    idempotency_key: str
    committed_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    reversal_expires_at: str = ""
    prior_value_hash: str = ""
    external_transaction_ref: str = ""
    state: MutationState = MutationState.COMMITTED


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

    # How this tool's side-effect can be undone. ``None`` means
    # "derive from ``safety_class``"; resolve via :meth:`resolved_reversal`.
    # Like ``capabilities``, kept out of the v1 contract fingerprint.
    reversal: ReversalSpec | None = None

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
    timeout_ms: int = Field(
        ge=MIN_TOOL_TIMEOUT_MS, le=MAX_TOOL_TIMEOUT_MS, default_factory=default_tool_timeout_ms
    )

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

    def resolved_reversal(self) -> ReversalSpec:
        """Return the explicit :class:`ReversalSpec`, or a conservative default.

        Mirrors :meth:`resolved_capabilities`: a spec authored before the
        reversal field landed still produces a sensible class derived from its
        ``safety_class``. Defaults are deliberately pessimistic — a
        DESTRUCTIVE tool with no declared reversal is treated as
        IRREVERSIBLE (gate it / commit-hold it), never silently undoable.
        """
        if self.reversal is not None:
            return self.reversal
        if self.safety_class is SafetyClass.READ_ONLY:
            # Reads have no side-effect to undo; reversible no-op.
            return ReversalSpec(reversal_class=ReversalClass.REVERSIBLE)
        if self.safety_class is SafetyClass.LOCAL_WRITE:
            # Local writes are checkpoint-restorable.
            return ReversalSpec(
                reversal_class=ReversalClass.REVERSIBLE,
                requires_prior_value_capture=True,
            )
        if self.safety_class is SafetyClass.NETWORK:
            # External effect with no declared inverse → assume compensable.
            return ReversalSpec(reversal_class=ReversalClass.COMPENSABLE)
        # DESTRUCTIVE (or any future class): irreversible until proven otherwise.
        return ReversalSpec(reversal_class=ReversalClass.IRREVERSIBLE)

    def contract_payload(self) -> dict[str, Any]:
        """Return the stable contract fields covered by the tool fingerprint."""

        metadata = {
            key: self.metadata[key]
            for key in _CONTRACT_METADATA_KEYS
            if key in self.metadata and self.metadata[key] is not None
        }
        # NOTE: ToolCapabilities and ReversalSpec are *not* included in the
        # fingerprint at the v1 contract version — adding them would force
        # every approved baseline to re-approve as we backfill the fields.
        # They are advisory/recovery metadata consumed by the policy and
        # reversibility layers (which have their own audit trails); both will
        # be folded into the fingerprint at the next contract-version bump
        # (sb-tool-contract/v2).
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

    # Reversibility (Survival Layer) — typed recovery pointers bound at commit time
    # by the ToolExecutor when reversibility tracking is enabled. Empty for
    # read-only / reversible-no-op tools and whenever tracking is off.
    mutation_refs: list[MutationRef] = Field(default_factory=list)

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
