"""Travel-scoped Mind Evolution + RCC search package."""

from brain.travel.evolution.evaluator import Evaluator, ToyItineraryEvaluator
from brain.travel.evolution.islands import (
    add_candidates,
    global_top_k,
    mean_score,
    migrate_from_island,
    replace_island_population,
    select_low_mean_islands,
    top_k,
    top_k_from_island,
)
from brain.travel.evolution.llm_iface import (
    LLM,
    LLMResult,
    ProviderLLMAdapter,
    ToyHeuristicLLM,
    build_default_llm,
)
from brain.travel.evolution.mind_evolution import (
    MindEvolutionRunner,
    hash_solution,
    normalize_solution,
)
from brain.travel.evolution.rcc import RCCEngine, RCCError
from brain.travel.evolution.selection import sample_parents, softmax
from brain.travel.evolution.types import (
    Candidate,
    FitnessResult,
    IslandState,
    MindEvolutionConfig,
    ResetStrategy,
    RunStats,
)

__all__ = [
    "add_candidates",
    "build_default_llm",
    "Candidate",
    "Evaluator",
    "FitnessResult",
    "global_top_k",
    "hash_solution",
    "IslandState",
    "LLM",
    "LLMResult",
    "mean_score",
    "migrate_from_island",
    "MindEvolutionConfig",
    "MindEvolutionRunner",
    "normalize_solution",
    "ProviderLLMAdapter",
    "RCCEngine",
    "RCCError",
    "replace_island_population",
    "ResetStrategy",
    "RunStats",
    "sample_parents",
    "select_low_mean_islands",
    "softmax",
    "top_k",
    "top_k_from_island",
    "ToyHeuristicLLM",
    "ToyItineraryEvaluator",
]
