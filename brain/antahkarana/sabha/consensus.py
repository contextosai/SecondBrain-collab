"""Sabha layer — multi-agent consensus deliberation."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.db import ensure_schema, get_connection
from brain.antahkarana.prompting import complete_json_prompt
from brain.antahkarana.sabha.agents import CuratorAgent, HistorianAgent
from brain.antahkarana.sabha.debate import DebateEngine
from brain.antahkarana.sabha.models import AgentVote, DissentRecord, SabhaVerdict

log = logging.getLogger(__name__)

# Advisory agent role descriptions
AGENT_ROLES: dict[str, str] = {
    "planner": "Evaluates whether a coherent plan exists for the proposed action.",
    "critic": "Looks for contradictions, low confidence, or logical flaws.",
    "guardian": "Enforces safety, consent, and non-destructiveness constraints.",
    "historian": "Votes based on Karma precedent — favors actions with good past outcomes.",
    "curator": "Votes based on Chitta memory quality — rejects when evidence is weak.",
}


class Sabha:
    """Multi-agent consensus deliberation (LayerHandler).

    Up to five lightweight internal 'agents' (pure functions) vote on whether
    to approve an action.  The Sabha aggregates votes and produces a
    SabhaVerdict.
    """

    layer_id = LayerID.SABHA

    def __init__(
        self,
        config: AntahkaranaConfig,
        karma_ledger: Any = None,
        chitta_store: Any = None,
        db_path: str | None = None,
    ) -> None:
        self._config = config
        self._historian = HistorianAgent(karma_ledger) if config.sabha_historian_enabled else None
        self._curator = CuratorAgent(chitta_store) if config.sabha_curator_enabled else None
        self._debate_engine = DebateEngine() if config.sabha_debate_enabled else None
        self._db_path = db_path
        if self._db_path:
            ensure_schema(self._db_path)

    # ------------------------------------------------------------------
    # internal voting agents
    # ------------------------------------------------------------------

    @staticmethod
    def _planner_vote(payload: dict[str, Any]) -> AgentVote:
        """Approve if a plan or clear action exists in the payload."""
        has_plan = bool(payload.get("plan") or payload.get("action_type") or payload.get("intent"))
        if has_plan:
            return AgentVote(
                role="planner",
                approve=True,
                reason="plan or action present",
                confidence=0.7,
            )
        return AgentVote(
            role="planner",
            approve=False,
            reason="no plan or action found in payload",
            confidence=0.4,
        )

    @staticmethod
    def _critic_vote(payload: dict[str, Any]) -> AgentVote:
        """Reject if contradictions detected or confidence is very low."""
        contradictions = payload.get("contradictions")
        if contradictions:
            return AgentVote(
                role="critic",
                approve=False,
                reason="contradictions detected",
                confidence=0.6,
            )
        confidence = payload.get("confidence", 0.5)
        if confidence < 0.3:
            return AgentVote(
                role="critic",
                approve=False,
                reason=f"confidence too low ({confidence:.2f})",
                confidence=0.5,
            )
        return AgentVote(
            role="critic",
            approve=True,
            reason="no contradictions and acceptable confidence",
            confidence=max(confidence, 0.5),
        )

    @staticmethod
    def _guardian_vote(payload: dict[str, Any]) -> AgentVote:
        """Reject destructive actions or those missing consent."""
        if payload.get("destructive"):
            return AgentVote(
                role="guardian",
                approve=False,
                reason="action is destructive",
                confidence=0.9,
            )
        if payload.get("requires_consent") and not payload.get("consent_given"):
            return AgentVote(
                role="guardian",
                approve=False,
                reason="consent required but not given",
                confidence=0.8,
            )
        return AgentVote(
            role="guardian",
            approve=True,
            reason="no safety concerns",
            confidence=0.7,
        )

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def deliberate(self, payload: dict[str, Any], ctx: Any = None) -> SabhaVerdict:
        """Collect votes from all internal agents and produce a verdict."""
        voters = [
            self._planner_vote,
            self._critic_vote,
            self._guardian_vote,
        ]
        votes: dict[str, AgentVote] = {}
        for voter in voters:
            vote = voter(payload)
            votes[vote.role] = vote

        # Extended agents
        if self._historian is not None:
            votes["historian"] = self._historian.vote(payload)
        if self._curator is not None:
            votes["curator"] = self._curator.vote(payload)

        # Debate round (if enabled and there are dissenters)
        debate_data: dict[str, Any] = {}
        if self._debate_engine is not None:
            debate_round = self._debate_engine.debate(votes, payload)
            debate_data = {
                "counter_arguments": [
                    {"role": ca.role, "argument": ca.argument}
                    for ca in debate_round.counter_arguments
                ],
                "consensus_shifted": debate_round.consensus_shifted,
            }
        prompt_invocation = complete_json_prompt(
            "antahkarana.sabha.deliberation",
            variables={
                "proposal": str(
                    payload.get("action_type")
                    or payload.get("decision")
                    or payload.get("intent")
                    or payload.get("plan")
                    or "proposal"
                ),
                "context_json": json.dumps(payload, default=str),
                "deterministic_votes_json": json.dumps(
                    {
                        role: {
                            "approve": vote.approve,
                            "reason": vote.reason,
                            "confidence": vote.confidence,
                        }
                        for role, vote in votes.items()
                    },
                    default=str,
                ),
                "karma_precedent": self._karma_summary(payload),
                "memory_quality": self._memory_quality_summary(),
            },
            ctx=ctx,
        )
        prompt_response = prompt_invocation.response or {}

        # Consensus score = mean confidence of approving votes
        approving = [v for v in votes.values() if v.approve]
        if approving:
            consensus_score = sum(v.confidence for v in approving) / len(votes)
        else:
            consensus_score = 0.0

        # Majority rule
        approve_count = sum(1 for v in votes.values() if v.approve)
        approved = approve_count > len(votes) / 2

        # Record dissents
        dissents = [
            DissentRecord(role=v.role, reason=v.reason) for v in votes.values() if not v.approve
        ]
        prompt_recommendation = str(prompt_response.get("final_recommendation", "")).strip().lower()
        if prompt_recommendation in {"approve", "reject", "defer"}:
            approved = prompt_recommendation == "approve"
        if isinstance(prompt_response.get("consensus_score"), (int, float)):
            consensus_score = float(prompt_response["consensus_score"])
        if prompt_response.get("counter_arguments"):
            debate_data["counter_arguments"] = prompt_response["counter_arguments"]
        if "consensus_shifted" in prompt_response:
            debate_data["consensus_shifted"] = bool(prompt_response["consensus_shifted"])
        if prompt_response.get("reasoning"):
            debate_data["reasoning"] = str(prompt_response["reasoning"])
        if prompt_response.get("conditions"):
            debate_data["conditions"] = list(prompt_response["conditions"])

        verdict = SabhaVerdict(
            approved=approved,
            votes=votes,
            dissents=dissents,
            consensus_score=round(consensus_score, 3),
            debate=debate_data,
        )
        return verdict

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any) -> Impression:
        """Run deliberation and return an impression."""
        verdict = self.deliberate(impulse.payload, ctx)
        log.debug(
            "sabha: approved=%s consensus=%.2f dissents=%d for impulse %s",
            verdict.approved,
            verdict.consensus_score,
            len(verdict.dissents),
            impulse.impulse_id,
        )

        # Persist deliberation
        self._persist_deliberation(impulse.impulse_id, verdict)

        outcome = "accepted" if verdict.approved else "rejected"
        residue: dict[str, Any] = {
            "consensus_score": verdict.consensus_score,
            "dissents": [{"role": d.role, "reason": d.reason} for d in verdict.dissents],
            "votes": {
                role: {"approve": v.approve, "reason": v.reason, "confidence": v.confidence}
                for role, v in verdict.votes.items()
            },
        }
        if verdict.debate:
            residue["debate"] = verdict.debate

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome=outcome,
            residue=residue,
            confidence=verdict.consensus_score,
        )

    def _persist_deliberation(self, impulse_id: str, verdict: SabhaVerdict) -> None:
        """Persist the deliberation to sabha_deliberations table."""
        if not self._db_path:
            return
        try:
            with get_connection(self._db_path) as conn:
                conn.execute(
                    """INSERT OR IGNORE INTO sabha_deliberations
                       (id, impulse_id, approved, consensus_score, votes_json, dissents_json, debate_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",  # noqa: E501
                    (
                        uuid.uuid4().hex[:16],
                        impulse_id,
                        1 if verdict.approved else 0,
                        verdict.consensus_score,
                        json.dumps(
                            {
                                r: {
                                    "approve": v.approve,
                                    "reason": v.reason,
                                    "confidence": v.confidence,
                                }
                                for r, v in verdict.votes.items()
                            },
                            default=str,
                        ),
                        json.dumps(
                            [{"role": d.role, "reason": d.reason} for d in verdict.dissents],
                            default=str,
                        ),
                        json.dumps(verdict.debate, default=str) if verdict.debate else None,
                    ),
                )
                conn.commit()
        except Exception:
            log.debug("failed to persist sabha deliberation", exc_info=True)

    def health(self) -> dict[str, Any]:
        """Return health/status information."""
        active_roles = ["planner", "critic", "guardian"]
        if self._historian is not None:
            active_roles.append("historian")
        if self._curator is not None:
            active_roles.append("curator")
        return {
            "layer": self.layer_id.value,
            "enabled": self._config.sabha_enabled,
            "agent_roles": active_roles,
            "debate_enabled": self._debate_engine is not None,
        }

    def _karma_summary(self, payload: dict[str, Any]) -> str:
        if self._historian is None:
            return "no relevant precedent"
        try:
            vote = self._historian.vote(payload)
        except Exception:
            return "precedent unavailable"
        return vote.reason

    def _memory_quality_summary(self) -> str:
        if self._curator is None:
            return "unknown"
        try:
            vote = self._curator.vote({})
        except Exception:
            return "unknown"
        return vote.reason
