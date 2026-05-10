"""DecisionSpec — declarative injection specification.

A DecisionSpec is a static, versioned document that tells the ContextInjector:
  - which packs a decision requires (and which are optional)
  - how to render pack fields into prompt blocks and tool args
  - which filters to apply before injection
  - token/latency budgets
  - observability configuration

Specs live as JSON files under contracts/ or in a SQLite table and are
resolved at runtime by DecisionResolver.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


# ── Enumerations ─────────────────────────────────────────────────────────────


class PackType(str, Enum):
    IDENTITY_PACK = "IdentityPack"
    POLICY_PACK = "PolicyPack"
    PREFERENCE_PACK = "PreferencePack"
    TRIP_STATE_PACK = "TripStatePack"
    CONVERSATION_PACK = "ConversationPack"
    INVENTORY_CONTEXT_PACK = "InventoryContextPack"
    MARKETING_SIGNAL_PACK = "MarketingSignalPack"


class RenderMode(str, Enum):
    COMPACT_TEXT = "compact_text"
    BULLETS = "bullets"
    JSON_FENCED = "json_fenced"
    OMITTED = "omitted"


class FilterName(str, Enum):
    REMOVE_PII = "remove_pii"
    PURPOSE_LIMIT = "purpose_limit"
    DROP_HIGH_SENSITIVITY = "drop_high_sensitivity"
    BUCKETIZE_GEO = "bucketize_geo"
    MASK_IDS = "mask_ids"
    TRUNCATE_TOPK = "truncate_topk"
    MIN_CONFIDENCE_GATE = "min_confidence_gate"


class MetricName(str, Enum):
    PACK_COVERAGE = "pack_coverage"
    PACK_SIZE_BYTES = "pack_size_bytes"
    PROMPT_TOKENS = "prompt_tokens"
    TOOL_JSON_BYTES = "tool_json_bytes"
    LATENCY_MS = "latency_ms"
    FALLBACK_RATE = "fallback_rate"
    TASK_SUCCESS_RATE = "task_success_rate"
    CSAT = "csat"
    CTR = "ctr"
    CVR = "cvr"


class DecisionPurpose(str, Enum):
    SUPPORT = "support"
    PLANNING = "planning"
    MARKETING = "marketing"


class EmbeddingSpaceFilter(str, Enum):
    USER_PROFILE = "user_profile"
    RECENT_INTENT = "recent_intent"
    LONG_HORIZON = "long_horizon"


# ── Pack Requirements ────────────────────────────────────────────────────────


class PackRequirement(BaseModel):
    pack_type: PackType
    min_version: str = "1.0.0"
    required_fields: list[str] = Field(default_factory=list)


# ── Injection Targets ────────────────────────────────────────────────────────


class InjectionTemplate(BaseModel):
    """One prompt-block template: pull field from a pack and render it."""

    from_pack: str
    render_as: RenderMode = RenderMode.COMPACT_TEXT
    selector: str = ""
    priority: int = Field(ge=0, le=100, default=50)


class InjectionTarget(BaseModel):
    """Templates for a single injection slot (system_prompt or developer_prompt)."""

    templates: list[InjectionTemplate] = Field(default_factory=list)


class ToolArgMapping(BaseModel):
    from_pack: str
    selector: str
    to_arg: str


class ToolArgsInjection(BaseModel):
    mappings: list[ToolArgMapping] = Field(default_factory=list)


class VectorFilterSpec(BaseModel):
    embedding_space: EmbeddingSpaceFilter
    top_k: int = Field(ge=1, le=200, default=10)
    metadata_constraints: dict[str, Any] = Field(default_factory=dict)


class KGFilterSpec(BaseModel):
    query_template: str
    params_from_packs: list[str] = Field(default_factory=list)


class RetrievalInjection(BaseModel):
    vector_filters: list[VectorFilterSpec] = Field(default_factory=list)
    kg_filters: list[KGFilterSpec] = Field(default_factory=list)


class InjectionConfig(BaseModel):
    """All injection targets for a decision."""

    system_prompt: InjectionTarget = Field(default_factory=InjectionTarget)
    developer_prompt: InjectionTarget = Field(default_factory=InjectionTarget)
    tool_args: ToolArgsInjection = Field(default_factory=ToolArgsInjection)
    retrieval: RetrievalInjection = Field(default_factory=RetrievalInjection)


# ── Filters, Budgets, Observability ──────────────────────────────────────────


class FilterSpec(BaseModel):
    name: FilterName
    params: dict[str, Any] = Field(default_factory=dict)


class BudgetSpec(BaseModel):
    max_prompt_tokens: int = Field(ge=256, le=8000, default=2000)
    max_tool_json_bytes: int = Field(ge=4096, le=200000, default=24000)
    max_latency_ms: int = Field(ge=50, le=20000, default=5000)


class ObservabilitySpec(BaseModel):
    metrics: list[MetricName] = Field(default_factory=list)
    lineage_tags: list[str] = Field(default_factory=list)


class OwnerSpec(BaseModel):
    business_owner: str = ""
    tech_owner: str = ""


# ── DecisionSpec ─────────────────────────────────────────────────────────────


class DecisionSpec(BaseModel):
    """Declarative injection specification for a single decision type.

    Loaded from JSON (contracts/ or SQLite) and consumed by ContextInjector
    to produce a deterministic InjectionPlan.
    """

    decision_id: str = Field(min_length=1, pattern=r"^[a-z0-9_.\-]+$")
    version: str = "1.0.0"
    purpose: DecisionPurpose
    description: str = Field(min_length=10)
    owners: OwnerSpec = Field(default_factory=OwnerSpec)

    requires: list[PackRequirement] = Field(min_length=1)
    optional: list[PackRequirement] = Field(default_factory=list)

    injection: InjectionConfig = Field(default_factory=InjectionConfig)
    filters: list[FilterSpec] = Field(default_factory=list)
    budgets: BudgetSpec = Field(default_factory=BudgetSpec)
    observability: ObservabilitySpec = Field(default_factory=ObservabilitySpec)
