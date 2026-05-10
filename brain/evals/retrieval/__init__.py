"""Retrieval-quality eval harness.

Loads JSONL goldens of the form::

    {"query": "...", "relevant_chunk_ids": ["path#hash", ...]}
    {"query": "...", "relevant_substrings": ["expected text", ...]}

Either form works — ``relevant_chunk_ids`` matches against returned chunk
IDs (preferred when you have ground-truth IDs), ``relevant_substrings``
matches when any of the strings appears in a returned chunk's content
(useful for hand-authored goldens where chunk IDs aren't stable).

Metrics computed: recall@k, nDCG@k, MRR.
"""

from brain.evals.retrieval.runner import (
    GoldenCase,
    RetrievalEvalResult,
    RetrievalEvalRunner,
)

__all__ = ["GoldenCase", "RetrievalEvalResult", "RetrievalEvalRunner"]
