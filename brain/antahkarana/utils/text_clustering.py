"""Shared text-clustering utilities for the Antahkarana stack.

Previously duplicated across synthesis.py, consolidation_pipeline.py,
pattern_detector.py, temporal.py, and manas/prediction.py.  Single
authoritative implementation.

Public API
----------
keywords(text) -> frozenset[str]
    Extract meaningful keywords (alpha, len≥3, not stopword).

jaccard(a, b) -> float
    Intersection-over-union on two frozenset[str].

dominant_topic(items, *, key) -> str
    Most-frequent non-stop word across a collection.

cluster(items, *, key, threshold) -> list[list[T]]
    Greedy single-linkage clustering by Jaccard similarity.
    Pre-computes keyword sets once — O(N²) comparisons, O(N) keyword calls.
"""

from __future__ import annotations

import re
from typing import Any, Callable, TypeVar

T = TypeVar("T")

# ── Stop-word set ──────────────────────────────────────────────────────────────

_STOP_WORDS: frozenset[str] = frozenset(
    "a an the is are was were be been being have has had do does did will would could "
    "should may might shall can it its this that these those of in on at to for with "
    "from by about through over under into out up down and but or nor so yet".split()
)

# ── Core helpers ───────────────────────────────────────────────────────────────


def keywords(text: str) -> frozenset[str]:
    """Extract meaningful keywords: alpha tokens, len≥3, not a stopword."""
    words = re.findall(r"[a-zA-Z]{3,}", text.lower())
    return frozenset(w for w in words if w not in _STOP_WORDS)


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    """Intersection-over-union similarity between two keyword sets."""
    if not a and not b:
        return 0.0
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)


def dominant_topic(
    items: list[Any],
    *,
    key: Callable[[Any], str] | None = None,
) -> str:
    """Return the most-frequent meaningful keyword across *items*.

    Parameters
    ----------
    items:
        List of objects whose text we want to analyse.
    key:
        Callable to extract text from each item (default: ``str(item)``).
    """
    if key is None:
        key = str
    freq: dict[str, int] = {}
    for item in items:
        for w in keywords(key(item)):
            if len(w) > 3:
                freq[w] = freq.get(w, 0) + 1
    return max(freq, key=freq.get) if freq else "unknown"  # type: ignore[arg-type]


def cluster(
    items: list[T],
    *,
    key: Callable[[T], str],
    threshold: float = 0.20,
) -> list[list[T]]:
    """Greedy single-linkage clustering by Jaccard similarity.

    Compares each item against every existing cluster member.  An item
    joins the first cluster for which *any* member has Jaccard ≥ threshold.

    Complexity: O(N²) comparisons in the worst case; keyword sets are
    pre-computed once per item (O(N) calls to ``keywords()``).

    Parameters
    ----------
    items:
        Items to cluster.
    key:
        Extract text string from each item for keyword computation.
    threshold:
        Minimum Jaccard similarity to join a cluster.

    Returns
    -------
    list[list[T]]
        Ordered list of clusters; singletons are included.
    """
    if not items:
        return []

    # Pre-compute keyword sets once
    ksets: list[frozenset[str]] = [keywords(key(item)) for item in items]

    clusters: list[list[int]] = []
    assigned = [False] * len(items)

    for i in range(len(items)):
        if assigned[i]:
            continue
        cl: list[int] = [i]
        assigned[i] = True
        for j in range(i + 1, len(items)):
            if assigned[j]:
                continue
            # Join if similar to any existing cluster member
            for ci in cl:
                if jaccard(ksets[ci], ksets[j]) >= threshold:
                    cl.append(j)
                    assigned[j] = True
                    break
        clusters.append(cl)

    return [[items[i] for i in cl] for cl in clusters]
