"""Selection utilities for travel Mind Evolution."""

from __future__ import annotations

import math
import random
from typing import Sequence

from brain.travel.evolution.types import Candidate


def softmax(values: Sequence[float], *, temperature: float = 1.0) -> list[float]:
    """Compute temperature-scaled softmax probabilities."""

    if temperature <= 0:
        raise ValueError("temperature must be > 0")
    if not values:
        return []
    scaled = [float(v) / temperature for v in values]
    max_value = max(scaled)
    exps = [math.exp(v - max_value) for v in scaled]
    total = sum(exps)
    if total <= 0:
        return [1.0 / len(values)] * len(values)
    return [v / total for v in exps]


def sample_weighted_index(rng: random.Random, probs: Sequence[float]) -> int:
    """Sample one index from a categorical probability list."""

    if not probs:
        raise ValueError("probs must be non-empty")
    x = rng.random()
    cdf = 0.0
    for idx, p in enumerate(probs):
        cdf += float(p)
        if x <= cdf:
            return idx
    return len(probs) - 1


def sample_parents(
    *,
    rng: random.Random,
    population: Sequence[Candidate],
    n_parent: int,
    pr_no_parents: float,
    temperature: float = 1.0,
) -> list[Candidate]:
    """Boltzmann tournament parent selection with explicit no-parent branch."""

    if n_parent < 1:
        raise ValueError("n_parent must be >= 1")
    if not (0.0 <= pr_no_parents <= 1.0):
        raise ValueError("pr_no_parents must be within [0,1]")
    if not population:
        return []

    if rng.random() < pr_no_parents:
        return []

    k = rng.randint(1, min(n_parent, len(population)))
    pool = list(population)
    chosen: list[Candidate] = []
    for _ in range(k):
        probs = softmax([cand.score for cand in pool], temperature=temperature)
        idx = sample_weighted_index(rng, probs)
        chosen.append(pool.pop(idx))
        if not pool:
            break
    return chosen
