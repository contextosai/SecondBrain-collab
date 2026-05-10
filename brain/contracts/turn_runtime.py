"""Platform-level turn runtime contracts.

These contracts sit above compile/inject artifacts such as ``ContextEnvelope``
and ``DecisionSpec``. They describe the authoritative control-plane flow for a
single turn:

TurnPlan -> ContextPack -> DomainResult(s) -> ResponsePlan
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _runtime_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class TurnType(str, Enum):
    SIMPLE = "simple"
    MULTI_DOMAIN = "multi_domain"
    FOLLOW_UP = "follow_up"
    PLANNING = "planning"
    TRANSACTION = "transaction"
    SERVICING = "servicing"
    FAQ = "faq"
    CLARIFY = "clarify"


class LifecycleStage(str, Enum):
    DISCOVER = "discover"
    COMPARE = "compare"
    SHORTLIST = "shortlist"
    COMMIT = "commit"
    FULFIL = "fulfil"
    SERVICE = "service"
    UNKNOWN = "unknown"


class Modality(str, Enum):
    CHAT = "chat"
    VOICE = "voice"
    API = "api"
    MIXED = "mixed"


class Complexity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Lane(str, Enum):
    PLANNING = "planning"
    TRANSACTION = "transaction"


class RouteMode(str, Enum):
    DIRECT = "direct"
    PARALLEL_FANOUT = "parallel_fanout"
    SEQUENTIAL_WORKFLOW = "sequential_workflow"
    PLANNER_WORKFLOW = "planner_workflow"
    CLARIFY_FIRST = "clarify_first"
    HANDOFF = "handoff"


class LatencyTier(str, Enum):
    HOT = "hot"
    NORMAL = "normal"
    DEEP = "deep"


class AutonomyLevel(str, Enum):
    READ_ONLY = "read_only"
    SUGGEST = "suggest"
    GUIDED_ACTION = "guided_action"
    CONFIRMED_ACTION = "confirmed_action"


class RewriteReason(str, Enum):
    NONE = "none"
    NORMALIZATION = "normalization"
    ELLIPSIS_RESOLUTION = "ellipsis_resolution"
    DECOMPOSITION = "decomposition"
    CONTEXTUAL_EXPANSION = "contextual_expansion"
    SAFETY_REWRITE = "safety_rewrite"


class PiiPolicy(str, Enum):
    NONE = "none"
    MINIMAL = "minimal"
    ALLOWED_WITH_REDACTION = "allowed_with_redaction"
    RESTRICTED = "restricted"


class FallbackPolicy(str, Enum):
    CLARIFY = "clarify"
    DEGRADE = "degrade"
    HANDOFF = "handoff"


class ResponseMode(str, Enum):
    SINGLE_RESULT = "single_result"
    MERGED_RESULTS = "merged_results"
    COMPARISON = "comparison"
    NARRATIVE = "narrative"
    QUESTION_ONLY = "question_only"
    HANDOFF_NOTICE = "handoff_notice"
    SINGLE_DOMAIN = "single_domain"
    MERGED_MULTI_DOMAIN = "merged_multi_domain"
    CLARIFY = "clarify"
    HANDOFF = "handoff"
    ERROR = "error"


class ChannelVariant(str, Enum):
    SHORT_VOICE = "short_voice"
    RICH_CHAT = "rich_chat"
    CARD_GRID = "card_grid"
    TABLE = "table"
    TIMELINE = "timeline"
    COMPACT_CARDS = "compact_cards"
    COMPARISON_TABLE = "comparison_table"


class FollowUpStyle(str, Enum):
    NONE = "none"
    OPTIONAL = "optional"
    REQUIRED = "required"


class MemoryScope(str, Enum):
    TURN = "turn"
    SESSION = "session"
    CASE = "case"
    LONG_TERM = "long_term"


class ActorType(str, Enum):
    END_USER = "end_user"
    AGENT = "agent"
    OPERATOR = "operator"
    SYSTEM = "system"


class AuthState(str, Enum):
    ANONYMOUS = "anonymous"
    AUTHENTICATED = "authenticated"
    PRIVILEGED = "privileged"


class ConfirmationState(str, Enum):
    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    SATISFIED = "satisfied"


class ResultState(str, Enum):
    SUCCESS = "success"
    PARTIAL = "partial"
    NEEDS_CLARIFICATION = "needs_clarification"
    NO_RESULT = "no_result"
    BLOCKED = "blocked"
    ERROR = "error"


class ProducerType(str, Enum):
    TOOL = "tool"
    DOMAIN_AGENT = "domain_agent"
    WORKFLOW = "workflow"
    SERVICE = "service"


class MissingInformationReason(str, Enum):
    REQUIRED = "required"
    USEFUL = "useful"
    AMBIGUOUS = "ambiguous"
    POLICY = "policy"


class FollowUpReason(str, Enum):
    CLARIFY = "clarify"
    REFINE = "refine"
    UPSELL = "upsell"
    NEXT_BEST_ACTION = "next_best_action"
    COMPLIANCE = "compliance"
    CONFIRMATION = "confirmation"


class SignalType(str, Enum):
    WARNING = "warning"
    OPPORTUNITY = "opportunity"
    INCONSISTENCY = "inconsistency"
    FRESHNESS = "freshness"
    RISK = "risk"


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Completeness(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    BLOCKED = "blocked"


class RenderTemplate(str, Enum):
    LIST = "list"
    COMPARISON = "comparison"
    CARD = "card"
    CALENDAR = "calendar"
    TIMELINE = "timeline"
    SUMMARY = "summary"


class SectionKind(str, Enum):
    SUMMARY = "summary"
    RESULTS = "results"
    COMPARISON = "comparison"
    RECOMMENDATION = "recommendation"
    WARNING = "warning"
    NEXT_STEP = "next_step"


class StreamingStrategy(str, Enum):
    ALL_AT_ONCE = "all_at_once"
    SUMMARY_THEN_EXPAND = "summary_then_expand"
    PROGRESSIVE_CARDS = "progressive_cards"


class CaseStatus(str, Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    READY = "ready"
    BLOCKED = "blocked"
    COMPLETED = "completed"


class ConstraintPriority(str, Enum):
    HARD = "hard"
    SOFT = "soft"


class PreferenceSource(str, Enum):
    USER = "user"
    LEARNED = "learned"
    INFERRED = "inferred"
    SYSTEM = "system"


class Importance(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class SuppressionReason(str, Enum):
    LOW_CONFIDENCE = "low_confidence"
    POLICY = "policy"
    DUPLICATION = "duplication"
    LOW_VALUE = "low_value"


class TraceContext(BaseModel):
    trace_id: str = Field(default_factory=lambda: _runtime_id("trace"))
    span_id: str = Field(default_factory=lambda: _runtime_id("span"))
    parent_span_id: str | None = None
    producer_version: str = "1.0.0"


class TurnClassification(BaseModel):
    turn_type: TurnType
    journey_stage: LifecycleStage = LifecycleStage.UNKNOWN
    modality: Modality = Modality.CHAT
    complexity: Complexity = Complexity.LOW
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)


class ExecutionMode(BaseModel):
    lane: Lane = Lane.PLANNING
    route_mode: RouteMode = RouteMode.DIRECT
    latency_tier: LatencyTier = LatencyTier.NORMAL
    autonomy_level: AutonomyLevel = AutonomyLevel.READ_ONLY


class QueryUnit(BaseModel):
    query_unit_id: str = Field(default_factory=lambda: _runtime_id("q"))
    target_domain: str
    target_capability: str | None = None
    input_query: str
    normalized_query: str
    rewrite_applied: bool = False
    rewrite_reason: RewriteReason = RewriteReason.NONE
    depends_on: list[str] = Field(default_factory=list)
    priority: int = Field(ge=1, default=1)


class EvidenceRequirements(BaseModel):
    must_use_grounded_state: bool = True
    must_use_fresh_quotes: bool = False
    max_staleness_seconds: int = Field(ge=0, default=300)


class RequiredContext(BaseModel):
    shared_keys: list[str] = Field(default_factory=list)
    domain_keys: dict[str, list[str]] = Field(default_factory=dict)
    memory_scopes: list[MemoryScope] = Field(default_factory=list)
    evidence_requirements: EvidenceRequirements = Field(default_factory=EvidenceRequirements)


class TurnPolicy(BaseModel):
    confirmation_required: bool = False
    disallowed_actions: list[str] = Field(default_factory=list)
    guardrails: list[str] = Field(default_factory=list)
    pii_policy: PiiPolicy = PiiPolicy.MINIMAL
    fallback_policy: FallbackPolicy = FallbackPolicy.CLARIFY


class ResponseStrategy(BaseModel):
    mode: ResponseMode = ResponseMode.SINGLE_RESULT
    channel_variant: ChannelVariant = ChannelVariant.RICH_CHAT
    follow_up_style: FollowUpStyle = FollowUpStyle.OPTIONAL


class TurnBudgets(BaseModel):
    max_tool_calls: int = Field(ge=0, default=3)
    max_model_hops: int = Field(ge=0, default=2)
    max_input_tokens: int = Field(ge=0, default=12_000)
    soft_timeout_ms: int = Field(ge=0, default=2_500)
    hard_timeout_ms: int = Field(ge=0, default=6_000)


class TurnPlan(BaseModel):
    contract: str = "TurnPlan"
    version: str = "1.0"
    plan_id: str = Field(default_factory=lambda: _runtime_id("plan"))
    request_id: str = Field(default_factory=lambda: _runtime_id("req"))
    session_id: str
    parent_plan_id: str | None = None
    created_at: str = Field(default_factory=_utc_now)
    classification: TurnClassification
    execution_mode: ExecutionMode = Field(default_factory=ExecutionMode)
    query_units: list[QueryUnit] = Field(default_factory=list)
    required_context: RequiredContext = Field(default_factory=RequiredContext)
    policy: TurnPolicy = Field(default_factory=TurnPolicy)
    response_strategy: ResponseStrategy = Field(default_factory=ResponseStrategy)
    budgets: TurnBudgets = Field(default_factory=TurnBudgets)
    trace: TraceContext = Field(default_factory=TraceContext)
    extensions: dict[str, Any] = Field(default_factory=dict)


class RequestContext(BaseModel):
    channel: Modality = Modality.CHAT
    locale: str = "en-IN"
    timezone: str | None = None
    user_query_raw: str = ""
    user_query_normalized: str = ""
    is_rephrased: bool = False
    rephrase_reason: RewriteReason = RewriteReason.NONE


class IdentityContext(BaseModel):
    user_id: str | None = None
    actor_type: ActorType = ActorType.END_USER
    auth_state: AuthState = AuthState.ANONYMOUS
    profile: str | None = None


class NamedConstraint(BaseModel):
    name: str
    value: Any = None
    priority: ConstraintPriority = ConstraintPriority.SOFT


class NamedPreference(BaseModel):
    name: str
    value: Any = None
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    source: PreferenceSource = PreferenceSource.SYSTEM


class EntitySignal(BaseModel):
    type: str
    value: str
    canonical_value: str | None = None
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)


class SharedContext(BaseModel):
    goals: list[str] = Field(default_factory=list)
    constraints: list[NamedConstraint] = Field(default_factory=list)
    preferences: list[NamedPreference] = Field(default_factory=list)
    entities: list[EntitySignal] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)


class DomainContextSlice(BaseModel):
    inputs: dict[str, Any] = Field(default_factory=dict)
    constraints: dict[str, Any] = Field(default_factory=dict)
    preferences: dict[str, Any] = Field(default_factory=dict)
    state_refs: list[str] = Field(default_factory=list)


class MemoryRef(BaseModel):
    memory_id: str
    kind: MemoryScope
    importance: Importance = Importance.MEDIUM


class MemoryContext(BaseModel):
    turn_memory: dict[str, Any] = Field(default_factory=dict)
    session_memory: dict[str, Any] = Field(default_factory=dict)
    case_memory: dict[str, Any] = Field(default_factory=dict)
    long_term_memory: dict[str, Any] = Field(default_factory=dict)
    memory_refs: list[MemoryRef] = Field(default_factory=list)


class FreshnessRequirements(BaseModel):
    must_revalidate: bool = False
    max_age_seconds: int = Field(ge=0, default=300)


class ExecutionContext(BaseModel):
    active_plan_id: str | None = None
    active_query_unit_id: str | None = None
    lane: Lane = Lane.PLANNING
    freshness_requirements: FreshnessRequirements = Field(default_factory=FreshnessRequirements)


class PolicyContext(BaseModel):
    confirmation_state: ConfirmationState = ConfirmationState.NOT_REQUIRED
    allowed_capabilities: list[str] = Field(default_factory=list)
    restricted_capabilities: list[str] = Field(default_factory=list)
    redaction_rules: list[str] = Field(default_factory=list)


class CaseLineage(BaseModel):
    shortlist_refs: list[str] = Field(default_factory=list)
    quote_refs: list[str] = Field(default_factory=list)
    action_refs: list[str] = Field(default_factory=list)


class CaseState(BaseModel):
    contract: str = "CaseState"
    version: str = "1.0"
    case_id: str = Field(default_factory=lambda: _runtime_id("case"))
    status: CaseStatus = CaseStatus.OPEN
    goals: list[str] = Field(default_factory=list)
    constraints: list[NamedConstraint] = Field(default_factory=list)
    entities: list[EntitySignal] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)
    lineage: CaseLineage = Field(default_factory=CaseLineage)
    extensions: dict[str, Any] = Field(default_factory=dict)


class ContextPack(BaseModel):
    contract: str = "ContextPack"
    version: str = "1.0"
    context_pack_id: str = Field(default_factory=lambda: _runtime_id("ctx"))
    request_id: str = Field(default_factory=lambda: _runtime_id("req"))
    session_id: str
    case_id: str | None = None
    created_at: str = Field(default_factory=_utc_now)
    request_context: RequestContext = Field(default_factory=RequestContext)
    identity_context: IdentityContext = Field(default_factory=IdentityContext)
    shared_context: SharedContext = Field(default_factory=SharedContext)
    domain_context: dict[str, DomainContextSlice] = Field(default_factory=dict)
    memory_context: MemoryContext = Field(default_factory=MemoryContext)
    execution_context: ExecutionContext = Field(default_factory=ExecutionContext)
    policy_context: PolicyContext = Field(default_factory=PolicyContext)
    case_state: CaseState | None = None
    trace: TraceContext = Field(default_factory=TraceContext)
    extensions: dict[str, Any] = Field(default_factory=dict)


class Producer(BaseModel):
    domain: str
    capability: str
    producer_type: ProducerType = ProducerType.SERVICE
    producer_version: str = "1.0.0"


class ResultStatus(BaseModel):
    state: ResultState = ResultState.SUCCESS
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    normalized_error_code: str | None = None
    retryable: bool = False


class Assumption(BaseModel):
    name: str
    value: Any = None
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)


class InputEcho(BaseModel):
    query_used: str = ""
    context_keys_used: list[str] = Field(default_factory=list)
    assumptions_made: list[Assumption] = Field(default_factory=list)


class Fact(BaseModel):
    key: str
    value: Any = None
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)


class ResultSummary(BaseModel):
    headline: str | None = None
    facts: list[Fact] = Field(default_factory=list)
    reasoning_notes: list[str] = Field(default_factory=list)


class ResultAction(BaseModel):
    action: str
    requires_confirmation: bool = False


class ItemFreshness(BaseModel):
    observed_at: str | None = None
    expires_at: str | None = None


class ResultItem(BaseModel):
    item_id: str
    item_type: str
    title: str | None = None
    score: float = 0.0
    attributes: dict[str, Any] = Field(default_factory=dict)
    freshness: ItemFreshness = Field(default_factory=ItemFreshness)
    actions: list[ResultAction] = Field(default_factory=list)


class MissingInformation(BaseModel):
    field: str
    reason: MissingInformationReason = MissingInformationReason.USEFUL
    question_hint: str | None = None


class FollowUpCandidate(BaseModel):
    question: str
    reason: FollowUpReason = FollowUpReason.CLARIFY


class ProactiveSignal(BaseModel):
    type: SignalType = SignalType.WARNING
    message: str
    severity: Severity = Severity.MEDIUM


class ContextDelta(BaseModel):
    shared_updates: dict[str, Any] = Field(default_factory=dict)
    domain_updates: dict[str, Any] = Field(default_factory=dict)
    case_updates: dict[str, Any] = Field(default_factory=dict)


class RenderHints(BaseModel):
    preferred_template: RenderTemplate = RenderTemplate.SUMMARY
    preferred_sort: str | None = None
    grouping_key: str | None = None


class ExecutionMetrics(BaseModel):
    latency_ms: int = Field(ge=0, default=0)
    tool_calls: int = Field(ge=0, default=0)
    cost_units: float = Field(ge=0.0, default=0.0)
    cache_hit: bool = False


class DomainResult(BaseModel):
    contract: str = "DomainResult"
    version: str = "1.0"
    result_id: str = Field(default_factory=lambda: _runtime_id("res"))
    request_id: str = Field(default_factory=lambda: _runtime_id("req"))
    plan_id: str | None = None
    query_unit_id: str | None = None
    produced_at: str = Field(default_factory=_utc_now)
    producer: Producer
    status: ResultStatus = Field(default_factory=ResultStatus)
    input_echo: InputEcho = Field(default_factory=InputEcho)
    result_summary: ResultSummary = Field(default_factory=ResultSummary)
    result_items: list[ResultItem] = Field(default_factory=list)
    missing_information: list[MissingInformation] = Field(default_factory=list)
    follow_up_candidates: list[FollowUpCandidate] = Field(default_factory=list)
    proactive_signals: list[ProactiveSignal] = Field(default_factory=list)
    context_delta: ContextDelta = Field(default_factory=ContextDelta)
    render_hints: RenderHints = Field(default_factory=RenderHints)
    execution_metrics: ExecutionMetrics = Field(default_factory=ExecutionMetrics)
    trace: TraceContext = Field(default_factory=TraceContext)
    extensions: dict[str, Any] = Field(default_factory=dict)


class Synthesis(BaseModel):
    mode: ResponseMode = ResponseMode.SINGLE_DOMAIN
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    completeness: Completeness = Completeness.COMPLETE


class ResponseSection(BaseModel):
    section_id: str
    kind: SectionKind = SectionKind.SUMMARY
    title: str | None = None
    content: dict[str, Any] = Field(default_factory=dict)
    source_result_ids: list[str] = Field(default_factory=list)


class ResponseCard(BaseModel):
    card_id: str
    card_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    source_result_ids: list[str] = Field(default_factory=list)


class ResponseContent(BaseModel):
    headline: str | None = None
    summary: str | None = None
    sections: list[ResponseSection] = Field(default_factory=list)
    cards: list[ResponseCard] = Field(default_factory=list)


class SuppressedContent(BaseModel):
    reason: SuppressionReason
    source_result_id: str | None = None


class SelectedFollowUpQuestion(BaseModel):
    question: str | None = None
    reason: FollowUpReason = FollowUpReason.CLARIFY


class Decisioning(BaseModel):
    recommended_next_action: str | None = None
    selected_follow_up_question: SelectedFollowUpQuestion = Field(
        default_factory=SelectedFollowUpQuestion
    )
    suppressed_content: list[SuppressedContent] = Field(default_factory=list)


class MemoryWrite(BaseModel):
    scope: MemoryScope
    payload: dict[str, Any] = Field(default_factory=dict)


class StateUpdates(BaseModel):
    shared_updates: dict[str, Any] = Field(default_factory=dict)
    domain_updates: dict[str, Any] = Field(default_factory=dict)
    case_updates: dict[str, Any] = Field(default_factory=dict)
    memory_writes: list[MemoryWrite] = Field(default_factory=list)


class Rendering(BaseModel):
    channel_variant: ChannelVariant = ChannelVariant.RICH_CHAT
    tts_safe: bool = True
    streaming_strategy: StreamingStrategy = StreamingStrategy.ALL_AT_ONCE


class ResponsePolicy(BaseModel):
    requires_confirmation: bool = False
    confirmation_prompt: str | None = None
    safe_to_execute_next_action: bool = False
    handoff_recommended: bool = False


class ResponseMetrics(BaseModel):
    synthesis_latency_ms: int = Field(ge=0, default=0)
    source_result_count: int = Field(ge=0, default=0)


class ResponsePlan(BaseModel):
    contract: str = "ResponsePlan"
    version: str = "1.0"
    response_plan_id: str = Field(default_factory=lambda: _runtime_id("resp"))
    request_id: str = Field(default_factory=lambda: _runtime_id("req"))
    plan_id: str | None = None
    created_at: str = Field(default_factory=_utc_now)
    synthesis: Synthesis = Field(default_factory=Synthesis)
    response_content: ResponseContent = Field(default_factory=ResponseContent)
    decisioning: Decisioning = Field(default_factory=Decisioning)
    state_updates: StateUpdates = Field(default_factory=StateUpdates)
    rendering: Rendering = Field(default_factory=Rendering)
    policy: ResponsePolicy = Field(default_factory=ResponsePolicy)
    metrics: ResponseMetrics = Field(default_factory=ResponseMetrics)
    trace: TraceContext = Field(default_factory=TraceContext)
    extensions: dict[str, Any] = Field(default_factory=dict)
