"""Daily/weekly cognitive brief surfaces — Layer 4 of the SB knowledge stack.

Each ``surface_*`` function reuses an existing SecondBrain primitive and
returns a typed result dataclass.  Both ``sb today`` and ``sb week``
consume these helpers so the two commands stay in lockstep.
"""

from brain.brief.connections import surface_connections
from brain.brief.contradictions import surface_contradictions
from brain.brief.gaps import surface_knowledge_gaps
from brain.brief.models import (
    ConnectionRecord,
    ContradictionRecord,
    GapRecord,
    OpenQuestion,
    PatternResult,
    ThesisResult,
)
from brain.brief.open_question import surface_open_question
from brain.brief.pattern import surface_pattern
from brain.brief.render import render_today_extras, render_week
from brain.brief.thesis import surface_emerging_thesis

__all__ = [
    "ConnectionRecord",
    "ContradictionRecord",
    "GapRecord",
    "OpenQuestion",
    "PatternResult",
    "ThesisResult",
    "render_today_extras",
    "render_week",
    "surface_connections",
    "surface_contradictions",
    "surface_emerging_thesis",
    "surface_knowledge_gaps",
    "surface_open_question",
    "surface_pattern",
]
