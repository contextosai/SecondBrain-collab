"""SecondBrain harness-built agents.

Each agent in this package is a thin wrapper around
:class:`brain.agent_sdk.SecondBrainRunner` plus the eight ContextOS phases
modeled in :mod:`brain.harness`.

Public entry points:

* :class:`brain.agents.research_brief.ResearchBriefAgent`
"""

from __future__ import annotations

from .research_brief import ResearchBriefAgent, ResearchBriefResult, build_contract

__all__ = ["ResearchBriefAgent", "ResearchBriefResult", "build_contract"]
