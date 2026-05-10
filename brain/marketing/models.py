"""Pydantic domain models for the marketer agent.

HARD RULES:
- All fields allow null where brief might omit them.
- Never invent values; missing fields → null + needs_clarification[].
- Guardrails are separate from KPIs.
- Audience never defaults to "All Users" unless explicit.
"""

from __future__ import annotations

from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


# ── Enumerations ─────────────────────────────────────────────────────────────


class Channel(str, Enum):
    PUSH = "push"
    EMAIL = "email"
    WHATSAPP = "whatsapp"
    IN_APP = "in_app"
    SMS = "sms"
    SOCIAL = "social"


class GuardrailType(str, Enum):
    CONSENT = "consent"
    DND = "dnd"
    FREQUENCY_CAP = "frequency_cap"
    TRUTHFULNESS = "truthfulness"
    SAFETY = "safety"
    REGULATORY = "regulatory"
    PII = "pii"
    BRAND = "brand"


class KpiType(str, Enum):
    CONVERSION_RATE = "conversion_rate"
    CLICK_RATE = "click_rate"
    OPEN_RATE = "open_rate"
    REVENUE = "revenue"
    MARGIN = "margin"
    ATTACH_RATE = "attach_rate"
    RETENTION = "retention"
    INCREMENTAL = "incremental"
    CUSTOM = "custom"


class LOB(str, Enum):
    FLIGHTS = "flights"
    HOTELS = "hotels"
    PACKAGES = "packages"
    EXPERIENCES = "experiences"
    PAYMENT = "payment"
    MULTI = "MULTI"


# ── Leaf Models ───────────────────────────────────────────────────────────────


class TriggerSpec(BaseModel):
    """Event-based trigger for campaign activation."""

    event: str | None = None
    lookback_hours: int | None = None
    suppression_hours: int | None = None
    conditions: list[str] = Field(default_factory=list)


class AudienceSpec(BaseModel):
    """Audience targeting specification."""

    definition: str | None = None
    criteria: list[str] = Field(default_factory=list)
    exclude_criteria: list[str] = Field(default_factory=list)
    trigger_mapping: TriggerSpec | None = None
    estimated_size: int | None = None
    lobs: list[str] = Field(default_factory=list)  # LOBs relevant to audience


class OfferSpec(BaseModel):
    """Offer definition and eligibility rules."""

    raw_type: str | None = None  # e.g. "price_drop", "discount", "upgrade"
    value_rules: list[str] = Field(default_factory=list)
    eligibility_rules: list[str] = Field(default_factory=list)
    truthfulness_constraints: list[str] = Field(default_factory=list)
    hold_confirmed: bool | None = None  # Only True if inventory_hold_tool confirms
    hold_ttl_seconds: int | None = None


class ChannelSpec(BaseModel):
    """Per-channel delivery specification."""

    channel: Channel | None = None
    order: int | None = None  # Sequencing order (1 = first)
    delay_after_previous_hours: float | None = None
    platforms: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)


class ContentSpec(BaseModel):
    """Creative content requirements."""

    intent: str | None = None
    tone: str | None = None
    why_this_required: bool = False
    personalization_signals: list[str] = Field(default_factory=list)
    pii_policy: str = "mask"  # always mask by default


class MeasurementSpec(BaseModel):
    """Measurement and attribution specification."""

    primary_kpi: str | None = None
    primary_kpi_type: KpiType | None = None
    primary_kpi_subtype: str | None = None
    secondary_kpis: list[str] = Field(default_factory=list)
    attribution_window_days: int | None = None
    holdout_percent: float | None = None


class GuardrailSpec(BaseModel):
    """A single compliance guardrail (not a KPI)."""

    type: GuardrailType
    rule: str
    severity: str = "block"  # "block" | "warn"


class ContextPackRequirements(BaseModel):
    """What context the marketer agent needs to run."""

    required_context_keys: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    required_services: list[str] = Field(default_factory=list)


class VariationSpec(BaseModel):
    """A/B test variation dimensions."""

    dimensions: list[str] = Field(default_factory=list)
    variant_count: int = 2
    holdout_percent: float = 10.0


# ── Top-Level Models ──────────────────────────────────────────────────────────


class ExtractionMeta(BaseModel):
    """Metadata from the brief extraction step."""

    needs_clarification: list[str] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    raw_brief: str = ""
    extracted_at: str | None = None


class CampaignSpec(BaseModel):
    """Canonical campaign specification. Missing fields are null, never invented."""

    campaign_id: str = Field(default_factory=lambda: f"camp_{uuid4().hex[:12]}")
    name: str | None = None
    brief_summary: str | None = None

    # Trigger & audience
    trigger: TriggerSpec | None = None
    audience: AudienceSpec | None = None

    # Channels (ordered list)
    channels: list[ChannelSpec] = Field(default_factory=list)

    # Offer
    offer: OfferSpec | None = None

    # Content
    content: ContentSpec | None = None

    # Measurement
    measurement: MeasurementSpec | None = None

    # LOB (Line of Business)
    trigger_lobs: list[str] = Field(default_factory=list)
    offer_lob: str | None = None

    # Geography
    geo_raw: str | None = None

    # Campaign type
    campaign_type: str | None = None  # "transactional" | "promotional" | "lifecycle" | "rescue"

    # Metadata
    meta: ExtractionMeta = Field(default_factory=ExtractionMeta)

    # Context pack requirements
    context_pack_requirements: ContextPackRequirements = Field(
        default_factory=ContextPackRequirements
    )

    # Additional raw fields (preserved as-is)
    extra: dict[str, Any] = Field(default_factory=dict)


# ── Creative & Execution Models ───────────────────────────────────────────────


class PushCreative(BaseModel):
    title_variants: list[str] = Field(default_factory=list)
    body_variants: list[str] = Field(default_factory=list)
    image_prompt_variants: list[str] = Field(default_factory=list)
    why_this: str | None = None


class EmailCreative(BaseModel):
    subject_variants: list[str] = Field(default_factory=list)
    body_outline: str | None = None
    cta_variants: list[str] = Field(default_factory=list)
    image_prompt_variants: list[str] = Field(default_factory=list)
    why_this: str | None = None


class WhatsAppCreative(BaseModel):
    message_variants: list[str] = Field(default_factory=list)
    why_this: str | None = None


class InAppCreative(BaseModel):
    banner_copy_variants: list[str] = Field(default_factory=list)
    image_prompt_variants: list[str] = Field(default_factory=list)
    why_this: str | None = None


class ChannelCreatives(BaseModel):
    channel: Channel
    push: PushCreative | None = None
    email: EmailCreative | None = None
    whatsapp: WhatsAppCreative | None = None
    in_app: InAppCreative | None = None


class ExecutionStep(BaseModel):
    step: int
    channel: str
    action: str
    trigger_condition: str | None = None
    suppression_check: str | None = None
    rate_limit: str | None = None
    dry_run_note: str | None = None


class ExecutionPlan(BaseModel):
    steps: list[ExecutionStep] = Field(default_factory=list)
    total_channels: int = 0
    dry_run: bool = True
    suppression_lists: list[str] = Field(default_factory=list)
    rate_limit_plan: str | None = None


class StaticCheck(BaseModel):
    check_name: str
    passed: bool
    detail: str | None = None


class SimulatedOutcome(BaseModel):
    channel: str
    simulated_reach: int = 0
    simulated_ctr: float = 0.0
    simulated_conversion: float = 0.0
    note: str | None = None


class EvaluationReport(BaseModel):
    campaign_id: str
    static_checks: list[StaticCheck] = Field(default_factory=list)
    guardrails_satisfied: bool = False
    schema_completeness_pct: float = 0.0
    simulated_outcomes: list[SimulatedOutcome] = Field(default_factory=list)
    risk_score: float = 0.0  # 0.0 = low, 1.0 = high
    overall_pass: bool = False
    notes: list[str] = Field(default_factory=list)
    seed_used: int | None = None


class MarketingRunArtifacts(BaseModel):
    """All output artifacts from a marketer run."""

    campaign_spec: CampaignSpec
    creatives: list[ChannelCreatives] = Field(default_factory=list)
    guardrails: list[GuardrailSpec] = Field(default_factory=list)
    guardrails_pass: bool = False
    execution_plan: ExecutionPlan = Field(default_factory=ExecutionPlan)
    evaluation_report: EvaluationReport | None = None
    variation: VariationSpec | None = None
    decision_record_ids: list[str] = Field(default_factory=list)
    run_dir: str | None = None
    trace_summary: dict[str, Any] = Field(default_factory=dict)
