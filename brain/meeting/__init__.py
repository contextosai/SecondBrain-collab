"""MeetingCopilotAgent — transcript-to-action-items pipeline.

Fully deterministic (no LLM calls), composable through the kernel,
and covered by an eval suite.

Usage::

    from brain.meeting import MeetingCopilotAgent, run_meeting_copilot

    result = run_meeting_copilot(transcript="Alice: Will fix by Friday ...")
"""

from .agent import MeetingCopilotAgent, run_meeting_copilot
from .models import (
    ActionItem,
    MeetingInput,
    MeetingOutput,
    MeetingRisk,
    Priority,
    RiskLevel,
)

__all__ = [
    "MeetingCopilotAgent",
    "run_meeting_copilot",
    "MeetingInput",
    "ActionItem",
    "MeetingRisk",
    "MeetingOutput",
    "Priority",
    "RiskLevel",
]
