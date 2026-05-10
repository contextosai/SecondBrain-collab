"""Shared runtime contracts for tool results, artifacts, and budgets.

``RunContext`` is owned by :mod:`brain.kernel.run_context` and must be imported
from ``brain.kernel``; this module no longer re-exports it.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

CANONICAL_RUNTIME_EVENT_TYPES: tuple[str, ...] = (
    "turn_start",
    "tool_selected",
    "tool_call",
    "tool_outcome",
    "policy_decision",
    "plan_artifact",
    "plan_applied",
    "checkpoint",
    "approval_required",
    "final_response",
    "failure",
)

CHAT_STREAM_EVENT_TYPES: tuple[str, ...] = (
    "session",
    "session_state",
    "session_checkpoint",
    "policy_decision",
    "plan_artifact",
    "plan_applied",
    "hook_event",
    "sandbox_notice",
    "transport_diagnostic",
    "loop_warning",
    "subagent_event",
    "turn_start",
    "turn_start_tools",
    "token",
    "response",
    "thinking",
    "reflection",
    "tool_call",
    "tool_result",
    "tool_outcome",
    "tool_batch",
    "tool_selected",
    "tool_validation_error",
    "context_warning",
    "context_compacted",
    "step_progress",
    "usage",
    "retrieval",
    "antahkarana",
    "approval_required",
    "approval_applied",
    "turn_end",
    "completed",
    "error",
)


@dataclass(frozen=True)
class RuntimeEventRecord:
    """Stable read-model event used across chat, sessions, gateway, and quality."""

    event_type: str
    surface: str
    session_id: str | None = None
    turn_id: str | None = None
    trace_id: str | None = None
    status: str = ""
    subject: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: str = ""
    source_event_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "surface": self.surface,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "trace_id": self.trace_id,
            "status": self.status,
            "subject": self.subject,
            "payload": dict(self.payload),
            "timestamp": self.timestamp,
            "source_event_id": self.source_event_id,
        }


@dataclass(frozen=True)
class ContextProvenanceRecord:
    """Stable provenance record for context compiler and answer-citation surfaces."""

    source_uri: str
    source_path: str
    source_type: str
    anchor: str = ""
    score: float = 0.0
    retrieval_mode: str = ""
    promotion_state: str = ""
    memory_category: str | None = None
    citation_anchor: str | None = None
    source_hash: str | None = None
    freshness_status: str = "unknown"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_uri": self.source_uri,
            "source_path": self.source_path,
            "source_type": self.source_type,
            "anchor": self.anchor,
            "score": self.score,
            "retrieval_mode": self.retrieval_mode,
            "promotion_state": self.promotion_state,
            "memory_category": self.memory_category,
            "citation_anchor": self.citation_anchor,
            "source_hash": self.source_hash,
            "freshness_status": self.freshness_status,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ProviderCapability:
    """Provider capability row exposed through CLI/JSON and settings UIs."""

    provider: str
    family: str
    default_model: str | None = None
    streaming: bool = False
    tool_calls: bool = False
    structured_output: bool = False
    model_discovery: bool = False
    embeddings: bool = False
    local_offline: bool = False
    api_key_required: bool = False
    setup_requirements: dict[str, Any] = field(default_factory=dict)
    capabilities: dict[str, str] = field(default_factory=dict)
    limits: dict[str, Any] = field(default_factory=dict)
    limitations: list[str] = field(default_factory=list)
    name: str | None = None
    configured: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        configured = self.configured
        if configured is None:
            configured = bool(self.setup_requirements.get("ready", False))
        return {
            "name": self.name or self.provider,
            "provider": self.provider,
            "family": self.family,
            "default_model": self.default_model,
            "configured": configured,
            "streaming": self.streaming,
            "tool_calls": self.tool_calls,
            "structured_output": self.structured_output,
            "model_discovery": self.model_discovery,
            "embeddings": self.embeddings,
            "local_offline": self.local_offline,
            "api_key_required": self.api_key_required,
            "setup_requirements": dict(self.setup_requirements),
            "capabilities": dict(self.capabilities),
            "limits": dict(self.limits),
            "limitations": list(self.limitations),
        }


@dataclass(frozen=True)
class PolicySimulationResult:
    """Dry-run policy decision for commands, tools, and action classes."""

    input_kind: str
    action_class: str
    approval_mode: str
    decision: str
    approval_required: bool
    reasons: list[str] = field(default_factory=list)
    matched_patterns: list[str] = field(default_factory=list)
    input: dict[str, Any] = field(default_factory=dict)
    simulation_id: str | None = None
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "simulation_id": self.simulation_id,
            "input_kind": self.input_kind,
            "action_class": self.action_class,
            "approval_mode": self.approval_mode,
            "decision": self.decision,
            "approval_required": self.approval_required,
            "reasons": list(self.reasons),
            "matched_patterns": list(self.matched_patterns),
            "input": dict(self.input),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ApprovalLedgerRecord:
    """Cross-surface approval audit projection."""

    request_id: str
    source_surface: str
    action_pattern: str = ""
    action_class: str = ""
    actor: str = ""
    decision: str = ""
    rationale: str | None = None
    session_id: str | None = None
    run_id: str | None = None
    trace_id: str | None = None
    created_at: str = ""
    resolved_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "source_surface": self.source_surface,
            "action_pattern": self.action_pattern,
            "action_class": self.action_class,
            "actor": self.actor,
            "decision": self.decision,
            "rationale": self.rationale,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "created_at": self.created_at,
            "resolved_at": self.resolved_at,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ReplayEvidenceLink:
    """Evidence link from a replay case back to the run that produced it."""

    replay_case_id: str
    source_quality_run_id: str
    trace_id: str | None = None
    session_id: str | None = None
    failure_signatures: list[str] = field(default_factory=list)
    eval_run_id: str | None = None
    promotion_state: str = "proposed"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "replay_case_id": self.replay_case_id,
            "source_quality_run_id": self.source_quality_run_id,
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "failure_signatures": list(self.failure_signatures),
            "eval_run_id": self.eval_run_id,
            "promotion_state": self.promotion_state,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ArtifactRef:
    """Normalized runtime artifact reference."""

    path: str
    label: str = ""
    media_type: str = "application/octet-stream"
    exists: bool = True
    size_bytes: int = 0
    sha256: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "label": self.label,
            "media_type": self.media_type,
            "exists": self.exists,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "metadata": dict(self.metadata),
        }


@dataclass
class ToolCallBudget:
    """Mutable shared tool-call budget for a delegated runtime scope."""

    max_tool_calls: int
    tool_calls_used: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def claim(self) -> bool:
        with self._lock:
            if self.tool_calls_used >= self.max_tool_calls:
                return False
            self.tool_calls_used += 1
            return True

    def remaining(self) -> int:
        with self._lock:
            return max(0, self.max_tool_calls - self.tool_calls_used)


@dataclass
class DelegationBudget:
    """Shared delegation allowance for recursive child runs."""

    max_tool_calls: int
    delegated_tool_calls_used: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def claim(self, requested_tool_calls: int) -> bool:
        amount = max(0, int(requested_tool_calls))
        with self._lock:
            if self.delegated_tool_calls_used + amount > self.max_tool_calls:
                return False
            self.delegated_tool_calls_used += amount
            return True

    def remaining(self) -> int:
        with self._lock:
            return max(0, self.max_tool_calls - self.delegated_tool_calls_used)


@dataclass
class ToolResult:
    """Normalized runtime contract for tool execution results."""

    tool_name: str
    status: str
    output: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    artifacts: list[str] = field(default_factory=list)
    artifact_refs: list[ArtifactRef] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    mutations: list[str] = field(default_factory=list)
    risk_tags: list[str] = field(default_factory=list)
    followup_questions: list[str] = field(default_factory=list)
    telemetry: dict[str, Any] = field(default_factory=dict)

    def to_legacy_dict(self) -> dict[str, Any]:
        payload = dict(self.output)
        if self.error and "error" not in payload:
            payload["error"] = self.error
        return payload

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "status": self.status,
            "output": dict(self.output),
            "error": self.error,
            "artifacts": list(self.artifacts),
            "artifact_refs": [item.to_dict() for item in self.artifact_refs],
            "citations": list(self.citations),
            "mutations": list(self.mutations),
            "risk_tags": list(self.risk_tags),
            "followup_questions": list(self.followup_questions),
            "telemetry": dict(self.telemetry),
        }
