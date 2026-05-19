"""Versioned Pydantic contracts for durable agent runs.

These models describe the portable contract layer for Claude-Code-style agent
runs: task lifecycle, context budgets, permission decisions, checkpoints,
verification receipts, traces, and exported skill manifests. Runtime code can
adopt these shapes incrementally without replacing existing session stores.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

AGENT_RUN_CONTRACT_VERSION = "1.0"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _contract_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def _enum_value(value: Any) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    return str(value or "")


class AgentHarnessContractModel(BaseModel):
    """Base config for additive wire contracts.

    Unknown fields are ignored during validation so older consumers can accept
    newer additive payloads while generated JSON schemas remain explicit.
    """

    model_config = ConfigDict(
        extra="ignore",
        populate_by_name=True,
        str_strip_whitespace=True,
        validate_assignment=True,
    )


class AgentRunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    PAUSED = "paused"
    RECOVERING = "recovering"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentRunEngine(str, Enum):
    NATIVE = "native"
    CLAUDE = "claude"
    CODEX = "codex"
    EXTERNAL = "external"


class AgentRunnerKind(str, Enum):
    CHAT = "chat"
    AGENTIC = "agentic"
    BRIDGE = "bridge"
    TASK = "task"


class PermissionDecisionStatus(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"
    ESCALATE = "escalate"


class CheckpointType(str, Enum):
    STATE = "state"
    CONTINUITY = "continuity"
    APPROVAL = "approval"
    TOOL = "tool"
    COMPACTION = "compaction"
    RECOVERY = "recovery"
    FINAL = "final"


class CheckpointStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"
    SUPERSEDED = "superseded"
    FAILED = "failed"


class VerificationStatus(str, Enum):
    PASS = "pass"
    CONDITIONAL_PASS = "conditional_pass"
    FAIL = "fail"
    SKIPPED = "skipped"
    UNKNOWN = "unknown"


class ContextBudgetBucket(AgentHarnessContractModel):
    """Token budget and usage for one context source bucket."""

    name: str = Field(min_length=1)
    max_tokens: int = Field(default=0, ge=0)
    used_tokens: int = Field(default=0, ge=0)
    reserved_tokens: int = Field(default=0, ge=0)
    priority: int = 0
    overflow_policy: str = "compact"
    metadata: dict[str, Any] = Field(default_factory=dict)


class ContextBudget(AgentHarnessContractModel):
    """Budget contract for one agent run or resumable segment."""

    schema_version: Literal["1.0"] = AGENT_RUN_CONTRACT_VERSION
    budget_id: str = Field(default_factory=lambda: _contract_id("budget"))
    run_id: str | None = None
    model_context_window: int = Field(default=0, ge=0)
    max_input_tokens: int = Field(default=0, ge=0)
    used_input_tokens: int = Field(default=0, ge=0)
    reserved_output_tokens: int = Field(default=0, ge=0)
    max_output_tokens: int = Field(default=0, ge=0)
    max_tool_calls: int = Field(default=0, ge=0)
    used_tool_calls: int = Field(default=0, ge=0)
    max_wall_time_sec: int = Field(default=0, ge=0)
    elapsed_wall_time_sec: int = Field(default=0, ge=0)
    compaction_strategy: str = "auto"
    compaction_required: bool = False
    percent_used: float = Field(default=0.0, ge=0.0, le=100.0)
    buckets: list[ContextBudgetBucket] = Field(default_factory=list)
    preserved_refs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class PermissionDecision(AgentHarnessContractModel):
    """Normalized permission and approval decision for a run action."""

    schema_version: Literal["1.0"] = AGENT_RUN_CONTRACT_VERSION
    decision_id: str = Field(default_factory=lambda: _contract_id("perm"))
    run_id: str | None = None
    task_id: str | None = None
    action: str = Field(min_length=1)
    action_class: str = ""
    action_pattern: str = ""
    resource: str = ""
    permission_mode: str = ""
    approval_mode: str = ""
    decision: PermissionDecisionStatus = PermissionDecisionStatus.REQUIRE_APPROVAL
    approval_required: bool = True
    request_id: str | None = None
    actor: str = "agent"
    reason: str = ""
    constraints: list[str] = Field(default_factory=list)
    matched_rules: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utc_now)
    resolved_at: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Checkpoint(AgentHarnessContractModel):
    """Branchable run checkpoint suitable for resume and recovery."""

    schema_version: Literal["1.0"] = AGENT_RUN_CONTRACT_VERSION
    checkpoint_id: str = Field(default_factory=lambda: _contract_id("ckpt"))
    run_id: str
    session_id: str | None = None
    sequence: int = Field(default=0, ge=0)
    checkpoint_type: CheckpointType = CheckpointType.STATE
    status: CheckpointStatus = CheckpointStatus.READY
    summary: str = ""
    state: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: list[str] = Field(default_factory=list)
    artifact_refs: list[str] = Field(default_factory=list)
    permission_decision_refs: list[str] = Field(default_factory=list)
    parent_checkpoint_id: str | None = None
    source_event_id: int | None = None
    resume_cursor: str | None = None
    created_at: str = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class VerificationCheckSpec(AgentHarnessContractModel):
    """One planned check that can prove or reject run output."""

    check_id: str = Field(default_factory=lambda: _contract_id("vchk"))
    name: str = Field(min_length=1)
    description: str = ""
    command: str | None = None
    expected: str = ""
    required: bool = True
    evidence_refs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class VerificationPlan(AgentHarnessContractModel):
    """Verification work the agent intends to run before completion."""

    schema_version: Literal["1.0"] = AGENT_RUN_CONTRACT_VERSION
    plan_id: str = Field(default_factory=lambda: _contract_id("vplan"))
    run_id: str | None = None
    task_id: str
    goal: str = ""
    owner_role: str = "verifier"
    decision_right: str = "approve"
    checks: list[VerificationCheckSpec] = Field(default_factory=list)
    required_evidence: list[str] = Field(default_factory=list)
    success_criteria: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class VerificationCheckResult(AgentHarnessContractModel):
    """Result for one verification check."""

    name: str = Field(min_length=1)
    status: str = "unknown"
    details: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class VerificationResultBridge(AgentHarnessContractModel):
    """Run-level bridge for institutional VerificationResult payloads."""

    schema_version: Literal["1.0"] = AGENT_RUN_CONTRACT_VERSION
    result_id: str = Field(default_factory=lambda: _contract_id("vresult"))
    run_id: str | None = None
    plan_id: str | None = None
    task_id: str
    owner_role: str = "verifier"
    decision_right: str = "approve"
    status: VerificationStatus = VerificationStatus.UNKNOWN
    checks: list[VerificationCheckResult] = Field(default_factory=list)
    blocked_claims: list[str] = Field(default_factory=list)
    final_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    completed_at: str | None = None
    source_model: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_institutional_result(
        cls,
        result: Any,
        *,
        run_id: str | None = None,
        plan_id: str | None = None,
        completed_at: str | None = None,
    ) -> "VerificationResultBridge":
        """Convert ``brain.institutional.models.VerificationResult`` by shape."""

        checks = [
            VerificationCheckResult(
                name=str(getattr(check, "name", "")),
                status=_enum_value(getattr(check, "status", ""))
                or VerificationStatus.UNKNOWN.value,
                details=str(getattr(check, "details", "")),
            )
            for check in getattr(result, "checks", []) or []
        ]
        return cls(
            run_id=run_id,
            plan_id=plan_id,
            task_id=str(getattr(result, "task_id", "")),
            owner_role=_enum_value(getattr(result, "owner_role", "")) or "verifier",
            decision_right=_enum_value(getattr(result, "decision_right", "")) or "approve",
            status=_enum_value(getattr(result, "status", "")) or VerificationStatus.UNKNOWN,
            checks=checks,
            blocked_claims=[str(claim) for claim in getattr(result, "blocked_claims", []) or []],
            final_confidence=float(getattr(result, "final_confidence", 0.0) or 0.0),
            completed_at=completed_at,
            source_model="brain.institutional.models.VerificationResult",
        )


class SkillManifestExport(AgentHarnessContractModel):
    """Flattened, JSON-exportable skill manifest shape."""

    schema_version: Literal["1.0"] = AGENT_RUN_CONTRACT_VERSION
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(min_length=1, max_length=1024)
    version: str = "0.1.0"
    path: str = ""
    content_hash: str = ""
    mtime: float = 0.0
    triggers: list[str] = Field(default_factory=list)
    negative_triggers: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    trust_level: str = "local"
    safety_class: str = "standard"
    metadata: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_skill_manifest(cls, manifest: Any) -> "SkillManifestExport":
        """Convert ``brain.skills.models.SkillManifest`` without importing it."""

        frontmatter = getattr(manifest, "frontmatter", None)
        allowed_tools = list(getattr(frontmatter, "allowed_tools", []) or [])
        required_tools = list(getattr(manifest, "required_tools", []) or [])
        return cls(
            name=str(getattr(manifest, "name", "") or getattr(frontmatter, "name", "")),
            description=str(
                getattr(manifest, "description", "") or getattr(frontmatter, "description", "")
            ),
            version=str(getattr(frontmatter, "version", "0.1.0")),
            path=str(getattr(manifest, "path", "")),
            content_hash=str(getattr(manifest, "content_hash", "")),
            mtime=float(getattr(manifest, "mtime", 0.0) or 0.0),
            triggers=[str(item) for item in getattr(frontmatter, "triggers", []) or []],
            negative_triggers=[
                str(item) for item in getattr(frontmatter, "negative_triggers", []) or []
            ],
            allowed_tools=[str(item) for item in allowed_tools],
            required_tools=[str(item) for item in required_tools],
            trust_level=str(getattr(manifest, "trust_level", "") or "local"),
            safety_class=str(getattr(manifest, "safety_class", "") or "standard"),
            metadata=dict(getattr(frontmatter, "metadata", {}) or {}),
        )


class TaskContract(AgentHarnessContractModel):
    """Typed objective, controls, and success criteria for one agent task."""

    schema_version: Literal["1.0"] = AGENT_RUN_CONTRACT_VERSION
    contract_id: str = Field(default_factory=lambda: _contract_id("tcontract"))
    task_id: str = Field(default_factory=lambda: _contract_id("task"))
    task_type: str = "agent_turn"
    objective: str = Field(min_length=1)
    constraints: list[str] = Field(default_factory=list)
    risk_class: str = "low"
    allowed_tools: list[str] = Field(default_factory=list)
    approval_required: bool = False
    success_criteria: list[str] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    source_context_refs: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class TaskRun(AgentHarnessContractModel):
    """Portable lifecycle record for one durable agent task."""

    schema_version: Literal["1.0"] = AGENT_RUN_CONTRACT_VERSION
    run_id: str = Field(default_factory=lambda: _contract_id("run"))
    task_id: str = Field(default_factory=lambda: _contract_id("task"))
    session_id: str | None = None
    parent_run_id: str | None = None
    trace_id: str | None = None
    engine: AgentRunEngine = AgentRunEngine.NATIVE
    runner_kind: AgentRunnerKind = AgentRunnerKind.AGENTIC
    status: AgentRunStatus = AgentRunStatus.QUEUED
    title: str = ""
    goal: str = Field(min_length=1)
    cwd: str | None = None
    provider: str = ""
    model: str = ""
    agent_profile: str = ""
    task_contract: TaskContract | None = None
    context_budget: ContextBudget | None = None
    verification_plan: VerificationPlan | None = None
    verification_result: VerificationResultBridge | None = None
    skill_manifests: list[SkillManifestExport] = Field(default_factory=list)
    permission_decisions: list[PermissionDecision] = Field(default_factory=list)
    checkpoints: list[Checkpoint] = Field(default_factory=list)
    artifact_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)
    started_at: str | None = None
    ended_at: str | None = None
    error: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentRunTraceEvent(AgentHarnessContractModel):
    """One event in a portable agent-run trace."""

    event_id: str = Field(default_factory=lambda: _contract_id("evt"))
    event_type: str = Field(min_length=1)
    timestamp: str = Field(default_factory=_utc_now)
    run_id: str | None = None
    session_id: str | None = None
    checkpoint_id: str | None = None
    permission_decision_id: str | None = None
    status: str = ""
    summary: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)


class AgentRunTrace(AgentHarnessContractModel):
    """Inspection and replay trace for a durable agent run."""

    schema_version: Literal["1.0"] = AGENT_RUN_CONTRACT_VERSION
    trace_id: str = Field(default_factory=lambda: _contract_id("trace"))
    run_id: str
    session_id: str | None = None
    task_run: TaskRun | None = None
    task_contract: TaskContract | None = None
    context_budget: ContextBudget | None = None
    permission_decisions: list[PermissionDecision] = Field(default_factory=list)
    checkpoints: list[Checkpoint] = Field(default_factory=list)
    verification_plan: VerificationPlan | None = None
    verification_result: VerificationResultBridge | None = None
    events: list[AgentRunTraceEvent] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)
