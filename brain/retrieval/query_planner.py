"""Deterministic query planning for refined context retrieval."""

from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, Field

from .retrieval_policies import RETRIEVAL_POLICIES


class QueryIntent(str, Enum):
    FACTUAL_LOOKUP = "factual_lookup"
    DECISION_RECALL = "decision_recall"
    WORKFLOW_HELP = "workflow_help"
    TROUBLESHOOTING = "troubleshooting"
    REPO_NAVIGATION = "repo_navigation"
    STATUS_FOLLOWUP = "status_followup"
    SYNTHESIS = "synthesis"


class QueryPlan(BaseModel):
    query: str
    intent: QueryIntent
    retrieval_order: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class QueryPlanner:
    """Map a user query to a retrieval policy."""

    def plan(self, query: str) -> QueryPlan:
        lowered = query.lower()
        reasons: list[str] = []
        if re.search(r"\b(decide|decision|why did we|agreed)\b", lowered):
            intent = QueryIntent.DECISION_RECALL
            reasons.append("decision keywords detected")
        elif re.search(
            r"\b(how do i|steps|runbook|workflow|procedure|fix|troubleshoot)\b", lowered
        ):
            intent = (
                QueryIntent.WORKFLOW_HELP
                if "troubleshoot" not in lowered and "fix" not in lowered
                else QueryIntent.TROUBLESHOOTING
            )
            reasons.append("procedural/help keywords detected")
        elif re.search(r"\b(status|follow up|open loop|todo|pending|blocked)\b", lowered):
            intent = QueryIntent.STATUS_FOLLOWUP
            reasons.append("status/open-loop keywords detected")
        elif re.search(r"\b(file|module|repo|path|where is|navigate)\b", lowered):
            intent = QueryIntent.REPO_NAVIGATION
            reasons.append("repo-navigation keywords detected")
        elif re.search(r"\b(compare|summarize|synthesize|overview|architecture)\b", lowered):
            intent = QueryIntent.SYNTHESIS
            reasons.append("broad synthesis keywords detected")
        else:
            intent = QueryIntent.FACTUAL_LOOKUP
            reasons.append("default factual lookup policy")
        return QueryPlan(
            query=query,
            intent=intent,
            retrieval_order=list(RETRIEVAL_POLICIES[intent.value]),
            reasons=reasons,
        )
