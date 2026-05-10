# Mind Evolution + RCC (Travel Scope)

## Purpose
`brain/travel/evolution/` provides reusable inference-time search for travel tasks using:
- Mind Evolution (population-based language search)
- RCC (critic/author refinement turn)
- Island model with migration + reset

This module is travel-scoped and exposed through `sb travel evolve ...`.

## RCC Loop
`brain/travel/evolution/rcc.py`
1. Critic step:
   - Input: task, candidate parent solutions, evaluator feedback.
   - Output schema: `{"issues": [...], "fix_strategy": "...", "draft": "..."}`.
2. Author step:
   - Input: same task + parent summaries + critic analysis.
   - Output schema: `{"solution": "<single candidate text>"}`.
3. Parsing is strict JSON with `N_retries` for malformed outputs.

## Mind Evolution Loop
`brain/travel/evolution/mind_evolution.py`
1. Initialization:
   - Sample `N_convs` independent initial candidates.
   - For each, run `N_seq-1` RCC sequential refinements.
   - Seed island-1 with `N_convs * N_seq` candidates.
2. Per-generation island evolution:
   - Parent selection with Boltzmann softmax + `Pr_no_parents` exploration.
   - Recombination via RCC (critic+author once), then sequential RCC refinement for `N_seq-1` more children.
   - Add children and dedupe exact duplicates by normalized hash.
3. Migration:
   - Cyclic and sequential: island `i -> i+1`, final island -> island 1.
4. Reset:
   - Every `N_reset_interval`, reset lowest-mean islands.
   - Seed from global elites using `top_k` or `llm_diverse`.
5. Stop condition:
   - Early stop on first valid candidate; otherwise return best-scoring candidate at `N_gens`.

## Evaluator Contract
`brain/travel/evolution/evaluator.py`
- Interface:
  - `evaluate(solution_text: str, task: dict[str, Any]) -> FitnessResult`
- `FitnessResult` includes:
  - `score: float`
  - `is_valid: bool`
  - `feedback: str`
  - `details: dict`

Built-in toy evaluator: `ToyItineraryEvaluator`
- Expects candidate JSON like:
  - `{"cities": ["Goa", "Mumbai"], "total_days": 4}`
- Computes:
  - `score = 1 - (violations / constraints)`
  - `is_valid = (violations == 0)`
  - textual feedback listing violations and fixes.

## LLM Contract
`brain/travel/evolution/llm_iface.py`
- Interface:
  - `generate(prompt: str, **kwargs) -> LLMResult`
- `LLMResult` supports optional token telemetry.
- Adapters:
  - `ProviderLLMAdapter` for configured SecondBrain providers.
  - `ToyHeuristicLLM` for offline/demo deterministic runs.

## CLI
### Demo (offline-safe)
```bash
sb travel evolve demo
sb travel evolve demo --json
```

### Run against task file
```bash
sb travel evolve run --task /path/to/task.json --evaluator brain.travel.evolution.evaluator:ToyItineraryEvaluator
```

Optional flags include:
- `--llm-backend default|toy`
- full hyperparameter flags (`--n-gens`, `--n-island`, `--n-convs`, `--n-seq`, `--n-reset-interval`, `--n-reset`, `--n-top`, `--n-candidate`, `--n-parent`, `--pr-no-parents`, `--n-emigrate`, `--n-retries`)
- `--selection-temperature`
- `--reset-strategy top_k|llm_diverse`
- `--population-cap`
- `--serial`
- `--random-seed`
- `--dump-pop`

Artifacts are written under:
- `<state_dir>/travel_evolution_runs/<run_id>/` (or `--output-dir`)

## Telemetry
Run telemetry fields (from `RunStats`):
- `llm_calls`
- `tokens_in`
- `tokens_out`
- `elapsed_seconds`
- `estimated_cost` (if token pricing configured)
- `per_generation_best_score`
- `per_generation_island_mean_score`
- `success_generation`
- `solved`
- `best_candidate_id`

Trace events are emitted to `trace.jsonl` and logged to `EventLog` as `travel.evolution.run`.

## Writing a New Evaluator
1. Create a class with `evaluate(solution_text, task) -> FitnessResult`.
2. Return deterministic feedback text that critic can act on.
3. Keep scoring normalized (`0..1` recommended).
4. Pass via CLI:
   - `--evaluator your.module:YourEvaluator`
