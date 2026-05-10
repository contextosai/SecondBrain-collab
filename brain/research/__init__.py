"""Research and competitive intelligence module."""

from .models import (
    BriefItem,
    BriefCluster,
    CompetitiveDelta,
    DailyBrief,
    PrototypeExtraction,
    StackFitAnalysis,
    SpikePlan,
    SpikeMilestone,
    PrototypeArtifact,
    SourceItem,
)
from .sources import SourceFetcher, normalize_items, deduplicate_items
from .brief import BriefBuilder
from .prototype import PrototypeBuilder

__all__ = [
    "BriefItem",
    "BriefCluster",
    "CompetitiveDelta",
    "DailyBrief",
    "PrototypeExtraction",
    "StackFitAnalysis",
    "SpikePlan",
    "SpikeMilestone",
    "PrototypeArtifact",
    "SourceItem",
    "SourceFetcher",
    "normalize_items",
    "deduplicate_items",
    "BriefBuilder",
    "PrototypeBuilder",
]
