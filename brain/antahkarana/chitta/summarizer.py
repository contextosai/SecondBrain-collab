"""Chitta — memory summarization: compress N memories into one summary."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.chitta.models import ChittaMemory


class MemorySummarizer:
    """Compress a batch of related memories into a single summary memory.

    Purely deterministic — concatenates content and merges metadata.
    The original memories are marked as superseded.
    """

    def summarize(
        self,
        memories: list[ChittaMemory],
        store_type: str | None = None,
    ) -> tuple[ChittaMemory, list[ChittaMemory]]:
        """Return (summary_memory, updated_originals_with_superseded_flag).

        The caller is responsible for persisting the changes.
        """
        if not memories:
            raise ValueError("Need at least one memory to summarize")

        # Determine store type from majority
        if store_type is None:
            type_counts: dict[str, int] = {}
            for m in memories:
                type_counts[m.store_type] = type_counts.get(m.store_type, 0) + 1
            store_type = max(type_counts, key=type_counts.get)  # type: ignore[arg-type]

        # Build summary content
        snippets = []
        for m in memories:
            snippet = m.content[:200].strip()
            if snippet:
                snippets.append(snippet)
        combined = " | ".join(snippets)
        # Truncate to reasonable length
        if len(combined) > 1000:
            combined = combined[:997] + "..."

        # Merge metadata
        merged_meta: dict[str, Any] = {}
        for m in memories:
            for k, v in m.metadata.items():
                if k not in merged_meta:
                    merged_meta[k] = v

        # Average importance, max strength
        avg_importance = sum(m.importance for m in memories) / len(memories)
        max_strength = max(m.strength for m in memories)
        original_ids = ",".join(m.id for m in memories)

        summary = ChittaMemory(
            id=uuid.uuid4().hex[:16],
            store_type=store_type,
            content=combined,
            metadata={**merged_meta, "summary_source_count": len(memories)},
            importance=round(avg_importance, 4),
            strength=max_strength,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        # Attach summary_of as an attribute we can use when persisting
        summary.consolidated_from = original_ids

        # Mark originals as superseded (caller persists)
        updated: list[ChittaMemory] = []
        for m in memories:
            # We use metadata to flag superseded since the field may not be on the dataclass
            m.metadata["superseded_by"] = summary.id
            updated.append(m)

        return summary, updated
