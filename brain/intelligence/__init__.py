"""Intelligence subsystem: cross-session synthesis, feedback, and meta-cognition."""

from brain.intelligence.autonomous import (
    AutonomousResearchLearner,
    IgnoranceDetector,
    ResearchQueueItem,
    ResearchQueueStore,
)
from brain.intelligence.chief import (
    ChiefNote,
    ChiefOfStaff,
    ChiefOfStaffStore,
)
from brain.intelligence.dreamer import Dreamer
from brain.intelligence.feedback_store import FeedbackStore
from brain.intelligence.insight_store import InsightStore
from brain.intelligence.meta import MetaCognition
from brain.intelligence.models import (
    MUTATION_KINDS,
    ApplyResult,
    DreamReport,
    FeedbackRecord,
    Insight,
    MutationOutcome,
    MutationProposal,
    ReorganizeProposal,
    StrategyAdjustment,
)
from brain.intelligence.reorganize_store import ReorganizeProposalStore
from brain.intelligence.reorganizer import MemoryReorganizer

__all__ = [
    "DreamReport",
    "FeedbackRecord",
    "Insight",
    "StrategyAdjustment",
    "InsightStore",
    "FeedbackStore",
    "Dreamer",
    "MetaCognition",
    "ResearchQueueItem",
    "ResearchQueueStore",
    "IgnoranceDetector",
    "AutonomousResearchLearner",
    "ChiefNote",
    "ChiefOfStaffStore",
    "ChiefOfStaff",
    "MUTATION_KINDS",
    "ApplyResult",
    "MutationOutcome",
    "MutationProposal",
    "ReorganizeProposal",
    "ReorganizeProposalStore",
    "MemoryReorganizer",
]
