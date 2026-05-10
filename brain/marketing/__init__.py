"""Marketing agent package — sb marketer end-to-end campaign planning."""

from .models import (
    CampaignSpec,
    ExtractionMeta,
    AudienceSpec,
    ChannelSpec,
    OfferSpec,
    ContentSpec,
    MeasurementSpec,
    GuardrailSpec,
    TriggerSpec,
    ContextPackRequirements,
    VariationSpec,
    GuardrailType,
    Channel,
)
from .agent import MarketerAgent
from .orchestrator import run_marketer, MarketingRunResult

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
