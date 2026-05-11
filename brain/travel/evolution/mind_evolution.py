"""Travel-scoped Mind Evolution orchestrator with RCC recombination."""

from __future__ import annotations

import hashlib
import json
import random
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from brain.state.event_log import EventLog
from brain.travel.evolution import prompts
from brain.travel.evolution.evaluator import Evaluator
from brain.travel.evolution.islands import (
    add_candidates,
    global_top_k,
    mean_score,
    migrate_from_island,
    replace_island_population,
    select_low_mean_islands,
)
from brain.travel.evolution.llm_iface import LLM, LLMResult
from brain.travel.evolution.rcc import RCCEngine, RCCError
from brain.travel.evolution.selection import sample_parents
from brain.travel.evolution.types import (
    Candidate,
    FitnessResult,
    IslandState,
    MindEvolutionConfig,
    RunStats,
)


class MindEvolutionRunner:
    """Inference-time evolutionary search over natural-language solutions."""

    def __init__(
        self,
        *,
        llm: LLM,
        evaluator: Evaluator,
        config: MindEvolutionConfig | None = None,
        event_log: EventLog | None = None,
        run_id: str | None = None,
    ):
        self._llm = llm
        self._evaluator = evaluator
        self._config = config or MindEvolutionConfig()
        self._config.validate()
        self._event_log = event_log
        self._run_id = run_id or f"travel_me_{uuid.uuid4().hex[:12]}"
        self._rng = random.Random(self._config.random_seed)
        self._stats_lock = threading.Lock()
        self._active_stats: RunStats | None = None
        self._task: dict[str, Any] = {}
        self.trace_events: list[dict[str, Any]] = []
        self._rcc = RCCEngine(
            llm,
            n_retries=self._config.n_retries,
            on_llm_result=self._on_llm_result,
        )

    @property
    def run_id(self) -> str:
        return self._run_id

    def run(self, task: dict[str, Any]) -> tuple[Candidate, RunStats, list[IslandState]]:
        """Execute full Mind Evolution loop and return best candidate + telemetry."""

        started = time.perf_counter()
        self._task = dict(task)

        islands = [
            IslandState(island_id=i + 1, generation=1, population=[])
            for i in range(self._config.n_island)
        ]
        stats = RunStats(run_id=self._run_id, metadata={"config": asdict(self._config)})
        self._active_stats = stats
        self.trace_events = []

        self._emit_trace("run_start", {"task": self._task, "config": asdict(self._config)})

        self._initialize_population(task=self._task, island=islands[0], generation=1)
        self._record_generation_metrics(generation=1, islands=islands, stats=stats)

        best = self._best_candidate(islands)
        if best is not None and best.is_valid:
            stats.solved = True
            stats.success_generation = 1
            return self._complete_run(best=best, stats=stats, islands=islands, started=started)

        for generation in range(2, self._config.n_gens + 1):
            for island_index in range(len(islands)):
                island = islands[island_index]
                island.generation = generation
                children = self._evolve_island_generation(
                    task=self._task,
                    island=island,
                    generation=generation,
                )
                self._emit_trace(
                    "island_evolved",
                    {
                        "generation": generation,
                        "island_id": island.island_id,
                        "children_added": len(children),
                        "population_size": len(island.population),
                    },
                )

                migrants = migrate_from_island(
                    islands,
                    source_index=island_index,
                    n_emigrate=self._config.n_emigrate,
                    generation=generation,
                    population_cap=self._config.population_cap,
                )
                if migrants:
                    self._emit_trace(
                        "migration",
                        {
                            "generation": generation,
                            "from_island": island.island_id,
                            "to_island": islands[(island_index + 1) % len(islands)].island_id,
                            "count": len(migrants),
                        },
                    )

            if self._should_reset(generation):
                reset_details = self._reset_islands(
                    task=self._task,
                    islands=islands,
                    generation=generation,
                )
                if reset_details:
                    self._emit_trace("island_reset", reset_details)

            self._record_generation_metrics(generation=generation, islands=islands, stats=stats)
            best = self._best_candidate(islands)
            if best is not None and best.is_valid:
                stats.solved = True
                stats.success_generation = generation
                break

        best_candidate = self._best_candidate(islands) or self._make_fallback_candidate()
        return self._complete_run(
            best=best_candidate, stats=stats, islands=islands, started=started
        )

    def _complete_run(
        self,
        *,
        best: Candidate,
        stats: RunStats,
        islands: list[IslandState],
        started: float,
    ) -> tuple[Candidate, RunStats, list[IslandState]]:
        stats.best_candidate_id = best.candidate_id
        stats.elapsed_seconds = time.perf_counter() - started
        stats.estimated_cost = self._estimate_cost(stats)
        stats.metadata["trace_event_count"] = len(self.trace_events)

        self._emit_trace(
            "run_complete",
            {
                "status": "solved" if stats.solved else "best_effort",
                "success_generation": stats.success_generation,
                "best_score": best.score,
                "best_candidate_id": best.candidate_id,
            },
        )

        self._log_completion(stats)
        self._active_stats = None
        return best, stats, islands

    def _initialize_population(
        self,
        *,
        task: dict[str, Any],
        island: IslandState,
        generation: int,
    ) -> None:
        created: list[Candidate] = []
        for conv_idx in range(self._config.n_convs):
            initial_solution = self._rcc.initial_solution(task)
            first = self._build_candidate(
                solution_text=initial_solution,
                generation=generation,
                island_id=island.island_id,
                parents=(),
                metadata={"phase": "init", "conversation": conv_idx, "seq": 1},
            )
            created.append(first)
            prev = first
            for seq_idx in range(2, self._config.n_seq + 1):
                try:
                    refined = self._rcc.refine(
                        task=task,
                        parents=[prev],
                        focus="init_sequential_refinement",
                    )
                except RCCError as exc:
                    refined = prev.solution_text
                    prev.metadata["rcc_error"] = str(exc)

                next_candidate = self._build_candidate(
                    solution_text=refined,
                    generation=generation,
                    island_id=island.island_id,
                    parents=(prev.candidate_id,),
                    metadata={"phase": "init", "conversation": conv_idx, "seq": seq_idx},
                )
                created.append(next_candidate)
                prev = next_candidate

        add_candidates(island, created, population_cap=self._config.population_cap)
        self._emit_trace(
            "population_initialized",
            {
                "island_id": island.island_id,
                "created": len(created),
                "population_size": len(island.population),
            },
        )

    def _evolve_island_generation(
        self,
        *,
        task: dict[str, Any],
        island: IslandState,
        generation: int,
    ) -> list[Candidate]:
        population_snapshot = list(island.population)
        if self._config.serial or self._config.n_convs == 1:
            children: list[Candidate] = []
            for conv_idx in range(self._config.n_convs):
                children.extend(
                    self._run_conversation(
                        task=task,
                        population=population_snapshot,
                        generation=generation,
                        island_id=island.island_id,
                        conversation_idx=conv_idx,
                        rng=self._rng,
                    )
                )
        else:
            children = self._run_conversations_parallel(
                task=task,
                population=population_snapshot,
                generation=generation,
                island_id=island.island_id,
            )

        add_candidates(island, children, population_cap=self._config.population_cap)
        return children

    def _run_conversations_parallel(
        self,
        *,
        task: dict[str, Any],
        population: list[Candidate],
        generation: int,
        island_id: int,
    ) -> list[Candidate]:
        seeds = [self._rng.randint(0, 2**31 - 1) for _ in range(self._config.n_convs)]
        ordered: dict[int, list[Candidate]] = {}
        with ThreadPoolExecutor(max_workers=min(self._config.n_convs, 8)) as executor:
            futures = {
                executor.submit(
                    self._run_conversation,
                    task=task,
                    population=population,
                    generation=generation,
                    island_id=island_id,
                    conversation_idx=idx,
                    rng=random.Random(seed),
                ): idx
                for idx, seed in enumerate(seeds)
            }
            for future in as_completed(futures):
                idx = futures[future]
                ordered[idx] = future.result()

        children: list[Candidate] = []
        for idx in range(self._config.n_convs):
            children.extend(ordered.get(idx, []))
        return children

    def _run_conversation(
        self,
        *,
        task: dict[str, Any],
        population: list[Candidate],
        generation: int,
        island_id: int,
        conversation_idx: int,
        rng: random.Random,
    ) -> list[Candidate]:
        parents = sample_parents(
            rng=rng,
            population=population,
            n_parent=self._config.n_parent,
            pr_no_parents=self._config.pr_no_parents,
            temperature=self._config.selection_temperature,
        )
        parent_ids = tuple(parent.candidate_id for parent in parents)

        children: list[Candidate] = []
        try:
            first_text = self._rcc.refine(
                task=task,
                parents=parents,
                focus="recombination",
            )
        except RCCError as exc:
            fallback_text = parents[0].solution_text if parents else "{}"
            children.append(
                self._build_candidate(
                    solution_text=fallback_text,
                    generation=generation,
                    island_id=island_id,
                    parents=parent_ids,
                    metadata={
                        "phase": "recombination",
                        "conversation": conversation_idx,
                        "seq": 1,
                        "rcc_error": str(exc),
                    },
                )
            )
            return children

        first = self._build_candidate(
            solution_text=first_text,
            generation=generation,
            island_id=island_id,
            parents=parent_ids,
            metadata={"phase": "recombination", "conversation": conversation_idx, "seq": 1},
        )
        children.append(first)

        prev = first
        for seq_idx in range(2, self._config.n_seq + 1):
            try:
                refined = self._rcc.refine(
                    task=task,
                    parents=[prev],
                    focus="sequential_refinement",
                )
            except RCCError as exc:
                refined = prev.solution_text
                prev.metadata["rcc_error"] = str(exc)

            next_child = self._build_candidate(
                solution_text=refined,
                generation=generation,
                island_id=island_id,
                parents=(prev.candidate_id,),
                metadata={
                    "phase": "recombination",
                    "conversation": conversation_idx,
                    "seq": seq_idx,
                },
            )
            children.append(next_child)
            prev = next_child

        return children

    def _reset_islands(
        self,
        *,
        task: dict[str, Any],
        islands: list[IslandState],
        generation: int,
    ) -> dict[str, Any]:
        reset_ids = select_low_mean_islands(islands, self._config.n_reset)
        if not reset_ids:
            return {}

        seeds = self._select_reset_seeds(task=task, islands=islands)
        if not seeds:
            return {}

        reset_set = set(reset_ids)
        for island in islands:
            if island.island_id in reset_set:
                replace_island_population(
                    island,
                    seeds,
                    generation=generation,
                    population_cap=self._config.population_cap,
                )

        return {
            "generation": generation,
            "reset_islands": reset_ids,
            "seed_candidate_ids": [cand.candidate_id for cand in seeds],
        }

    def _select_reset_seeds(
        self, *, task: dict[str, Any], islands: list[IslandState]
    ) -> list[Candidate]:
        top_candidates = global_top_k(islands, self._config.n_candidate)
        if not top_candidates:
            return []

        if self._config.reset_strategy == "top_k":
            return top_candidates[: self._config.n_top]

        rows = [
            {
                "index": idx,
                "score": cand.score,
                "is_valid": cand.is_valid,
                "solution": cand.solution_text,
                "feedback": cand.feedback,
            }
            for idx, cand in enumerate(top_candidates)
        ]

        prompt = prompts.llm_diverse_reset_prompt(
            task=task,
            candidate_rows=rows,
            n_top=self._config.n_top,
        )
        payload = self._generate_json_with_retries(prompt=prompt, required_key="indices")
        if payload is None:
            return top_candidates[: self._config.n_top]

        raw_indices = payload.get("indices")
        if not isinstance(raw_indices, list):
            return top_candidates[: self._config.n_top]

        selected: list[Candidate] = []
        seen: set[int] = set()
        for item in raw_indices:
            if not isinstance(item, int):
                continue
            if item in seen:
                continue
            if 0 <= item < len(top_candidates):
                selected.append(top_candidates[item])
                seen.add(item)
            if len(selected) >= self._config.n_top:
                break

        if len(selected) < self._config.n_top:
            for idx, cand in enumerate(top_candidates):
                if idx in seen:
                    continue
                selected.append(cand)
                if len(selected) >= self._config.n_top:
                    break

        return selected[: self._config.n_top]

    def _generate_json_with_retries(
        self, *, prompt: str, required_key: str
    ) -> dict[str, Any] | None:
        for _ in range(self._config.n_retries):
            result = self._llm.generate(prompt, timeout_s=60)
            self._on_llm_result(result)
            try:
                payload = json.loads(result.text)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and required_key in payload:
                return payload
        return None

    def _build_candidate(
        self,
        *,
        solution_text: str,
        generation: int,
        island_id: int,
        parents: tuple[str, ...],
        metadata: dict[str, Any] | None = None,
    ) -> Candidate:
        fitness = self._evaluate(solution_text=solution_text)
        return Candidate.make(
            solution_text=solution_text,
            normalized_hash=hash_solution(solution_text),
            fitness=fitness,
            generation=generation,
            island_id=island_id,
            parents=parents,
            metadata=metadata,
        )

    def _evaluate(self, *, solution_text: str) -> FitnessResult:
        try:
            return self._evaluator.evaluate(solution_text, self._task)
        except Exception as exc:
            return FitnessResult(
                score=-1.0,
                is_valid=False,
                feedback=f"evaluator_error: {exc}",
                details={"error": str(exc)},
            )

    def _best_candidate(self, islands: list[IslandState]) -> Candidate | None:
        top = global_top_k(islands, 1)
        return top[0] if top else None

    def _make_fallback_candidate(self) -> Candidate:
        fallback = "{}"
        fitness = FitnessResult(score=-1.0, is_valid=False, feedback="no_candidates")
        return Candidate.make(
            solution_text=fallback,
            normalized_hash=hash_solution(fallback),
            fitness=fitness,
            generation=0,
            island_id=0,
            parents=(),
            metadata={"fallback": True},
        )

    def _record_generation_metrics(
        self,
        *,
        generation: int,
        islands: list[IslandState],
        stats: RunStats,
    ) -> None:
        best = self._best_candidate(islands)
        stats.per_generation_best_score.append(float(best.score if best is not None else -1.0))
        means = [float(mean_score(island)) for island in islands]
        stats.per_generation_island_mean_score.append(means)
        self._emit_trace(
            "generation_metrics",
            {
                "generation": generation,
                "best_score": stats.per_generation_best_score[-1],
                "island_means": means,
            },
        )

    def _on_llm_result(self, result: LLMResult) -> None:
        if self._active_stats is None:
            return
        with self._stats_lock:
            self._active_stats.llm_calls += 1
            self._active_stats.tokens_in += int(result.usage_tokens_in or 0)
            self._active_stats.tokens_out += int(result.usage_tokens_out or 0)

    def _estimate_cost(self, stats: RunStats) -> float | None:
        in_price = self._config.cost_per_1k_input_tokens
        out_price = self._config.cost_per_1k_output_tokens
        if in_price is None and out_price is None:
            return None
        input_cost = (stats.tokens_in / 1000.0) * float(in_price or 0.0)
        output_cost = (stats.tokens_out / 1000.0) * float(out_price or 0.0)
        return input_cost + output_cost

    def _emit_trace(self, event: str, payload: dict[str, Any]) -> None:
        self.trace_events.append(
            {
                "ts": datetime.now(timezone.utc).isoformat(),
                "run_id": self._run_id,
                "event": event,
                "payload": payload,
            }
        )

    def _log_completion(self, stats: RunStats) -> None:
        if self._event_log is None:
            return
        try:
            self._event_log.log_event(
                event_type="travel.evolution.run",
                actor="travel_evolution",
                status="completed" if stats.solved else "partial",
                trace_id=self._run_id,
                outputs={
                    "run_id": stats.run_id,
                    "solved": stats.solved,
                    "success_generation": stats.success_generation,
                    "llm_calls": stats.llm_calls,
                    "best_candidate_id": stats.best_candidate_id,
                },
                metadata={"stats": stats.to_dict(), "trace_events": len(self.trace_events)},
            )
        except Exception:
            return

    def _should_reset(self, generation: int) -> bool:
        if self._config.n_reset <= 0:
            return False
        if self._config.n_reset_interval <= 0:
            return False
        return generation % self._config.n_reset_interval == 0


def normalize_solution(solution_text: str) -> str:
    """Normalize solution text for exact-duplicate detection."""

    lines = [line.strip() for line in str(solution_text or "").strip().splitlines()]
    return "\n".join(line for line in lines if line)


def hash_solution(solution_text: str) -> str:
    """Hash normalized solution text."""

    normalized = normalize_solution(solution_text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
