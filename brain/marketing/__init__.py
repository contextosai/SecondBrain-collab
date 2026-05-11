"""Marketing agent package — sb marketer end-to-end campaign planning."""

from .agent import MarketerAgent
from .models import (
    AudienceSpec,
    CampaignSpec,
    Channel,
    ChannelSpec,
    ContentSpec,
    ContextPackRequirements,
    ExtractionMeta,
    GuardrailSpec,
    GuardrailType,
    MeasurementSpec,
    OfferSpec,
    TriggerSpec,
    VariationSpec,
)
from .orchestrator import MarketingRunResult, run_marketer

__all__ = [
    "CampaignSpec",
    "ExtractionMeta",
    "AudienceSpec",
    "ChannelSpec",
    "OfferSpec",
    "ContentSpec",
    "MeasurementSpec",
    "GuardrailSpec",
    "TriggerSpec",
    "ContextPackRequirements",
    "VariationSpec",
    "GuardrailType",
    "Channel",
    "MarketerAgent",
    "run_marketer",
    "MarketingRunResult",
]
