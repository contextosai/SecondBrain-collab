"""Citation grading for grounded answers."""

from __future__ import annotations

import re
from typing import Any

_CITATION_PATTERN = re.compile(r"\[([a-zA-Z0-9_\-]+)\]")


def grade_citations(
    answer: str,
    retrieved_chunk_ids: set[str],
    expected_evidence_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Grade citation quality in an answer.

    Returns:
        - cited_ids: all cited chunk IDs found in answer
        - valid_citations: cited IDs that are in retrieved set
        - invalid_citations: cited IDs not in retrieved set
        - precision: fraction of citations that are valid
        - recall: fraction of expected evidence cited (if expected_evidence_ids given)
        - citation_density: citations per 100 words
    """
    cited_ids = list(set(_CITATION_PATTERN.findall(answer)))
    valid = [c for c in cited_ids if c in retrieved_chunk_ids]
    invalid = [c for c in cited_ids if c not in retrieved_chunk_ids]

    precision = len(valid) / len(cited_ids) if cited_ids else 0.0

    recall = 0.0
    if expected_evidence_ids:
        cited_set = set(cited_ids)
        hits = sum(1 for e in expected_evidence_ids if e in cited_set)
        recall = hits / len(expected_evidence_ids)

    word_count = max(1, len(answer.split()))
    density = (len(cited_ids) / word_count) * 100

    return {
        "cited_ids": cited_ids,
        "valid_citations": valid,
        "invalid_citations": invalid,
        "precision": precision,
        "recall": recall,
        "citation_density": density,
    }
