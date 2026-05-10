"""Sabha — debate engine: one round of counter-arguments from dissenters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.sabha.models import AgentVote


@dataclass
class CounterArgument:
    """A counter-argument from a dissenting agent."""

    role: str
    argument: str
    original_reason: str


@dataclass
class DebateRound:
    """Result of one round of debate."""

    counter_arguments: list[CounterArgument] = field(default_factory=list)
    consensus_shifted: bool = False
    final_consensus_score: float = 0.0


class DebateEngine:
    """Run one round of debate: dissenters produce counter-arguments,
    and approvers may shift their vote if the counter-argument is strong.

    This is deterministic — counter-arguments are generated from the
    dissenter's reason, and vote shifts are based on heuristic rules.
    """

    def debate(
        self,
        votes: dict[str, AgentVote],
        payload: dict[str, Any],
    ) -> DebateRound:
        dissenters = {r: v for r, v in votes.items() if not v.approve}
        approvers = {r: v for r, v in votes.items() if v.approve}

        if not dissenters:
            score = sum(v.confidence for v in votes.values()) / max(len(votes), 1)
            return DebateRound(consensus_shifted=False, final_consensus_score=round(score, 3))

        counter_args: list[CounterArgument] = []
        for role, vote in dissenters.items():
            counter_args.append(
                CounterArgument(
                    role=role,
                    argument=f"{role} objects: {vote.reason}",
                    original_reason=vote.reason,
                )
            )

        # Check if any approver should shift based on high-confidence dissent
        shifted = False
        for d_role, d_vote in dissenters.items():
            if d_vote.confidence >= 0.8:
                # High-confidence dissent can shift low-confidence approvers
                for a_role, a_vote in list(approvers.items()):
                    if a_vote.confidence < 0.5:
                        votes[a_role] = AgentVote(
                            role=a_role,
                            approve=False,
                            reason=f"shifted by {d_role}: {d_vote.reason}",
                            confidence=a_vote.confidence,
                        )
                        shifted = True

        # Recalculate consensus
        all_conf = [v.confidence for v in votes.values() if v.approve]
        if all_conf:
            score = sum(all_conf) / len(votes)
        else:
            score = 0.0

        return DebateRound(
            counter_arguments=counter_args,
            consensus_shifted=shifted,
            final_consensus_score=round(score, 3),
        )
