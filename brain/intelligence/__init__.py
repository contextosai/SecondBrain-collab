"""Intelligence subsystem: cross-session synthesis, feedback, and meta-cognition."""

from brain.intelligence.models import (
    DreamReport,
    FeedbackRecord,
    Insight,
    StrategyAdjustment,
)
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
from brain.intelligence.insight_store import InsightStore
from brain.intelligence.feedback_store import FeedbackStore
from brain.intelligence.dreamer import Dreamer
from brain.intelligence.meta import MetaCognition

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
]
