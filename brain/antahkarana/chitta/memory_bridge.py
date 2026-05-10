"""Bridge: Chitta (antahkarana) → MemoryStore (brain.memory).

High-importance Chitta memories are persisted to the long-term MemoryStore so
they survive Antahkarana restarts and are available for semantic search across
the full agent harness.  Called after the Chitta consolidation step in
CognitiveLoop — closes Gap #1 (Chitta ↔ MemoryStore disconnect).
"""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from brain.antahkarana.chitta.models import ChittaMemory
    from brain.memory.store import MemoryStore

log = logging.getLogger(__name__)

_MIN_IMPORTANCE: float = 0.4  # Only persist memories above this threshold
_MAX_CONTENT_LEN: int = 800


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.strip().lower().encode()).hexdigest()


def persist_chitta_to_ltm(
    memories: list["ChittaMemory"],
    memory_store: "MemoryStore",
    *,
    min_importance: float = _MIN_IMPORTANCE,
    source_tag: str = "antahkarana.chitta",
) -> int:
    """Persist high-importance Chitta memories to MemoryStore as LongTermMemory.

    Parameters
    ----------
    memories:
        List of ChittaMemory entries to evaluate.
    memory_store:
        The MemoryStore instance to write to.
    min_importance:
        Only persist memories with ``importance >= min_importance``.
    source_tag:
        Source label stored in LongTermMemory.source_type.

    Returns
    -------
    int
        Number of memories successfully persisted.
    """
    from brain.memory.models import LongTermMemory

    persisted = 0
    for mem in memories:
        if mem.importance < min_importance:
            continue
        try:
            # Prefix content with store_type for easy retrieval categorization
            content = f"[{mem.store_type}] {mem.content}"[:_MAX_CONTENT_LEN]
            ltm = LongTermMemory(
                memory_id=f"chitta_{mem.id}",
                status="active",
                category=f"chitta.{mem.store_type}",
                content=content,
                content_hash=_content_hash(content),
                importance=min(1.0, mem.importance),
                source_type=source_tag,
                metadata={
                    "chitta_id": mem.id,
                    "importance": mem.importance,
                    "strength": mem.strength,
                    "access_count": mem.access_count,
                    "source_impulse_id": mem.source_impulse_id,
                },
            )
            memory_store.ltm_add(ltm, dedup=True)
            persisted += 1
        except Exception:
            log.debug("Failed to persist chitta memory %s to MemoryStore", mem.id, exc_info=True)

    if persisted:
        log.info(
            "chitta→memory_store: persisted %d/%d memories (min_importance=%.2f)",
            persisted,
            len(memories),
            min_importance,
        )
    return persisted
