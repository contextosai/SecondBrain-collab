"""Research and competitive intelligence module."""

from .brief import BriefBuilder
from .models import (
    BriefCluster,
    BriefItem,
    CompetitiveDelta,
    DailyBrief,
    PrototypeArtifact,
    PrototypeExtraction,
    SourceItem,
    SpikeMilestone,
    SpikePlan,
    StackFitAnalysis,
)
from .prototype import PrototypeBuilder
from .sources import SourceFetcher, deduplicate_items, normalize_items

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
