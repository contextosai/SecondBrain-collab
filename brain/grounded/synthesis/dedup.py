"""Deduplication for synthetic QA datasets."""

from __future__ import annotations

from brain.grounded.synthesis.qa_generator import SyntheticQA


def dedup_qa_pairs(
    pairs: list[SyntheticQA],
    *,
    existing_hashes: set[str] | None = None,
) -> list[SyntheticQA]:
    """Remove duplicate QA pairs by content hash."""
    seen = set(existing_hashes or set())
    unique: list[SyntheticQA] = []
    for qa in pairs:
        h = qa.content_hash
        if h and h not in seen:
            seen.add(h)
            unique.append(qa)
        elif not h:
            unique.append(qa)
    return unique
