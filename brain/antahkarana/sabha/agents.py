"""Sabha — additional advisory agents: Historian and Curator."""

from __future__ import annotations

from typing import Any

from brain.antahkarana.sabha.models import AgentVote


class HistorianAgent:
    """Votes based on Karma precedent — favors actions with good past outcomes."""

    def __init__(self, karma_ledger: Any = None) -> None:
        self._karma = karma_ledger

    def vote(self, payload: dict[str, Any]) -> AgentVote:
        if self._karma is None:
            return AgentVote(role="historian", approve=True, reason="no karma data", confidence=0.4)

        action_type = payload.get("action_type") or payload.get("decision") or ""
        try:
            regrets = self._karma.get_regrets()
            lessons = self._karma.get_lessons()
        except Exception:
            return AgentVote(
                role="historian", approve=True, reason="karma unavailable", confidence=0.3
            )

        matching_regrets = [r for r in regrets if r.action_type.lower() == action_type.lower()]
        if matching_regrets:
            return AgentVote(
                role="historian",
                approve=False,
                reason=f"prior regret on '{action_type}': {matching_regrets[0].lesson or 'no lesson'}",  # noqa: E501
                confidence=0.7,
            )

        # Positive precedent
        matching_good = [
            lesson_entry
            for lesson_entry in lessons
            if lesson_entry.action_type.lower() == action_type.lower()
            and lesson_entry.outcome == "success"
        ]
        if matching_good:
            return AgentVote(
                role="historian",
                approve=True,
                reason=f"positive precedent for '{action_type}'",
                confidence=0.7,
            )

        return AgentVote(
            role="historian", approve=True, reason="no relevant precedent", confidence=0.5
        )


class CuratorAgent:
    """Votes based on Chitta memory quality — rejects when evidence is weak."""

    def __init__(self, chitta_store: Any = None) -> None:
        self._chitta = chitta_store

    def vote(self, payload: dict[str, Any]) -> AgentVote:
        if self._chitta is None:
            return AgentVote(role="curator", approve=True, reason="no chitta data", confidence=0.4)

        try:
            stats = self._chitta.stats()
        except Exception:
            return AgentVote(
                role="curator", approve=True, reason="chitta unavailable", confidence=0.3
            )

        total = stats.get("total_memories", 0)
        avg_strength = stats.get("avg_strength", 0.0)

        if total == 0:
            return AgentVote(
                role="curator",
                approve=False,
                reason="no memories to support decision",
                confidence=0.6,
            )

        if avg_strength < 0.3:
            return AgentVote(
                role="curator",
                approve=False,
                reason=f"memory quality is low (avg strength: {avg_strength:.2f})",
                confidence=0.5,
            )

        return AgentVote(
            role="curator",
            approve=True,
            reason=f"memory store healthy ({total} memories, avg strength: {avg_strength:.2f})",
            confidence=0.6,
        )
