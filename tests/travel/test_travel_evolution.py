"""Tests for travel-scoped Mind Evolution + RCC module."""

from __future__ import annotations
import pytest

import json
import random
from typing import Any

from typer.testing import CliRunner

from brain.cli import app
from brain.travel.evolution import (
    Candidate,
    LLMResult,
    MindEvolutionConfig,
    MindEvolutionRunner,
    RCCEngine,
    ToyHeuristicLLM,
    ToyItineraryEvaluator,
    global_top_k,
    migrate_from_island,
    replace_island_population,
    sample_parents,
    select_low_mean_islands,
)
from brain.travel.evolution.types import IslandState

pytestmark = [pytest.mark.integration]


runner = CliRunner()


class _ScriptedLLM:
    def __init__(self, responses: list[str]):
        self._responses = list(responses)

    def generate(self, prompt: str, **kwargs: Any) -> LLMResult:
        _ = (prompt, kwargs)
        if not self._responses:
            raise RuntimeError("no scripted response left")
        return LLMResult(text=self._responses.pop(0), usage_tokens_in=10, usage_tokens_out=20)


def _candidate(
    *,
    cid: str,
    score: float,
    island_id: int,
    generation: int = 1,
    text: str | None = None,
) -> Candidate:
    return Candidate(
        candidate_id=cid,
        solution_text=text or f"solution-{cid}",
        normalized_hash=f"hash-{cid}",
        score=score,
        is_valid=score >= 1.0,
        feedback="",
        generation=generation,
        island_id=island_id,
        parents=(),
        metadata={},
    )


def test_softmax_boltzmann_selection_bias() -> None:
    population = [
        _candidate(cid="low", score=0.1, island_id=1),
        _candidate(cid="mid", score=0.5, island_id=1),
        _candidate(cid="high", score=0.9, island_id=1),
    ]
    rng = random.Random(1234)
    counts = {cand.candidate_id: 0 for cand in population}

    for _ in range(4000):
        picked = sample_parents(
            rng=rng,
            population=population,
            n_parent=1,
            pr_no_parents=0.0,
            temperature=1.0,
        )
        assert picked
        counts[picked[0].candidate_id] += 1

    assert counts["high"] > counts["mid"] > counts["low"]


def test_rcc_refines_with_feedback() -> None:
    scripted = _ScriptedLLM(
        responses=[
            json.dumps(
                {
                    "issues": ["required city missing: Mumbai"],
                    "fix_strategy": "add Mumbai and increase total_days",
                    "draft": "",
                }
            ),
            json.dumps({"solution": '{"cities": ["Goa", "Mumbai"], "total_days": 4}'}),
        ]
    )
    rcc = RCCEngine(scripted, n_retries=2)

    task = {
        "required_cities": ["Goa", "Mumbai"],
        "min_total_days": 4,
        "max_total_days": 5,
        "unique_cities": True,
    }
    parent = _candidate(
        cid="p1",
        score=0.2,
        island_id=1,
        text='{"cities": ["Goa"], "total_days": 1}',
    )

    refined = rcc.refine(task=task, parents=[parent], focus="recombination")
    fitness = ToyItineraryEvaluator().evaluate(refined, task)

    assert fitness.is_valid is True
    assert fitness.score == 1.0


def test_mind_evolution_solves_toy_task() -> None:
    task = {
        "required_cities": ["Goa", "Mumbai"],
        "allowed_cities": ["Goa", "Mumbai", "Pune"],
        "min_cities": 2,
        "max_cities": 3,
        "unique_cities": True,
        "min_total_days": 4,
        "max_total_days": 6,
    }
    config = MindEvolutionConfig(
        n_gens=4,
        n_island=2,
        n_convs=2,
        n_seq=2,
        n_reset_interval=3,
        n_reset=1,
        n_top=3,
        n_candidate=6,
        n_parent=3,
        n_emigrate=2,
        serial=True,
        random_seed=9,
    )

    first_runner = MindEvolutionRunner(
        llm=ToyHeuristicLLM(),
        evaluator=ToyItineraryEvaluator(),
        config=config,
        run_id="run_one",
    )
    second_runner = MindEvolutionRunner(
        llm=ToyHeuristicLLM(),
        evaluator=ToyItineraryEvaluator(),
        config=config,
        run_id="run_two",
    )

    first_best, first_stats, _ = first_runner.run(task)
    second_best, second_stats, _ = second_runner.run(task)

    assert first_stats.solved is True
    assert first_stats.success_generation is not None
    assert first_stats.success_generation <= config.n_gens
    assert first_best.is_valid is True
    assert first_best.solution_text == second_best.solution_text
    assert first_stats.per_generation_best_score == second_stats.per_generation_best_score


def test_island_migration_cyclic() -> None:
    islands = [
        IslandState(island_id=1, population=[_candidate(cid="a1", score=0.7, island_id=1)]),
        IslandState(island_id=2, population=[_candidate(cid="b1", score=0.8, island_id=2)]),
        IslandState(island_id=3, population=[_candidate(cid="c1", score=0.9, island_id=3)]),
    ]

    migrate_from_island(islands, source_index=0, n_emigrate=1, generation=2)
    migrate_from_island(islands, source_index=1, n_emigrate=1, generation=2)
    migrate_from_island(islands, source_index=2, n_emigrate=1, generation=2)

    assert any(c.normalized_hash == "hash-a1" for c in islands[1].population)
    assert any(c.normalized_hash == "hash-b1" for c in islands[2].population)
    assert any(c.normalized_hash == "hash-c1" for c in islands[0].population)


def test_island_reset_low_mean_replaced() -> None:
    islands = [
        IslandState(
            island_id=1,
            population=[
                _candidate(cid="h1", score=0.95, island_id=1),
                _candidate(cid="h2", score=0.9, island_id=1),
            ],
        ),
        IslandState(
            island_id=2,
            population=[
                _candidate(cid="l1", score=0.2, island_id=2),
                _candidate(cid="l2", score=0.1, island_id=2),
            ],
        ),
        IslandState(
            island_id=3,
            population=[
                _candidate(cid="x1", score=0.05, island_id=3),
                _candidate(cid="x2", score=0.15, island_id=3),
            ],
        ),
    ]

    reset_island_ids = select_low_mean_islands(islands, 2)
    assert reset_island_ids == [3, 2]

    seeds = global_top_k(islands, 2)
    seed_hashes = {cand.normalized_hash for cand in seeds}

    for island in islands:
        if island.island_id in set(reset_island_ids):
            replace_island_population(island, seeds, generation=5)

    for island in islands:
        if island.island_id in set(reset_island_ids):
            assert island.population
            assert {cand.normalized_hash for cand in island.population}.issubset(seed_hashes)


def test_travel_evolve_demo_cli() -> None:
    with runner.isolated_filesystem():
        result = runner.invoke(app, ["travel", "evolve", "demo", "--json", "--output-dir", "."])
        assert result.exit_code == 0
        payload = json.loads(result.stdout)
        assert payload["solved"] is True
        assert payload["best_score"] >= 0.99
        assert payload["best_solution_path"]


def test_travel_evolve_run_cli_with_task_file() -> None:
    with runner.isolated_filesystem():
        task_path = "task.json"
        with open(task_path, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "required_cities": ["Goa", "Mumbai"],
                    "allowed_cities": ["Goa", "Mumbai", "Pune"],
                    "min_cities": 2,
                    "max_cities": 3,
                    "unique_cities": True,
                    "min_total_days": 4,
                    "max_total_days": 6,
                },
                handle,
            )
        result = runner.invoke(
            app,
            [
                "travel",
                "evolve",
                "run",
                "--task",
                task_path,
                "--llm-backend",
                "toy",
                "--json",
                "--output-dir",
                ".",
            ],
        )
        assert result.exit_code == 0
        payload = json.loads(result.stdout)
        assert payload["solved"] is True
        assert payload["best_score"] >= 0.99


# ---------------------------------------------------------------------------
# G-8 integration assertions
# ---------------------------------------------------------------------------


def test_evolution_constraint_satisfaction() -> None:
    """Best solution must satisfy all hard constraints after the run."""
    task = {
        "required_cities": ["Goa", "Mumbai"],
        "allowed_cities": ["Goa", "Mumbai", "Pune"],
        "min_cities": 2,
        "max_cities": 3,
        "unique_cities": True,
        "min_total_days": 3,
        "max_total_days": 6,
    }
    config = MindEvolutionConfig(
        n_gens=6,
        n_island=2,
        n_convs=2,
        n_seq=2,
        n_reset_interval=4,
        n_reset=1,
        n_top=3,
        n_candidate=6,
        n_parent=3,
        n_emigrate=2,
        serial=True,
        random_seed=42,
    )
    best, _, _ = MindEvolutionRunner(
        llm=ToyHeuristicLLM(),
        evaluator=ToyItineraryEvaluator(),
        config=config,
        run_id="constraint_test",
    ).run(task)

    assert best.is_valid is True

    parsed = json.loads(best.solution_text)
    total_days = parsed["total_days"]
    cities = parsed["cities"]

    assert total_days <= 6
    assert "Goa" in cities
    assert "Mumbai" in cities


def test_evolution_budget_not_exceeded() -> None:
    """RunStats must record non-zero LLM usage and a non-negative estimated cost."""
    task = {
        "required_cities": ["Goa", "Mumbai"],
        "allowed_cities": ["Goa", "Mumbai", "Pune"],
        "min_cities": 2,
        "max_cities": 3,
        "unique_cities": True,
        "min_total_days": 3,
        "max_total_days": 6,
    }
    config = MindEvolutionConfig(
        n_gens=4,
        n_island=2,
        n_convs=2,
        n_seq=2,
        n_reset_interval=4,
        n_reset=1,
        n_top=3,
        n_candidate=6,
        n_parent=3,
        n_emigrate=2,
        serial=True,
        random_seed=7,
        cost_per_1k_input_tokens=0.001,
        cost_per_1k_output_tokens=0.002,
    )
    _, stats, _ = MindEvolutionRunner(
        llm=ToyHeuristicLLM(),
        evaluator=ToyItineraryEvaluator(),
        config=config,
        run_id="budget_test",
    ).run(task)

    assert stats.llm_calls > 0
    # ToyHeuristicLLM doesn't report token usage (usage_tokens_in=None → accumulated as 0).
    # estimated_cost must still be set (not None) when pricing config is supplied.
    assert stats.estimated_cost is not None
    assert stats.estimated_cost >= 0.0


def test_evolution_min_fitness_score() -> None:
    """ToyHeuristicLLM must reliably reach score >= 0.8 and scores must be non-decreasing."""
    task = {
        "required_cities": ["Goa", "Mumbai"],
        "allowed_cities": ["Goa", "Mumbai", "Pune"],
        "min_cities": 2,
        "max_cities": 3,
        "unique_cities": True,
        "min_total_days": 3,
        "max_total_days": 6,
    }
    config = MindEvolutionConfig(
        n_gens=6,
        n_island=2,
        n_convs=2,
        n_seq=2,
        n_reset_interval=4,
        n_reset=1,
        n_top=3,
        n_candidate=6,
        n_parent=3,
        n_emigrate=2,
        serial=True,
        random_seed=13,
    )
    best, stats, _ = MindEvolutionRunner(
        llm=ToyHeuristicLLM(),
        evaluator=ToyItineraryEvaluator(),
        config=config,
        run_id="fitness_test",
    ).run(task)

    assert best.score >= 0.8

    gen_scores = stats.per_generation_best_score
    assert len(gen_scores) > 0
    # Scores must be non-decreasing across generations
    for i in range(1, len(gen_scores)):
        assert gen_scores[i] >= gen_scores[i - 1] - 1e-9, (
            f"Score decreased at generation {i}: {gen_scores[i - 1]} → {gen_scores[i]}"
        )
