"""Research and competitive intelligence module."""

from .brief import BriefBuilder
from .deep import DeepResearchBuilder, render_report_markdown
from .models import (
    BriefCluster,
    BriefItem,
    CompetitiveDelta,
    DailyBrief,
    DeepCitation,
    DeepResearchReport,
    PrototypeArtifact,
    PrototypeExtraction,
    SourceItem,
    SpikeMilestone,
    SpikePlan,
    StackFitAnalysis,
)
from .prototype import PrototypeBuilder
from .sources import SourceFetcher, deduplicate_items, normalize_items
from .web_search import (
    ADKBackend,
    DuckDuckGoBackend,
    SearchHit,
    WebSearcher,
)

__all__ = [
    "BriefItem",
    "BriefCluster",
    "CompetitiveDelta",
    "DailyBrief",
    "DeepCitation",
    "DeepResearchReport",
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
    "DeepResearchBuilder",
    "render_report_markdown",
    "ADKBackend",
    "DuckDuckGoBackend",
    "SearchHit",
    "WebSearcher",
]
