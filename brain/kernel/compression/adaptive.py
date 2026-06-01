"""Adaptive sizing — decide *how many* items to keep from the data, not a guess.

Hardcoded caps ("keep 15 rows") are wrong in both directions: they over-keep
redundant data and under-keep diverse data. This module instead measures
information saturation and returns the knee point — the count past which adding
more items stops adding meaningful new information.

The pipeline is three tiers:

  Tier 1 (fast path)   — trivially small or near-duplicate inputs short-circuit.
  Tier 2 (knee)        — Kneedle on a cumulative unique-bigram coverage curve.
  Tier 3 (validation)  — a zlib compression-ratio check nudges K up if the
                         chosen prefix is markedly more redundant than the whole
                         (a sign it is missing diverse tail content).

A ``bias`` multiplier scales the result: >1 keeps more (conservative), <1 keeps
fewer (aggressive). Pure stdlib (hashlib, zlib) — no third-party dependency.
"""

from __future__ import annotations

import hashlib
import zlib
from collections.abc import Sequence


def compute_optimal_k(
    items: Sequence[str],
    *,
    bias: float = 1.0,
    min_k: int = 3,
    max_k: int | None = None,
) -> int:
    """Return how many of ``items`` (in importance order) to keep.

    ``items`` are string renderings of the underlying records/lines. ``bias``
    scales the knee (>1 keep more, <1 keep fewer). ``min_k``/``max_k`` clamp the
    result.
    """
    n = len(items)
    effective_max = max_k if max_k is not None else n
    if n <= 8:
        return min(n, effective_max)

    unique = count_unique_simhash(items)
    if unique <= 3:
        return _clamp(max(min_k, unique), min_k, effective_max)

    curve = _unique_bigram_curve(items)
    knee = find_knee(curve)
    diversity = unique / n

    if knee is None:
        # No saturation — scale keep-fraction with how diverse the items are.
        keep_fraction = 0.3 + 0.7 * diversity
        knee = max(min_k, int(n * keep_fraction))
    elif diversity > 0.7:
        # A shallow knee on highly-diverse data is a weak signal; floor it.
        floor = max(min_k, int(n * (0.3 + 0.7 * diversity)))
        knee = max(knee, floor)

    k = _clamp(int(knee * bias), min_k, effective_max)
    k = _validate_with_zlib(items, k, effective_max)
    return _clamp(k, min_k, effective_max)


def find_knee(curve: list[int]) -> int | None:
    """Kneedle: index (as a 1-based count) of maximum deviation from the
    diagonal of a normalized monotonic curve, or ``None`` if no clear knee."""
    n = len(curve)
    if n < 3:
        return None
    y_min, y_max = curve[0], curve[-1]
    if y_max == y_min:
        return 1
    x_range = n - 1
    y_range = y_max - y_min
    max_diff = -1.0
    knee_idx: int | None = None
    for i in range(n):
        x_norm = i / x_range
        y_norm = (curve[i] - y_min) / y_range
        diff = y_norm - x_norm
        if diff > max_diff:
            max_diff = diff
            knee_idx = i
    if max_diff < 0.05 or knee_idx is None:
        return None
    return knee_idx + 1


def _unique_bigram_curve(items: Sequence[str]) -> list[int]:
    seen: set[tuple[str, str]] = set()
    curve: list[int] = []
    for item in items:
        words = item.lower().split()
        if len(words) < 2:
            seen.add((words[0] if words else "", ""))
        else:
            for j in range(len(words) - 1):
                seen.add((words[j], words[j + 1]))
        curve.append(len(seen))
    return curve


def _simhash(text: str) -> int:
    bits = [0] * 64
    lowered = text.lower()
    for i in range(max(1, len(lowered) - 3)):
        gram = lowered[i : i + 4]
        h = int(hashlib.md5(gram.encode(), usedforsecurity=False).hexdigest()[:16], 16)
        for j in range(64):
            bits[j] += 1 if h & (1 << j) else -1
    fingerprint = 0
    for j in range(64):
        if bits[j] > 0:
            fingerprint |= 1 << j
    return fingerprint


def count_unique_simhash(items: Sequence[str], threshold: int = 3) -> int:
    """Number of distinct content clusters (Hamming distance > ``threshold``)."""
    if not items:
        return 0
    clusters: list[int] = []
    for item in items:
        fp = _simhash(item)
        if not any(bin(fp ^ rep).count("1") <= threshold for rep in clusters):
            clusters.append(fp)
    return len(clusters)


def _validate_with_zlib(items: Sequence[str], k: int, max_k: int, tolerance: float = 0.15) -> int:
    if k >= len(items) or k >= max_k:
        return k
    full = "\n".join(items).encode()
    if len(full) < 200:
        return k
    subset = "\n".join(items[:k]).encode()
    full_ratio = len(zlib.compress(full, 1)) / len(full)
    subset_ratio = len(zlib.compress(subset, 1)) / len(subset) if subset else 1.0
    if abs(full_ratio - subset_ratio) > tolerance:
        return min(int(k * 1.2), max_k)
    return k


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


__all__ = ["compute_optimal_k", "find_knee", "count_unique_simhash"]
