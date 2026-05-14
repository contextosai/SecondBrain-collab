"""Typed improvement proposals — Phase 8 of the ContextOS harness.

Operator corrections, eval regressions, and critic-rejected plans all
become :class:`TypedProposal` rows that flow into the existing
correction-memory pipeline for review before promotion.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


class ProposalKind(str, Enum):
    PACK_EDIT = "pack_edit"  # adjust a pack item / weight
    POLICY_RULE = "policy_rule"  # add or relax a ToolPolicy rule
    TOOL_SCHEMA = "tool_schema"  # tighten a ToolSpec args schema
    EVAL_FIXTURE = "eval_fixture"  # add a golden / regression test
    CONTRACT_EDIT = "contract_edit"  # bump an IntentContract version


class TypedProposal(BaseModel):
    """A reviewable suggestion produced by an agent run or operator."""

    proposal_id: str = Field(default_factory=lambda: f"prop_{uuid4().hex[:12]}")
    kind: ProposalKind
    target: str = Field(min_length=1, description="What this proposal mutates (key, file, etc.)")
    intent: str = ""
    rationale: str = ""
    diff: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: list[str] = Field(default_factory=list)
    proposed_by: str = "agent"
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    status: str = Field(default="open", description="open | accepted | rejected | superseded")

    def accept(self, reviewer: str) -> "TypedProposal":
        return self.model_copy(update={"status": "accepted", "proposed_by": reviewer})

    def reject(self, reviewer: str, reason: str = "") -> "TypedProposal":
        merged_rationale = self.rationale + (
            f"\nRejected by {reviewer}: {reason}" if reason else ""
        )
        return self.model_copy(update={"status": "rejected", "rationale": merged_rationale})


__all__ = ["ProposalKind", "TypedProposal"]
