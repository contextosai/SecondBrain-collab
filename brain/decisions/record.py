"""Runtime DecisionRecord Pydantic model.

Fields are organized around the Antahkarana runtime responsibility model:

* **Identity & Intent** (Ahamkara / Sankalpa) — *who* decided and *why*
* **Reasoning Process** (Buddhi) — *how* the decision was reached
* **Resolution** (Nirnaya) — the outcome
* **Feedback & Wisdom** (Karma / Chitta) — learning from the decision
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

log = logging.getLogger(__name__)
_INSTITUTIONAL_METADATA_KEY = "institutional_governance"
_CONTEXTOS_AUDIT_METADATA_KEY = "contextos_audit"


class DecisionStatus(str, Enum):
    DECIDED = "DECIDED"
    DEFERRED = "DEFERRED"
    REJECTED = "REJECTED"
    ESCALATED = "ESCALATED"
    IN_FLIGHT = "in_flight"  # decided; implementation underway
    CLOSED = "closed"  # decided; outcome verified and archived


class DecisionActorType(str, Enum):
    """Who made the decision — polymorphic across humans, agents, and system.

    * ``USER`` — a human-typed decision (CLI ``sb decide``, chat, vault edit).
    * ``AGENT`` — emitted by one of SB's agents (meeting copilot, data agent,
      marketing orchestrator, etc.). ``actor_id`` carries the agent slug.
    * ``SYSTEM`` — platform-emitted (runtime sweeps, health checks, etc.).
    """

    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"


class RuntimeDecisionRecord(BaseModel):
    """A single runtime decision record with full audit schema."""

    # --- core identity ---
    record_id: str = Field(default_factory=lambda: f"dr_{uuid4().hex[:16]}")
    decision_key: str = Field(min_length=1)
    decision_version: str = Field(default="1.0.0")
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    status: DecisionStatus = DecisionStatus.DECIDED

    # --- polymorphic actor ---
    # ``actor_type`` + ``actor_id`` together identify *who* produced the
    # decision. Defaults keep existing call-sites compatible while new
    # agent-emitting paths populate ``actor_type=AGENT`` + the agent slug.
    actor_type: DecisionActorType = DecisionActorType.USER
    actor_id: str = Field(
        default="",
        description="Stable identifier for the actor (agent slug, user id, subsystem name).",
    )

    # --- Identity & Intent (Ahamkara / Sankalpa) ---
    intent_ref: str = Field(
        default="", description="Link to the goal or intent that triggered the decision"
    )
    context_snapshot_hash: str = Field(
        default="", description="Hash of context items used during deliberation"
    )
    subject_ids: list[str] = Field(default_factory=list)
    inputs_refs: dict[str, str] = Field(default_factory=dict)

    # --- Reasoning Process (Buddhi) ---
    strategy: str = Field(
        default="", description="Logic path chosen (e.g. direct_answer, synthetic_reasoning)"
    )
    alternatives_considered: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Rejected options with rationale: [{option, reason}, ...]",
    )
    output: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    rationale: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: list[str] = Field(default_factory=list)

    # --- Reversibility linkage (Survival Layer) ---
    # When a decision *reverses* a prior action these bind the causal chain so
    # the audit story shows the action and its undoing as one narrative. All
    # default-empty, so non-reversal records are unaffected.
    reverses_call_id: str = Field(
        default="", description="call_id of the original tool action being reversed"
    )
    reverses_mutation_ref: str = Field(
        default="", description="mutation_id of the specific mutation being undone"
    )
    reverses_record_hash: str = Field(
        default="", description="record hash of the decision being reversed (causal link)"
    )
    assumption_refs: list[str] = Field(
        default_factory=list,
        description="Conditions that justified the action; invalidation may trigger reversal",
    )

    # --- Feedback & Wisdom (Karma / Chitta) ---
    tags: list[str] = Field(
        default_factory=list, description="Category labels (e.g. architecture, security)"
    )
    regret_check: str = Field(
        default="", description="Reference to past failures that influenced this decision"
    )

    # --- governance / audit ---
    policy_result: dict[str, Any] = Field(default_factory=dict)
    policy_decisions: list[dict[str, Any]] = Field(default_factory=list)
    approvals: list[dict[str, Any]] = Field(default_factory=list)
    controls_active: list[str] = Field(default_factory=list)
    tool_lineage: list[dict[str, Any]] = Field(default_factory=list)
    scorecard: dict[str, Any] = Field(default_factory=dict)
    budget_usage: dict[str, Any] = Field(default_factory=dict)
    lineage: dict[str, Any] = Field(default_factory=dict)
    replay: dict[str, Any] = Field(default_factory=dict)
    audit: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    mode: str = Field(default="deliberative")
    owner_role: str = Field(default="planner")
    decision_right: str = Field(default="propose")
    approval_gate: str | None = None
    challenge_refs: list[str] = Field(default_factory=list)
    verification_refs: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    reconciliation_status: str = Field(default="none")

    @model_validator(mode="before")
    @classmethod
    def _load_governance_from_metadata(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        metadata = data.get("metadata")
        if not isinstance(metadata, dict):
            return data
        contextos_audit = metadata.get(_CONTEXTOS_AUDIT_METADATA_KEY)
        if isinstance(contextos_audit, dict):
            data["metadata"] = {
                key: value
                for key, value in metadata.items()
                if key != _CONTEXTOS_AUDIT_METADATA_KEY
            }
            for field_name in (
                "policy_decisions",
                "approvals",
                "controls_active",
                "tool_lineage",
                "scorecard",
                "replay",
                "audit",
                "reverses_call_id",
                "reverses_mutation_ref",
                "reverses_record_hash",
                "assumption_refs",
            ):
                if field_name not in data and field_name in contextos_audit:
                    data[field_name] = contextos_audit[field_name]
            metadata = data["metadata"]
        governance = metadata.get(_INSTITUTIONAL_METADATA_KEY)
        if not isinstance(governance, dict):
            return data
        data["metadata"] = {
            key: value for key, value in metadata.items() if key != _INSTITUTIONAL_METADATA_KEY
        }
        for field_name in (
            "mode",
            "owner_role",
            "decision_right",
            "approval_gate",
            "challenge_refs",
            "verification_refs",
            "uncertainty",
            "contradictions",
            "reconciliation_status",
        ):
            if field_name not in data and field_name in governance:
                data[field_name] = governance[field_name]
        return data

    @model_validator(mode="after")
    def _warn_low_confidence_without_rationale(self) -> "RuntimeDecisionRecord":
        """Soft schema-drift guard: log a warning when confidence < 1.0 but rationale is empty."""
        if self.confidence < 1.0 and not self.rationale:
            log.warning(
                "Decision %s has confidence=%.2f but empty rationale — consider documenting reasoning",  # noqa: E501
                self.decision_key,
                self.confidence,
            )
        return self

    @property
    def age_days(self) -> int:
        """Days elapsed since this decision was recorded."""
        try:
            ts = datetime.fromisoformat(self.timestamp.replace("Z", "+00:00"))
            return max(0, (datetime.now(timezone.utc) - ts).days)
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return 0

    def review_priority(self) -> int:
        """0–100 urgency score for the decision watchlist.

        Returns 0 for terminal states (CLOSED, REJECTED) and for decisions
        that are too recent to need review. Higher = needs attention sooner.
        """
        if self.status in (DecisionStatus.CLOSED, DecisionStatus.REJECTED):
            return 0
        age = self.age_days
        if self.status == DecisionStatus.IN_FLIGHT:
            # In-flight decisions need check-ins after 30 days
            if age > 60:
                return min(65 + age - 60, 90)
            if age > 30:
                return 55
            return 0
        if self.status == DecisionStatus.DEFERRED:
            if age > 60:
                return min(55 + age - 60, 85)
            if age > 30:
                return 45
            return 0
        # DECIDED — still unverified
        if age > 60:
            return min(70 + age - 60, 95)
        if age > 30:
            return 65
        if age > 14:
            return 50
        return 0

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def governance_payload(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "owner_role": self.owner_role,
            "decision_right": self.decision_right,
            "approval_gate": self.approval_gate,
            "challenge_refs": list(self.challenge_refs),
            "verification_refs": list(self.verification_refs),
            "uncertainty": list(self.uncertainty),
            "contradictions": list(self.contradictions),
            "reconciliation_status": self.reconciliation_status,
        }

    def storage_metadata(self) -> dict[str, Any]:
        payload = dict(self.metadata)
        payload[_INSTITUTIONAL_METADATA_KEY] = self.governance_payload()
        payload[_CONTEXTOS_AUDIT_METADATA_KEY] = {
            "policy_decisions": list(self.policy_decisions),
            "approvals": list(self.approvals),
            "controls_active": list(self.controls_active),
            "tool_lineage": list(self.tool_lineage),
            "scorecard": dict(self.scorecard),
            "replay": dict(self.replay),
            "audit": dict(self.audit),
        }
        return payload
