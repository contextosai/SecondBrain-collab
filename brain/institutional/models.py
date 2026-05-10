"""Typed institutional control-plane contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ReasoningMode(str, Enum):
    FAST_PATH = "fast_path"
    DELIBERATIVE = "deliberative"
    RECURSIVE = "recursive"


class AgentRole(str, Enum):
    ORCHESTRATOR = "orchestrator"
    PLANNER = "planner"
    RESEARCHER = "researcher"
    SYNTHESIZER = "synthesizer"
    CRITIC = "critic"
    VERIFIER = "verifier"
    MEMORY_STEWARD = "memory_steward"
    POLICY_GUARD = "policy_guard"
    EXECUTOR = "executor"


class DecisionRight(str, Enum):
    PROPOSE = "propose"
    CHALLENGE = "challenge"
    APPROVE = "approve"
    EXECUTE = "execute"
    PERSIST = "persist"


class ReconciliationStatus(str, Enum):
    NONE = "none"
    PENDING = "pending"
    RECONCILED = "reconciled"
    ESCALATED = "escalated"


class VerificationStatus(str, Enum):
    PASS = "pass"
    CONDITIONAL_PASS = "conditional_pass"
    FAIL = "fail"


class PolicyDecisionStatus(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class RunGraphNodeKind(str, Enum):
    ROLE = "role"
    STEP = "step"
    APPROVAL = "approval"
    MEMORY = "memory"
    SYNTHESIS = "synthesis"


class RunGraphNodeStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    FAILED = "failed"
    SKIPPED = "skipped"


class RunBudgetScope(BaseModel):
    max_depth: int = Field(default=2, ge=0)
    max_tokens: int = Field(default=12_000, ge=0)
    max_tool_calls: int = Field(default=8, ge=0)
    max_wall_time_sec: int = Field(default=20, ge=0)
    memory_write_scope: str = "none"
    allow_external_side_effects: bool = False


class TaskPlanSubtask(BaseModel):
    id: str
    description: str
    owner_role: AgentRole
    dependencies: list[str] = Field(default_factory=list)
    success_criteria: list[str] = Field(default_factory=list)


class TaskPlan(BaseModel):
    task_id: str
    goal: str
    mode: ReasoningMode = ReasoningMode.DELIBERATIVE
    owner_role: AgentRole = AgentRole.PLANNER
    decision_right: DecisionRight = DecisionRight.PROPOSE
    subtasks: list[TaskPlanSubtask] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)
    budget: RunBudgetScope = Field(default_factory=RunBudgetScope)
    uncertainty: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    reconciliation_status: ReconciliationStatus = ReconciliationStatus.NONE


class EvidenceSource(BaseModel):
    source_id: str
    kind: str
    citation: str
    relevance: float = Field(default=0.0, ge=0.0, le=1.0)
    reliability: float = Field(default=0.0, ge=0.0, le=1.0)
    snippet: str = ""


class EvidenceContradiction(BaseModel):
    claim: str
    source_a: str
    source_b: str
    notes: str = ""


class EvidenceBundle(BaseModel):
    task_id: str
    claims_needed: list[str] = Field(default_factory=list)
    sources: list[EvidenceSource] = Field(default_factory=list)
    contradictions: list[EvidenceContradiction] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class SupportingClaim(BaseModel):
    claim: str
    backed_by: list[str] = Field(default_factory=list)


class DraftResult(BaseModel):
    task_id: str
    answer: str
    supporting_claims: list[SupportingClaim] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    followups: list[str] = Field(default_factory=list)


class ChallengeIssue(BaseModel):
    severity: str
    type: str
    description: str
    affected_claims: list[str] = Field(default_factory=list)
    recommended_fix: str = ""


class ChallengeReport(BaseModel):
    task_id: str
    owner_role: AgentRole = AgentRole.CRITIC
    decision_right: DecisionRight = DecisionRight.CHALLENGE
    issues: list[ChallengeIssue] = Field(default_factory=list)


class VerificationCheck(BaseModel):
    name: str
    status: str
    details: str = ""


class VerificationResult(BaseModel):
    task_id: str
    owner_role: AgentRole = AgentRole.VERIFIER
    decision_right: DecisionRight = DecisionRight.APPROVE
    status: VerificationStatus
    checks: list[VerificationCheck] = Field(default_factory=list)
    blocked_claims: list[str] = Field(default_factory=list)
    final_confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class MemoryWriteItem(BaseModel):
    statement: str
    memory_type: str
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    ttl: str = "P30D"
    provenance: list[str] = Field(default_factory=list)
    owner: AgentRole = AgentRole.MEMORY_STEWARD
    scope: str = "long_term"
    accepted_by: list[str] = Field(default_factory=list)
    challenged_by: list[str] = Field(default_factory=list)
    last_verified_at: str | None = None
    requires_user_approval: bool = True


class MemoryWriteProposal(BaseModel):
    task_id: str
    owner_role: AgentRole = AgentRole.MEMORY_STEWARD
    decision_right: DecisionRight = DecisionRight.PERSIST
    items: list[MemoryWriteItem] = Field(default_factory=list)


class PolicyDecision(BaseModel):
    task_id: str
    action: str
    status: PolicyDecisionStatus
    reason: str
    constraints: list[str] = Field(default_factory=list)
    precedent_refs: list[str] = Field(default_factory=list)
    owner_role: AgentRole = AgentRole.POLICY_GUARD
    decision_right: DecisionRight = DecisionRight.APPROVE


class RunGraphNode(BaseModel):
    node_id: str
    label: str
    kind: RunGraphNodeKind
    owner_role: AgentRole
    status: RunGraphNodeStatus = RunGraphNodeStatus.PENDING
    detail: dict[str, Any] = Field(default_factory=dict)


class RunGraphEdge(BaseModel):
    source: str
    target: str
    relationship: str = "depends_on"


class RunGraph(BaseModel):
    run_graph_id: str = Field(default_factory=lambda: f"rg_{uuid4().hex[:12]}")
    task_id: str
    mode: ReasoningMode = ReasoningMode.DELIBERATIVE
    owner_role: AgentRole = AgentRole.ORCHESTRATOR
    approval_gate: str | None = None
    budget_scope: RunBudgetScope = Field(default_factory=RunBudgetScope)
    evidence_refs: list[str] = Field(default_factory=list)
    challenge_refs: list[str] = Field(default_factory=list)
    verification_refs: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    reconciliation_status: ReconciliationStatus = ReconciliationStatus.NONE
    nodes: list[RunGraphNode] = Field(default_factory=list)
    edges: list[RunGraphEdge] = Field(default_factory=list)


class InstitutionalMemoryRecord(BaseModel):
    record_id: str = Field(default_factory=lambda: f"inst_{uuid4().hex[:12]}")
    statement: str
    memory_type: str = "institutional"
    owner: AgentRole = AgentRole.MEMORY_STEWARD
    scope: str = "institution"
    provenance: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    accepted_by: list[str] = Field(default_factory=list)
    challenged_by: list[str] = Field(default_factory=list)
    last_verified_at: str | None = None
    ttl: str | None = None
    protocol_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RoleProtocolRule(BaseModel):
    role: AgentRole
    decision_rights: list[DecisionRight] = Field(default_factory=list)
    may_execute_side_effects: bool = False
    may_approve: bool = False
    may_persist_memory: bool = False
    memory_types: list[str] = Field(default_factory=list)
    may_alter_evidence: bool = False


class RoleProtocol(BaseModel):
    protocol_id: str
    description: str = ""
    created_at: str = Field(default_factory=_utc_now)
    rules: list[RoleProtocolRule] = Field(default_factory=list)


class RoleProtocolSet(BaseModel):
    version: int = 1
    default_protocol_id: str = "constitutional_society_v1"
    protocols: list[RoleProtocol] = Field(default_factory=list)


class InstitutionalRunArtifacts(BaseModel):
    protocol_id: str
    surface: str
    shadow_mode: bool = True
    mode: ReasoningMode
    task_plan: TaskPlan
    evidence_bundle: EvidenceBundle
    draft_result: DraftResult
    challenge_report: ChallengeReport
    verification_result: VerificationResult
    memory_write_proposal: MemoryWriteProposal
    policy_decisions: list[PolicyDecision] = Field(default_factory=list)
    run_graph: RunGraph
