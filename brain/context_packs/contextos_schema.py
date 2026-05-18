"""Pydantic models for the ContextOS ten-layer Context Pack contract."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ApprovalModeValue = Literal["read_only", "local_write", "network", "delegated", "destructive"]
DataClassification = Literal["PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"]
WriteClass = Literal["evidence_link", "preference", "decision_outcome", "correction"]


class ContractCompatibility(BaseModel):
    requires: dict[str, str]


class ContractMeta(BaseModel):
    contract_name: str
    contract_version: str
    issuer: str
    created_at: str
    compatibility: ContractCompatibility
    content_hash: str = ""
    signature: dict[str, Any] | None = None


class TenantRef(BaseModel):
    tenant_id: str
    name: str


class EnvironmentDefaults(BaseModel):
    language: str
    timezone: str
    currency: str
    region: str


class PackMeta(BaseModel):
    pack_id: str
    pack_version: str
    tenant: TenantRef
    environment_defaults: EnvironmentDefaults
    ttl_seconds: int = Field(ge=0)
    data_classification: DataClassification
    pack_ref: str = ""


class OntologyRef(BaseModel):
    namespace: str
    version: str
    entity_types: list[str]
    relationship_types: list[str]


class KnowledgeGraphRef(BaseModel):
    snapshot_pin_rule: str


class IdentityLayerRef(BaseModel):
    ceid_namespaces: list[str]


class IntelligenceRefs(BaseModel):
    ontology: OntologyRef
    knowledge_graph: KnowledgeGraphRef
    identity_layer: IdentityLayerRef
    embedding_keys: list[str] = Field(default_factory=list)


class BusinessSummary(BaseModel):
    what_we_do: str
    who_we_serve: list[str]
    differentiators: list[str]


class BusinessContext(BaseModel):
    summary: BusinessSummary
    non_negotiables: list[str]


class ContextOSPolicyThen(BaseModel):
    allow: bool
    approval_mode: ApprovalModeValue = "read_only"
    requires: list[str] = Field(default_factory=list)
    prohibits: list[str] = Field(default_factory=list)
    requires_approval_gate: str | None = None
    arg_constraints: dict[str, Any] = Field(default_factory=dict)


class ContextOSPolicyElse(BaseModel):
    allow: bool = False
    reason: str = ""


class ContextOSPolicyRule(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    rule_id: str
    applies_to: dict[str, str] = Field(default_factory=dict)
    if_: dict[str, Any] = Field(default_factory=dict, alias="if")
    then: ContextOSPolicyThen
    else_: ContextOSPolicyElse = Field(default_factory=ContextOSPolicyElse, alias="else")
    decision_binding: str = ""
    rationale: str = ""
    citations: list[str] = Field(default_factory=list)


class ContextOSPolicyDsl(BaseModel):
    language: Literal["jsonlogic"] = "jsonlogic"
    rules: list[ContextOSPolicyRule]


class ContextOSPolicyBundle(BaseModel):
    bundle_id: str
    priority: int = Field(ge=0)
    effective_from: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    policy_dsl: ContextOSPolicyDsl
    prohibited_claims: list[str] = Field(default_factory=list)


class Guardrails(BaseModel):
    must_refuse: list[str]
    must_escalate: list[str]
    redaction_rules: list[str]


class ApprovalGateSpec(BaseModel):
    gate_id: str
    when: dict[str, Any] = Field(default_factory=dict)
    required_approver_role: str
    ttl_seconds: int = Field(default=3600, ge=60)


class PolicyLayer(BaseModel):
    policy_bundles: list[ContextOSPolicyBundle]
    guardrails: Guardrails
    approval_gates: list[ApprovalGateSpec]


class AdapterDefinition(BaseModel):
    adapter_id: str
    type: Literal["MCP", "A2A", "OPENAPI", "INTERNAL", "DB", "CUSTOM"]
    endpoint_ref: str
    capabilities: list[str]
    approval_mode: ApprovalModeValue


class ToolPermission(BaseModel):
    permission_id: str
    adapter_id: str
    capability: str
    allow: bool
    arg_constraints: dict[str, Any] = Field(default_factory=dict)
    requires_approval_gate: str | None = None


class ToolingLayer(BaseModel):
    adapter_registry: list[AdapterDefinition]
    permissions: list[ToolPermission]


class DecisionSpec(BaseModel):
    decision_key: str
    version: str
    owner_role: str = "agent"
    required_evidence: list[str]
    allowed_outcomes: list[str]
    approval_mode: ApprovalModeValue
    inputs_schema_ref: str = ""
    outputs_schema_ref: str = ""
    eligibility_rules: dict[str, Any] = Field(default_factory=dict)
    decision_right: Literal["propose", "recommend", "execute", "escalate"] = "recommend"
    challenge_required: bool = False


class DecisionLayer(BaseModel):
    decision_specs: list[DecisionSpec]


class TierTtls(BaseModel):
    working: str
    episodic: str
    semantic: str
    durable: str


class ConsentGating(BaseModel):
    pii_write_back_allowed: bool


class MemoryPolicy(BaseModel):
    tier_ttls: TierTtls
    write_classes_allowed: list[WriteClass]
    consent_gating: ConsentGating


class PromotionThresholds(BaseModel):
    auto_promote_confidence: float = Field(ge=0.0, le=1.0)


class MemoryLayer(BaseModel):
    memory_policy: MemoryPolicy
    promotion_thresholds: PromotionThresholds


class EvalTarget(BaseModel):
    intent: str
    policy: float = Field(ge=0.0, le=1.0)
    utility: float = Field(ge=0.0, le=1.0)
    latency_p99_ms: int = Field(default=0, ge=0)
    safety: float = Field(ge=0.0, le=1.0)
    economics_cents_per_decision: float = Field(default=0.0, ge=0.0)


class ReleaseGate(BaseModel):
    metric: str
    max_delta: float


class EvaluationLayer(BaseModel):
    eval_targets: list[EvalTarget]
    release_gates: list[ReleaseGate] = Field(default_factory=list)


class ToneAndComms(BaseModel):
    voice_attributes: list[str]
    do: list[str]
    dont: list[str]


class ContextOSContextPackV2(BaseModel):
    """ContextOS ten-layer Context Pack deployment artifact."""

    contract_meta: ContractMeta
    pack_meta: PackMeta
    intelligence_refs: IntelligenceRefs
    business_context: BusinessContext
    policy_layer: PolicyLayer
    tooling_layer: ToolingLayer
    decision_layer: DecisionLayer
    memory_layer: MemoryLayer
    evaluation_layer: EvaluationLayer
    tone_and_comms: ToneAndComms

    @property
    def immutable_ref(self) -> str:
        return f"{self.pack_meta.pack_id}@{self.pack_meta.pack_version}"
