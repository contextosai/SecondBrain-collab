"""Typed platform runtime envelopes."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


class ErrorEnvelope(BaseModel):
    """Machine-actionable runtime error envelope."""

    code: str
    message: str
    retryable: bool
    details: dict[str, Any] = Field(default_factory=dict)


class Citation(BaseModel):
    """Provenance envelope attached to every memory-bearing Memory API response.

    This is the Memory API's brand promise: callers can audit every claim back
    to the chunk that produced it. Returned on memory recall, context packs,
    grounded answers, decision records, meeting extracts, and open loops.
    """

    chunk_hash: str = Field(
        description="Content-addressed chunk identity (16-hex-char truncated sha256). "
        "Stable across re-ingests of identical content within the same source path.",
    )
    source_path: str = Field(description="Absolute path under the workspace vault.")
    anchor: str | None = Field(
        default=None, description="Heading or section anchor within source_path."
    )
    text_span: str | None = Field(default=None, description="Literal quoted evidence text.")
    score: float | None = Field(
        default=None, ge=0.0, le=1.0, description="Retrieval confidence in [0, 1]."
    )
    retrieved_at: str = Field(description="ISO 8601 UTC timestamp.")


def compute_chunk_hash(source_path: str, content: str, anchor: str | None = None) -> str:
    """Compute a 16-hex-char chunk hash matching brain.ingest.chunker convention.

    Used for fallback paths (keyword-only search results, ad-hoc citations)
    where no pre-computed chunk_hash exists. Vector results pull the stored
    chunk_hash from metadata instead.
    """
    payload = "\x1f".join([str(source_path), anchor or "", content.strip()])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def now_iso() -> str:
    """Current UTC time as ISO 8601 string with 'Z' suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ContextBlock(BaseModel):
    block_id: str
    bucket: Literal["business", "policy", "tool", "evidence", "memory", "session"]
    content: str
    priority: int = 0
    provenance_refs: list[str] = Field(default_factory=list)


class PolicyManifestEntry(BaseModel):
    bundle_id: str
    rule_ids: list[str] = Field(default_factory=list)


class EvidenceManifestEntry(BaseModel):
    evidence_id: str
    source_id: str
    hash: str


class ToolManifestEntry(BaseModel):
    adapter_id: str
    capabilities: list[str] = Field(default_factory=list)
    constraints: dict[str, Any] = Field(default_factory=dict)
    capability_metadata: dict[str, dict[str, Any]] = Field(default_factory=dict)


class RuntimeControls(BaseModel):
    must_refuse: list[str] = Field(default_factory=list)
    must_escalate: list[str] = Field(default_factory=list)
    approval_gates_active: list[str] = Field(default_factory=list)
    redaction_rules_active: list[str] = Field(default_factory=list)


class BudgetReport(BaseModel):
    total: int
    used: int = 0
    by_bucket_used: dict[str, int] = Field(default_factory=dict)
    by_bucket_budget: dict[str, int] = Field(default_factory=dict)
    dropped_block_ids: list[str] = Field(default_factory=list)
    truncated_buckets: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CompiledPrompt(BaseModel):
    system: str
    developer: str = ""
    task: str
    context_blocks: list[ContextBlock] = Field(default_factory=list)


class CompilerManifests(BaseModel):
    policy_manifest: list[PolicyManifestEntry] = Field(default_factory=list)
    evidence_manifest: list[EvidenceManifestEntry] = Field(default_factory=list)
    tool_manifest: list[ToolManifestEntry] = Field(default_factory=list)


class ContextLedger(BaseModel):
    """Replay-oriented summary of what the compiler selected for this request."""

    pack_id: str = ""
    intent: str = ""
    request_id: str = ""
    session_id: str | None = None
    policy_rule_ids: list[str] = Field(default_factory=list)
    tool_capabilities: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    memory_block_ids: list[str] = Field(default_factory=list)
    dropped_block_ids: list[str] = Field(default_factory=list)
    budget_used_by_bucket: dict[str, int] = Field(default_factory=dict)
    budget_warnings: list[str] = Field(default_factory=list)
    context_snapshot_hash: str = ""


class CompilerOutputEnvelope(BaseModel):
    compiled_prompt: CompiledPrompt
    manifests: CompilerManifests
    runtime_controls: RuntimeControls
    budget_report: BudgetReport
    context_ledger: ContextLedger = Field(default_factory=ContextLedger)


class CompilerErrorEnvelope(BaseModel):
    error: ErrorEnvelope


class ToolManagerConstraints(BaseModel):
    allow: bool
    arg_schema: str | None = None
    idempotency_key: str | None = None
    timeout_ms: int | None = Field(default=None, ge=1)


class ToolManagerRequestEnvelope(BaseModel):
    tool_id: str
    args: dict[str, Any] = Field(default_factory=dict)
    constraints: ToolManagerConstraints
    correlation_id: str | None = None


class ToolManagerSuccessEnvelope(BaseModel):
    tool_id: str
    status: Literal["success", "rejected", "failed"]
    output: dict[str, Any] = Field(default_factory=dict)
    transcript_id: str | None = None


class ToolManagerErrorEnvelope(BaseModel):
    error: ErrorEnvelope


ApprovalModeValue = Literal["read_only", "local_write", "network", "delegated", "destructive"]


class ToolCallEnvelope(BaseModel):
    """Auditable envelope for a governed capability invocation."""

    envelope_version: Literal["contextos.tool_call.v1"] = "contextos.tool_call.v1"
    tool_call_id: str
    run_id: str
    trace_id: str
    session_id: str | None = None
    capability_id: str
    args: dict[str, Any] = Field(default_factory=dict)
    principal_chain: list[dict[str, Any]] = Field(default_factory=list)
    approval_mode_requested: ApprovalModeValue
    approval_mode_effective: ApprovalModeValue
    approval_mode_highest: ApprovalModeValue
    policy_decision_id: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    idempotency_key: str | None = None
    auth_ref: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ToolResultEnvelope(BaseModel):
    """Auditable envelope for a governed capability result."""

    envelope_version: Literal["contextos.tool_result.v1"] = "contextos.tool_result.v1"
    tool_call_id: str
    run_id: str
    trace_id: str
    session_id: str | None = None
    capability_id: str
    status: Literal["ok", "error", "paused", "completed", "failed", "rejected", "blocked"]
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    artifacts: list[str] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    mutations: list[str] = Field(default_factory=list)
    risk_tags: list[str] = Field(default_factory=list)
    policy_decision_id: str | None = None
    latency_ms: int = Field(default=0, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class OrchestratorRequestEnvelope(BaseModel):
    compiled_prompt: dict[str, Any]
    manifests: dict[str, Any]
    runtime_controls: dict[str, Any]


class OrchestratorToolCall(BaseModel):
    tool_id: str
    status: Literal["success", "failed", "rejected"]


class OrchestratorDecision(BaseModel):
    decision_id: str
    result: Literal["allow", "deny", "escalate"]


class OrchestratorSuccessEnvelope(BaseModel):
    plan: list[str] = Field(default_factory=list)
    tool_calls: list[OrchestratorToolCall] = Field(default_factory=list)
    decision_log: list[OrchestratorDecision] = Field(default_factory=list)
    response: dict[str, Any] = Field(default_factory=dict)


class HandoffEnvelope(BaseModel):
    queue: str
    sla_minutes: int = Field(ge=1)


class OrchestratorPausedEnvelope(BaseModel):
    status: Literal["paused"]
    reason: Literal["approval_required"]
    approval_gate: str
    handoff: HandoffEnvelope


class OrchestratorErrorEnvelope(BaseModel):
    error: ErrorEnvelope


class ObservabilityRequestEnvelope(BaseModel):
    request_id: str
    events: list[str] = Field(default_factory=list)
    manifests: dict[str, Any] = Field(default_factory=dict)


class ObservabilityMetrics(BaseModel):
    latency_ms: float = Field(ge=0)


class ObservabilitySuccessEnvelope(BaseModel):
    trace_id: str
    artifact_ids: list[str] = Field(default_factory=list)
    metrics: ObservabilityMetrics | None = None


class ObservabilityErrorEnvelope(BaseModel):
    error: ErrorEnvelope


# ── Context Injection Envelopes ──────────────────────────────────────────────


class PackRef(BaseModel):
    """Reference to a compiled pack (by type + version + opaque URI)."""

    pack_type: str
    version: str = "1.0.0"
    ref: str
    ttl_s: int = Field(ge=0, default=3600)


class ContextEnvelope(BaseModel):
    """Pack-reference envelope produced by the compiler, consumed by the injector.

    Packs are referenced (not inlined): the injector resolves refs via a
    pack store to get actual pack data for rendering.
    """

    envelope_id: str
    purpose: Literal["support", "planning", "marketing"]
    user_sid: str = ""
    created_at: str = ""
    packs: list[PackRef] = Field(default_factory=list)
    lineage_ref: str = ""
