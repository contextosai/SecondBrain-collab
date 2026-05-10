"""Adaptive scoring helpers for hybrid memory retrieval.

Pure-function utilities that turn raw lexical (BM25/FTS) and semantic
similarity numbers into bounded [0, 1] scores suitable for blending.

The key piece is :func:`adaptive_lexical_score` — a logistic sigmoid whose
midpoint and steepness depend on query length. Short keyword queries (1-3
terms) naturally produce small BM25 magnitudes; long sentence queries push
into double digits. A fixed normalization either crushes short queries or
saturates long ones; an adaptive curve keeps both regimes in the same band.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class _SigmoidParams:
    midpoint: float
    steepness: float


# (max_term_count, midpoint, steepness)
# Buckets borrowed from empirical FTS distributions on the SecondBrain corpus.
_SIGMOID_BUCKETS: tuple[tuple[int, _SigmoidParams], ...] = (
    (3, _SigmoidParams(midpoint=5.0, steepness=0.7)),
    (6, _SigmoidParams(midpoint=7.0, steepness=0.6)),
    (9, _SigmoidParams(midpoint=9.0, steepness=0.5)),
    (15, _SigmoidParams(midpoint=10.0, steepness=0.5)),
)
_LONG_QUERY_PARAMS = _SigmoidParams(midpoint=12.0, steepness=0.5)

_TERM_PATTERN = re.compile(r"[a-zA-Z0-9_]{2,}")


def count_query_terms(query: str) -> int:
    """Return the number of indexable terms in a query string."""
    return len(_TERM_PATTERN.findall(query or ""))


def _params_for_query(term_count: int) -> _SigmoidParams:
    for limit, params in _SIGMOID_BUCKETS:
        if term_count <= limit:
            return params
    return _LONG_QUERY_PARAMS


def adaptive_lexical_score(raw_score: float, query: str) -> float:
    """Map a raw BM25-style score into [0, 1] using query-length-adaptive sigmoid.

    Higher raw scores mean stronger lexical match. The midpoint shifts with
    query length so a 1-term and a 12-term query both produce comparable
    normalized values for "this match is solid".
    """
    if raw_score <= 0.0:
        return 0.0
    params = _params_for_query(count_query_terms(query))
    return 1.0 / (1.0 + math.exp(-params.steepness * (raw_score - params.midpoint)))


def combine_scores(
    *,
    semantic: float,
    lexical: float,
    entity_boost: float = 0.0,
    semantic_threshold: float = 0.0,
) -> float:
    """Additive blend of semantic + lexical + entity_boost into [0, 1].

    Semantic is gated at ``semantic_threshold`` before contributing. The
    rationale: a poor semantic match should not be rescued by a lucky BM25
    hit, but a strong semantic match can still benefit from lexical signal.
    """
    sem = max(0.0, min(1.0, semantic))
    lex = max(0.0, min(1.0, lexical))
    boost = max(0.0, min(1.0, entity_boost))

    if sem < semantic_threshold:
        sem = 0.0

    raw = sem + lex + boost
    if raw <= 0.0:
        return 0.0
    return min(1.0, raw / 3.0 * 1.5)


def rrf_fuse(
    rank_lists: list[list[str]],
    *,
    k: int = 60,
    weights: list[float] | None = None,
) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion of multiple ranked id lists.

    ``rank_lists`` is a list of lists; each inner list is ordered from
    most-relevant to least-relevant. The classic RRF score for an id is
    ``sum(weight_i / (k + rank_i))`` over the lists that contain it
    (rank is 1-based). Returns ids sorted by descending score.

    RRF is robust to score-scale differences across retrievers — it only
    cares about ranks. Use it when you don't trust that semantic and
    lexical scores are calibrated to the same range. ``k=60`` is the
    canonical default from the original RRF paper; raising it dampens
    the influence of top-ranks (smoother), lowering it sharpens them.

    ``weights`` (optional) allows asymmetric trust — e.g., weight semantic
    twice as much as lexical with ``[2.0, 1.0]``. Defaults to uniform.
    """
    if not rank_lists:
        return []
    if weights is None:
        weights = [1.0] * len(rank_lists)
    if len(weights) != len(rank_lists):
        raise ValueError("weights length must match rank_lists length")

    scores: dict[str, float] = {}
    for ranked, weight in zip(rank_lists, weights):
        if weight <= 0:
            continue
        seen_in_list: set[str] = set()
        for item_id in ranked:
            if not item_id or item_id in seen_in_list:
                continue
            seen_in_list.add(item_id)
            rank = len(seen_in_list)
            scores[item_id] = scores.get(item_id, 0.0) + weight / (k + rank)

    return sorted(scores.items(), key=lambda row: (-row[1], row[0]))


__all__ = [
    "adaptive_lexical_score",
    "combine_scores",
    "count_query_terms",
    "rrf_fuse",
]
