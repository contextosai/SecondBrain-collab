"""Core datatypes for travel-scoped Mind Evolution + RCC search."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal
import uuid


ResetStrategy = Literal["top_k", "llm_diverse"]


@dataclass(slots=True)
class FitnessResult:
    """Evaluator output for a single candidate solution."""

    score: float
    is_valid: bool
    feedback: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Candidate:
    """A natural-language (or structured-text) candidate solution."""

    candidate_id: str
    solution_text: str
    normalized_hash: str
    score: float
    is_valid: bool
    feedback: str
    generation: int
    island_id: int
    parents: tuple[str, ...] = field(default_factory=tuple)
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def make(
        cls,
        *,
        solution_text: str,
        normalized_hash: str,
        fitness: FitnessResult,
        generation: int,
        island_id: int,
        parents: tuple[str, ...] = (),
        metadata: dict[str, Any] | None = None,
    ) -> Candidate:
        return cls(
            candidate_id=f"cand_{uuid.uuid4().hex[:12]}",
            solution_text=solution_text,
            normalized_hash=normalized_hash,
            score=float(fitness.score),
            is_valid=bool(fitness.is_valid),
            feedback=str(fitness.feedback),
            generation=int(generation),
            island_id=int(island_id),
            parents=tuple(parents),
            metadata=dict(metadata or {}),
        )

    def clone_for_island(self, island_id: int, generation: int) -> Candidate:
        return Candidate(
            candidate_id=f"cand_{uuid.uuid4().hex[:12]}",
            solution_text=self.solution_text,
            normalized_hash=self.normalized_hash,
            score=self.score,
            is_valid=self.is_valid,
            feedback=self.feedback,
            generation=int(generation),
            island_id=int(island_id),
            parents=self.parents,
            metadata=dict(self.metadata),
        )


@dataclass(slots=True)
class MindEvolutionConfig:
    """Hyperparameters for Mind Evolution + RCC search."""

    n_gens: int = 10
    n_island: int = 4
    n_convs: int = 5
    n_seq: int = 4
    n_reset_interval: int = 3
    n_reset: int = 2
    n_top: int = 5
    n_candidate: int = 15
    n_parent: int = 5
    pr_no_parents: float = 1.0 / 6.0
    n_emigrate: int = 5
    n_retries: int = 5
    selection_temperature: float = 1.0
    reset_strategy: ResetStrategy = "llm_diverse"
    population_cap: int | None = None
    serial: bool = False
    random_seed: int = 0
    cost_per_1k_input_tokens: float | None = None
    cost_per_1k_output_tokens: float | None = None

    def validate(self) -> None:
        if self.n_gens < 1:
            raise ValueError("n_gens must be >= 1")
        if self.n_island < 1:
            raise ValueError("n_island must be >= 1")
        if self.n_convs < 1:
            raise ValueError("n_convs must be >= 1")
        if self.n_seq < 1:
            raise ValueError("n_seq must be >= 1")
        if self.n_reset_interval < 1:
            raise ValueError("n_reset_interval must be >= 1")
        if self.n_reset < 0:
            raise ValueError("n_reset must be >= 0")
        if self.n_top < 1:
            raise ValueError("n_top must be >= 1")
        if self.n_candidate < self.n_top:
            raise ValueError("n_candidate must be >= n_top")
        if self.n_parent < 1:
            raise ValueError("n_parent must be >= 1")
        if not (0.0 <= self.pr_no_parents <= 1.0):
            raise ValueError("pr_no_parents must be within [0,1]")
        if self.n_emigrate < 0:
            raise ValueError("n_emigrate must be >= 0")
        if self.n_retries < 1:
            raise ValueError("n_retries must be >= 1")
        if self.selection_temperature <= 0:
            raise ValueError("selection_temperature must be > 0")


@dataclass(slots=True)
class IslandState:
    """Population container for one island."""

    island_id: int
    generation: int = 1
    population: list[Candidate] = field(default_factory=list)


@dataclass(slots=True)
class RunStats:
    """Structured telemetry emitted by a Mind Evolution run."""

    run_id: str
    llm_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    elapsed_seconds: float = 0.0
    estimated_cost: float | None = None
    per_generation_best_score: list[float] = field(default_factory=list)
    per_generation_island_mean_score: list[list[float]] = field(default_factory=list)
    success_generation: int | None = None
    solved: bool = False
    best_candidate_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "llm_calls": self.llm_calls,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "elapsed_seconds": self.elapsed_seconds,
            "estimated_cost": self.estimated_cost,
            "per_generation_best_score": list(self.per_generation_best_score),
            "per_generation_island_mean_score": [
                list(item) for item in self.per_generation_island_mean_score
            ],
            "success_generation": self.success_generation,
            "solved": self.solved,
            "best_candidate_id": self.best_candidate_id,
            "metadata": dict(self.metadata),
        }
