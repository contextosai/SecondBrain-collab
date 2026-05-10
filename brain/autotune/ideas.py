"""Persistent idea memory for autotune research."""

from __future__ import annotations

import re
import uuid

from brain.autotune.schemas import IdeaRecord
from brain.autotune.store import AutotuneStore

_IDEA_STATUSES = {"proposed", "tried", "kept", "rejected", "paused"}


class IdeaMemory:
    """Manage proposed and historical research ideas."""

    def __init__(self, store: AutotuneStore):
        self.store = store

    def add(
        self,
        *,
        lane: str,
        source: str,
        title: str,
        hypothesis: str,
        expected_effect: str | None,
        mutation_strategy: str,
        target_files: list[str],
        tags: list[str] | None = None,
        priority: float = 1.0,
    ) -> IdeaRecord:
        idea = IdeaRecord(
            idea_id=self._idea_id(lane, title),
            lane=lane,
            source=source,
            title=title,
            hypothesis=hypothesis,
            expected_effect=expected_effect,
            mutation_strategy=mutation_strategy,
            target_files=target_files,
            tags=tags or [],
            priority=priority,
        )
        return self.store.save_idea(idea)

    def mark_status(
        self, idea_id: str, *, status: str, related_run: str | None = None
    ) -> IdeaRecord:
        if status not in _IDEA_STATUSES:
            raise ValueError(f"Invalid idea status: {status}")
        idea = self.store.get_idea(idea_id)
        if idea is None:
            raise KeyError(f"Unknown autotune idea: {idea_id}")
        related_runs = list(idea.related_runs)
        if related_run and related_run not in related_runs:
            related_runs.append(related_run)
        updated = idea.model_copy(update={"status": status, "related_runs": related_runs})
        return self.store.save_idea(updated)

    def next_for_lane(self, lane: str) -> IdeaRecord | None:
        ideas = self.store.list_ideas(lane=lane, status="proposed", limit=20)
        return ideas[0] if ideas else None

    def retrieve(self, *, lane: str, text: str) -> list[IdeaRecord]:
        exact = self.store.search_ideas(lane=lane, text=text, limit=10)
        if exact:
            return exact
        tags = [token for token in re.split(r"[^a-z0-9]+", text.lower()) if token]
        results: list[IdeaRecord] = []
        for idea in self.store.list_ideas(lane=lane, limit=20):
            haystack = " ".join(
                [idea.title, idea.hypothesis, idea.expected_effect or "", " ".join(idea.tags)]
            ).lower()
            if any(tag in haystack for tag in tags):
                results.append(idea)
        return results

    @staticmethod
    def _idea_id(lane: str, title: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:32] or "idea"
        return f"{lane}-{slug}-{uuid.uuid4().hex[:8]}"
