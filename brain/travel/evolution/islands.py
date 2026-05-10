"""Island population management for travel Mind Evolution."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Sequence

from brain.travel.evolution.types import Candidate, IslandState


def add_candidates(
    island: IslandState,
    incoming: Iterable[Candidate],
    *,
    population_cap: int | None = None,
) -> None:
    """Merge candidates into an island with exact-hash dedupe and optional cap."""

    by_hash: dict[str, Candidate] = {cand.normalized_hash: cand for cand in island.population}
    for cand in incoming:
        current = by_hash.get(cand.normalized_hash)
        if current is None:
            by_hash[cand.normalized_hash] = cand
            continue
        if _is_better(cand, current):
            by_hash[cand.normalized_hash] = cand

    merged = sorted(by_hash.values(), key=_candidate_sort_key, reverse=True)
    if population_cap is not None and population_cap > 0:
        merged = merged[:population_cap]
    island.population = merged


def mean_score(island: IslandState) -> float:
    """Return arithmetic mean fitness for an island population."""

    if not island.population:
        return 0.0
    return sum(c.score for c in island.population) / float(len(island.population))


def top_k(population: Sequence[Candidate], k: int) -> list[Candidate]:
    """Return top-k candidates by fitness with deterministic tie-breaking."""

    if k <= 0:
        return []
    return sorted(population, key=_candidate_sort_key, reverse=True)[:k]


def top_k_from_island(island: IslandState, k: int) -> list[Candidate]:
    """Return top-k candidates from one island."""

    return top_k(island.population, k)


def global_top_k(islands: Sequence[IslandState], k: int) -> list[Candidate]:
    """Return global top-k candidates across islands."""

    all_candidates: list[Candidate] = []
    for island in islands:
        all_candidates.extend(island.population)
    return top_k(all_candidates, k)


def migrate_from_island(
    islands: list[IslandState],
    *,
    source_index: int,
    n_emigrate: int,
    generation: int,
    population_cap: int | None = None,
) -> list[Candidate]:
    """Cyclic migration from one island to next island (N -> 1)."""

    if not islands or n_emigrate <= 0:
        return []
    source = islands[source_index]
    target = islands[(source_index + 1) % len(islands)]
    emigrants = top_k_from_island(source, n_emigrate)
    clones = [cand.clone_for_island(target.island_id, generation) for cand in emigrants]
    add_candidates(target, clones, population_cap=population_cap)
    return clones


def select_low_mean_islands(islands: Sequence[IslandState], n_reset: int) -> list[int]:
    """Return island ids with lowest mean score, ascending by quality."""

    if n_reset <= 0:
        return []
    scored = sorted(
        ((island.island_id, mean_score(island)) for island in islands),
        key=lambda item: (item[1], item[0]),
    )
    return [island_id for island_id, _ in scored[: min(n_reset, len(scored))]]


def replace_island_population(
    island: IslandState,
    seeds: Sequence[Candidate],
    *,
    generation: int,
    population_cap: int | None = None,
) -> None:
    """Retire island and replace it with cloned seed candidates."""

    island.population = []
    clones = [cand.clone_for_island(island.island_id, generation) for cand in seeds]
    add_candidates(island, clones, population_cap=population_cap)


def _is_better(a: Candidate, b: Candidate) -> bool:
    return _candidate_sort_key(a) > _candidate_sort_key(b)


def _candidate_sort_key(cand: Candidate) -> tuple[float, int, int, str]:
    # Prefer higher score, valid candidates, earlier generation, then stable id order.
    return (cand.score, 1 if cand.is_valid else 0, -cand.generation, cand.candidate_id)
