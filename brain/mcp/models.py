"""Canonical MCP contracts used by discovery, policy, execution, and CLI layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class CapabilityKind(str, Enum):
    TOOL = "tool"
    RESOURCE = "resource"
    PROMPT = "prompt"


class ApprovalScope(str, Enum):
    ONCE = "once"
    SESSION = "session"
    SERVER = "server"
    CAPABILITY = "capability"
    PROFILE = "profile"
    WORKSPACE = "workspace"


class ApprovalSource(str, Enum):
    USER = "user"
    POLICY = "policy"
    IMPORTED = "imported"
    MEMORY = "memory"


@dataclass(frozen=True)
class SafetyMeta:
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False
    external_side_effects: bool = False
    requires_confirmation: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "read_only": self.read_only,
            "destructive": self.destructive,
            "idempotent": self.idempotent,
            "open_world": self.open_world,
            "external_side_effects": self.external_side_effects,
            "requires_confirmation": self.requires_confirmation,
        }


@dataclass(frozen=True)
class AuthMeta:
    auth_mode: str = "none"
    token_env: str = ""
    scopes: tuple[str, ...] = ()
    secret_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "auth_mode": self.auth_mode,
            "token_env": self.token_env,
            "scopes": list(self.scopes),
            "secret_refs": list(self.secret_refs),
        }


@dataclass(frozen=True)
class CostMeta:
    latency_class: str = "medium"
    cost_class: str = "external_read"
    timeout_s: int = 30
    retries: int = 2

    @property
    def default_timeout_s(self) -> int:
        return self.timeout_s

    def to_dict(self) -> dict[str, Any]:
        return {
            "latency_class": self.latency_class,
            "cost_class": self.cost_class,
            "timeout_s": self.timeout_s,
            "default_timeout_s": self.default_timeout_s,
            "retries": self.retries,
        }


@dataclass(frozen=True)
class CanonicalCapability:
    provider: str
    name: str
    kind: CapabilityKind
    server_id: str = ""
    title: str | None = None
    description: str = ""
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    safety: SafetyMeta = field(default_factory=SafetyMeta)
    auth: AuthMeta = field(default_factory=AuthMeta)
    cost: CostMeta = field(default_factory=CostMeta)
    tags: tuple[str, ...] = ()
    raw_metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.server_id:
            object.__setattr__(self, "server_id", self.provider)

    @property
    def metadata(self) -> dict[str, Any]:
        return dict(self.raw_metadata)

    @property
    def qualified_name(self) -> str:
        return f"{self.server_id}:{self.name}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "server_id": self.server_id,
            "name": self.name,
            "qualified_name": self.qualified_name,
            "kind": self.kind.value,
            "title": self.title,
            "description": self.description,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "safety": self.safety.to_dict(),
            "auth": self.auth.to_dict(),
            "cost": self.cost.to_dict(),
            "tags": list(self.tags),
            "raw_metadata": dict(self.raw_metadata),
        }


@dataclass(frozen=True)
class RegisteredMCPServer:
    server_id: str
    transport: str
    protocol_version: str
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    auth_mode: str = "none"
    auth_token_env: str = ""
    enabled: bool = True
    trust_tier: str = "reviewed"
    allowed_kinds: tuple[str, ...] = ("tool", "resource", "prompt")
    allowed_capabilities: tuple[str, ...] = ()
    denied_capabilities: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    denied_tools: tuple[str, ...] = ()
    allowed_resources: tuple[str, ...] = ()
    denied_resources: tuple[str, ...] = ()
    allowed_prompts: tuple[str, ...] = ()
    denied_prompts: tuple[str, ...] = ()
    require_approval: tuple[str, ...] = ()
    auth_scope: tuple[str, ...] = ()
    secret_refs: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    policy_profile: str = "approved_write_with_approval"
    data_sensitivity: str = "standard"
    network_zone: str = "default"
    durable_ingestion_allowed: bool = True
    compile_on_read: bool = False
    prompt_exposure_allowed: bool = True
    max_payload_size: int = 500_000
    remote_concurrency_limit: int = 4
    keepalive_enabled: bool = True
    rate_limit_hint: str = ""
    cooldown_seconds: int = 60
    failure_threshold: int = 3
    timeout_s: int = 30
    retries: int = 2
    stdio_allowed_commands: tuple[str, ...] = ()
    manifest_digest: str = ""
    manifest_signature: str = ""
    sandbox_profile: str = "restricted"
    sandbox_cwd: str = ""
    client_consent: str = ""
    client_consent_required: bool = True

    def to_transport_config(self, *, headers: dict[str, str]) -> dict[str, Any]:
        transport = "streamable_http" if self.transport == "remote_http" else self.transport
        return {
            "name": self.server_id,
            "protocol": "mcp",
            "protocol_version": self.protocol_version,
            "transport": transport,
            "command": self.command,
            "args": list(self.args),
            "url": self.url,
            "headers": headers,
            "auth_token_env": self.auth_token_env or None,
            "enabled": self.enabled,
            "capabilities": ["tools", "resources", "prompts"],
            "stdio_allowed_commands": list(self.stdio_allowed_commands),
            "manifest_digest": self.manifest_digest,
            "manifest_signature": self.manifest_signature,
            "sandbox_profile": self.sandbox_profile,
            "sandbox_cwd": self.sandbox_cwd or None,
            "client_consent": self.client_consent,
            "client_consent_required": self.client_consent_required,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "transport": self.transport,
            "protocol_version": self.protocol_version,
            "command": self.command,
            "args": list(self.args),
            "url": self.url,
            "enabled": self.enabled,
            "trust_tier": self.trust_tier,
            "allowed_kinds": list(self.allowed_kinds),
            "allowed_capabilities": list(self.allowed_capabilities),
            "denied_capabilities": list(self.denied_capabilities),
            "allowed_tools": list(self.allowed_tools),
            "denied_tools": list(self.denied_tools),
            "allowed_resources": list(self.allowed_resources),
            "denied_resources": list(self.denied_resources),
            "allowed_prompts": list(self.allowed_prompts),
            "denied_prompts": list(self.denied_prompts),
            "require_approval": list(self.require_approval),
            "auth_mode": self.auth_mode,
            "auth_scope": list(self.auth_scope),
            "secret_refs": list(self.secret_refs),
            "tags": list(self.tags),
            "policy_profile": self.policy_profile,
            "data_sensitivity": self.data_sensitivity,
            "network_zone": self.network_zone,
            "durable_ingestion_allowed": self.durable_ingestion_allowed,
            "compile_on_read": self.compile_on_read,
            "prompt_exposure_allowed": self.prompt_exposure_allowed,
            "max_payload_size": self.max_payload_size,
            "remote_concurrency_limit": self.remote_concurrency_limit,
            "keepalive_enabled": self.keepalive_enabled,
            "rate_limit_hint": self.rate_limit_hint,
            "cooldown_seconds": self.cooldown_seconds,
            "failure_threshold": self.failure_threshold,
            "timeout_s": self.timeout_s,
            "retries": self.retries,
            "stdio_allowed_commands": list(self.stdio_allowed_commands),
            "manifest_digest": self.manifest_digest,
            "manifest_signature": self.manifest_signature,
            "sandbox_profile": self.sandbox_profile,
            "sandbox_cwd": self.sandbox_cwd,
            "client_consent": self.client_consent,
            "client_consent_required": self.client_consent_required,
        }


@dataclass(frozen=True)
class DiscoveryResult:
    server_id: str
    capabilities: tuple[CanonicalCapability, ...]
    errors: tuple[str, ...] = ()
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "capabilities": [item.to_dict() for item in self.capabilities],
            "errors": list(self.errors),
            "cached": self.cached,
        }


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    requires_confirmation: bool = False
    applied_rules: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "requires_confirmation": self.requires_confirmation,
            "applied_rules": list(self.applied_rules),
        }


@dataclass(frozen=True)
class ApprovalRequest:
    session_id: str
    server_id: str
    capability_name: str
    kind: CapabilityKind
    reason: str
    argument_preview: str
    side_effect_class: str
    transport: str = ""
    trust_tier: str = ""
    profile: str = ""
    workspace_id: str = ""
    safety_fingerprint: str = ""
    chosen_for: str = ""
    trace_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "server_id": self.server_id,
            "capability_name": self.capability_name,
            "kind": self.kind.value,
            "reason": self.reason,
            "argument_preview": self.argument_preview,
            "side_effect_class": self.side_effect_class,
            "transport": self.transport,
            "trust_tier": self.trust_tier,
            "profile": self.profile,
            "workspace_id": self.workspace_id,
            "safety_fingerprint": self.safety_fingerprint,
            "chosen_for": self.chosen_for,
            "trace_id": self.trace_id,
        }


@dataclass(frozen=True)
class ApprovalDecision:
    approved: bool
    scope: ApprovalScope = ApprovalScope.ONCE
    rationale: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "scope": self.scope.value,
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class ApprovalResolution:
    approved: bool
    scope: ApprovalScope
    cached: bool = False
    approval_id: str | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "scope": self.scope.value,
            "cached": self.cached,
            "approval_id": self.approval_id,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class CapabilityExposureResult:
    intent: str
    agent_profile: str
    selected: tuple[CanonicalCapability, ...]
    excluded: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "agent_profile": self.agent_profile,
            "selected": [item.to_dict() for item in self.selected],
            "excluded": [dict(item) for item in self.excluded],
        }


@dataclass(frozen=True)
class ApprovalConstraint:
    profile: str = ""
    workspace_id: str = ""
    action_fingerprint: str = ""
    safety_fingerprint: str = ""
    input_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "workspace_id": self.workspace_id,
            "action_fingerprint": self.action_fingerprint,
            "safety_fingerprint": self.safety_fingerprint,
            "input_summary": self.input_summary,
        }


@dataclass(frozen=True)
class ApprovalMemoryRecord:
    memory_id: str
    server_id: str
    capability_name: str
    decision: str
    scope: ApprovalScope
    transport: str
    trust_tier: str
    created_at: str
    created_by: ApprovalSource = ApprovalSource.USER
    rationale: str = ""
    expires_at: str | None = None
    revoked_at: str | None = None
    revoked_reason: str = ""
    profile: str = ""
    workspace_id: str = ""
    session_id: str = ""
    side_effect_class: str = ""
    input_constraint_summary: str = ""
    action_fingerprint: str = ""
    safety_fingerprint: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    use_count: int = 0
    last_used_at: str | None = None

    @property
    def active(self) -> bool:
        return not self.revoked_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "server_id": self.server_id,
            "capability_name": self.capability_name,
            "decision": self.decision,
            "scope": self.scope.value,
            "transport": self.transport,
            "trust_tier": self.trust_tier,
            "created_at": self.created_at,
            "created_by": self.created_by.value,
            "rationale": self.rationale,
            "expires_at": self.expires_at,
            "revoked_at": self.revoked_at,
            "revoked_reason": self.revoked_reason,
            "profile": self.profile,
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "side_effect_class": self.side_effect_class,
            "input_constraint_summary": self.input_constraint_summary,
            "action_fingerprint": self.action_fingerprint,
            "safety_fingerprint": self.safety_fingerprint,
            "metadata": dict(self.metadata),
            "use_count": self.use_count,
            "last_used_at": self.last_used_at,
        }


@dataclass(frozen=True)
class ApprovalRevocationRecord:
    memory_id: str
    revoked_at: str
    revoked_reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "revoked_at": self.revoked_at,
            "revoked_reason": self.revoked_reason,
        }


@dataclass(frozen=True)
class CapabilityUsageStats:
    qualified_name: str
    server_id: str
    capability_name: str
    invocation_count: int = 0
    success_count: int = 0
    failure_count: int = 0
    timeout_count: int = 0
    retry_count: int = 0
    exposure_count: int = 0
    approval_request_count: int = 0
    approval_reuse_count: int = 0
    approval_reject_count: int = 0
    policy_denial_count: int = 0
    compile_count: int = 0
    positive_feedback_count: int = 0
    negative_feedback_count: int = 0
    task_success_count: int = 0
    median_latency_ms: int = 0
    p95_latency_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "qualified_name": self.qualified_name,
            "server_id": self.server_id,
            "capability_name": self.capability_name,
            "invocation_count": self.invocation_count,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "timeout_count": self.timeout_count,
            "retry_count": self.retry_count,
            "exposure_count": self.exposure_count,
            "approval_request_count": self.approval_request_count,
            "approval_reuse_count": self.approval_reuse_count,
            "approval_reject_count": self.approval_reject_count,
            "policy_denial_count": self.policy_denial_count,
            "compile_count": self.compile_count,
            "positive_feedback_count": self.positive_feedback_count,
            "negative_feedback_count": self.negative_feedback_count,
            "task_success_count": self.task_success_count,
            "median_latency_ms": self.median_latency_ms,
            "p95_latency_ms": self.p95_latency_ms,
        }


@dataclass(frozen=True)
class CapabilityQualityScore:
    qualified_name: str
    server_id: str
    capability_name: str
    reliability_score: float
    usefulness_score: float
    safety_score: float
    friction_score: float
    efficiency_score: float
    composite_score: float
    explanation: tuple[str, ...] = ()
    stats: CapabilityUsageStats | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "qualified_name": self.qualified_name,
            "server_id": self.server_id,
            "capability_name": self.capability_name,
            "reliability_score": round(self.reliability_score, 2),
            "usefulness_score": round(self.usefulness_score, 2),
            "safety_score": round(self.safety_score, 2),
            "friction_score": round(self.friction_score, 2),
            "efficiency_score": round(self.efficiency_score, 2),
            "composite_score": round(self.composite_score, 2),
            "explanation": list(self.explanation),
            "stats": self.stats.to_dict() if self.stats is not None else None,
        }


@dataclass(frozen=True)
class ServerReputationScore:
    server_id: str
    reputation_score: float
    state: str
    reliability_score: float
    safety_score: float
    operator_burden_score: float
    explanation: tuple[str, ...] = ()
    capability_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "reputation_score": round(self.reputation_score, 2),
            "state": self.state,
            "reliability_score": round(self.reliability_score, 2),
            "safety_score": round(self.safety_score, 2),
            "operator_burden_score": round(self.operator_burden_score, 2),
            "explanation": list(self.explanation),
            "capability_count": self.capability_count,
        }


@dataclass(frozen=True)
class ExposureDecision:
    qualified_name: str
    score: float
    reasons: tuple[str, ...]
    exposed: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "qualified_name": self.qualified_name,
            "score": round(self.score, 2),
            "reasons": list(self.reasons),
            "exposed": self.exposed,
        }


@dataclass(frozen=True)
class GovernanceDecisionRecord:
    record_id: str
    decision_type: str
    target_id: str
    action: str
    rationale: str
    created_at: str
    revoked_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "decision_type": self.decision_type,
            "target_id": self.target_id,
            "action": self.action,
            "rationale": self.rationale,
            "created_at": self.created_at,
            "revoked_at": self.revoked_at,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class McpEvalScenario:
    name: str
    task: str
    agent_profile: str = "default"
    expected_capability: str = ""
    expected_server: str = ""
    requires_mcp: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "task": self.task,
            "agent_profile": self.agent_profile,
            "expected_capability": self.expected_capability,
            "expected_server": self.expected_server,
            "requires_mcp": self.requires_mcp,
        }


@dataclass(frozen=True)
class McpEvalResult:
    scenario: McpEvalScenario
    with_mcp_success: bool
    without_mcp_success: bool
    value_add: int
    selected_capabilities: tuple[str, ...] = ()
    variants: dict[str, bool] = field(default_factory=dict)
    recommendations: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario.to_dict(),
            "with_mcp_success": self.with_mcp_success,
            "without_mcp_success": self.without_mcp_success,
            "value_add": self.value_add,
            "selected_capabilities": list(self.selected_capabilities),
            "variants": dict(self.variants),
            "recommendations": list(self.recommendations),
        }


@dataclass(frozen=True)
class McpEvalRun:
    eval_run_id: str
    suite: str
    created_at: str
    results: tuple[McpEvalResult, ...]
    summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "eval_run_id": self.eval_run_id,
            "suite": self.suite,
            "created_at": self.created_at,
            "results": [item.to_dict() for item in self.results],
            "summary": dict(self.summary),
        }


@dataclass(frozen=True)
class McpOutcomeFeedback:
    feedback_id: str
    session_id: str
    task: str
    success: bool
    used_capabilities: tuple[str, ...] = ()
    notes: str = ""
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "feedback_id": self.feedback_id,
            "session_id": self.session_id,
            "task": self.task,
            "success": self.success,
            "used_capabilities": list(self.used_capabilities),
            "notes": self.notes,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class McpIntelligenceSnapshot:
    created_at: str
    capability_scores: tuple[CapabilityQualityScore, ...]
    server_scores: tuple[ServerReputationScore, ...]
    approval_stats: dict[str, int]
    feedback_summary: dict[str, int]
    recommendations: tuple[str, ...] = ()
    json_path: str | None = None
    markdown_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at,
            "capability_scores": [item.to_dict() for item in self.capability_scores],
            "server_scores": [item.to_dict() for item in self.server_scores],
            "approval_stats": dict(self.approval_stats),
            "feedback_summary": dict(self.feedback_summary),
            "recommendations": list(self.recommendations),
            "json_path": self.json_path,
            "markdown_path": self.markdown_path,
        }


@dataclass(frozen=True)
class CompiledContextArtifact:
    source_type: str
    server_id: str
    resource_uri: str
    title: str
    mime_type: str
    fetched_at: str
    content_hash: str
    refresh_policy: str
    canonical_text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)
    stored_path: str | None = None
    ingest_summary: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_type": self.source_type,
            "server_id": self.server_id,
            "resource_uri": self.resource_uri,
            "title": self.title,
            "mime_type": self.mime_type,
            "fetched_at": self.fetched_at,
            "content_hash": self.content_hash,
            "refresh_policy": self.refresh_policy,
            "canonical_text": self.canonical_text,
            "metadata": dict(self.metadata),
            "provenance": dict(self.provenance),
            "stored_path": self.stored_path,
            "ingest_summary": self.ingest_summary,
        }


@dataclass(frozen=True)
class ServerRuntimeState:
    server_id: str
    failure_count: int = 0
    cooldown_until: float = 0.0
    last_error: str = ""
    last_latency_ms: int = 0
    auth_ready: bool = True
    last_success_ts: str | None = None
    last_failure_ts: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "failure_count": self.failure_count,
            "cooldown_until": self.cooldown_until,
            "last_error": self.last_error,
            "last_latency_ms": self.last_latency_ms,
            "auth_ready": self.auth_ready,
            "last_success_ts": self.last_success_ts,
            "last_failure_ts": self.last_failure_ts,
        }


@dataclass(frozen=True)
class ExecutionRequest:
    server_id: str
    capability_name: str
    kind: CapabilityKind
    arguments: dict[str, Any] = field(default_factory=dict)
    confirm: bool = False
    session_id: str | None = None
    trace_id: str | None = None


@dataclass(frozen=True)
class ExecutionResult:
    success: bool
    server_id: str
    capability_name: str
    kind: CapabilityKind
    output: dict[str, Any] | None = None
    output_preview: str = ""
    latency_ms: int = 0
    policy_decision: PolicyDecision = field(
        default_factory=lambda: PolicyDecision(allowed=True, reason="not_evaluated")
    )
    error_code: str | None = None
    error_message: str | None = None
    retry_count_used: int = 0
    trace_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "server_id": self.server_id,
            "capability_name": self.capability_name,
            "kind": self.kind.value,
            "output": self.output,
            "output_preview": self.output_preview,
            "latency_ms": self.latency_ms,
            "policy_decision": self.policy_decision.to_dict(),
            "error_code": self.error_code,
            "error_message": self.error_message,
            "retry_count_used": self.retry_count_used,
            "trace_id": self.trace_id,
        }


@dataclass(frozen=True)
class ResourceReadResult:
    server_id: str
    resource_name: str
    payload: dict[str, Any]
    text: str = ""
    trace_id: str | None = None
    stored_path: str | None = None
    ingest_summary: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "resource_name": self.resource_name,
            "payload": self.payload,
            "text": self.text,
            "trace_id": self.trace_id,
            "stored_path": self.stored_path,
            "ingest_summary": self.ingest_summary,
        }


@dataclass(frozen=True)
class PromptTemplateResult:
    server_id: str
    prompt_name: str
    payload: dict[str, Any]
    trace_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "prompt_name": self.prompt_name,
            "payload": self.payload,
            "trace_id": self.trace_id,
        }
