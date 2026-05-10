# Agentic Runtime — As-Built Spec

_Version: 1.1 (as-built) | Updated: 2026-03-02_

> This document was originally written as a forward-looking spec (v1.0, 2026-03-01).
> It has been updated to match what actually shipped in `brain/agent/agentic.py`
> and `brain/tasks/`. All drifts from the original spec are noted inline.

---

## 1. Component Diagram

```
┌─────────────────────────────────────────────────────────────────┐
│                       SecondBrain Kernel                        │
│  RunContext · RunBudget · SafetyMode · ToolRegistry · MemoryBundle│
└───────────────────────┬─────────────────────────────────────────┘
                        │
                ┌───────▼────────┐
                │  ModelRouter   │   brain/providers/router.py
                │  FAST / DEEP   │   wraps make_provider_chain()
                │  / FALLBACK    │
                └───────┬────────┘
                        │
      ┌─────────────────┼─────────────────┐
      │                 │                 │
┌─────▼───────┐  ┌──────▼──────┐  ┌──────▼──────┐
│  LLMPlanner │  │  _execute_  │  │ _Agentic-   │
│  DEEP model │  │  plan()     │  │  Critic     │
│  → Plan     │  │  ToolExec-  │  │  FAST model │
│  brain/tasks│  │  utor/step  │  │  → Critique │
│  /llm_plan- │  │  _run_step()│  │  (private)  │
│  ner.py     │  └──────┬──────┘  └──────┬──────┘
└─────┬───────┘         │                │
      │          → Artifacts      → Critique
      └─────────────────▼─────────────────┘
                ┌────────────────┐
                │ AgenticRuntime │   brain/agent/agentic.py
                │  loop (max N   │
                │  iterations)   │
                └───────┬────────┘
                        │
          ┌─────────────┴──────────────┐
          │                            │
 ┌────────▼──────┐           ┌─────────▼────────┐
 │ EpisodicMemory│           │  OTEL spans       │
 │  key:         │           │  agentic.run      │
 │  agentic.<id> │           │  agentic.plan     │
 └───────────────┘           │  agentic.execute.N│
                             │  agentic.critique.N│
                             └──────────────────┘
```

**Key locations:**

| Symbol | File |
|--------|------|
| `AgenticRuntime` | `brain/agent/agentic.py` |
| `_AgenticCritic` | `brain/agent/agentic.py` (private) |
| `_execute_plan`, `_run_step`, `_topo_sort` | `brain/agent/agentic.py` (module-level helpers) |
| `LLMPlanner` | `brain/tasks/llm_planner.py` |
| `ModelRouter` | `brain/providers/router.py` |
| `Plan`, `PlanStep`, `Critique`, `AgenticRunRecord` | `brain/tasks/model.py` |

---

## 2. Pydantic Contracts (as-built)

### `PlanStep`

```python
class PlanStep(BaseModel):
    step_id: str = Field(default_factory=lambda: f"step_{uuid4().hex[:8]}")  # auto-generated
    description: str
    tool_id: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    success_criteria: str = ""
    estimated_tokens: int = 0
```

> **Drift from v1.0 spec:** `step_id` has an auto-generated default. The spec
> showed it as a required field with no default.

### `Plan`

```python
class Plan(BaseModel):
    plan_id: str = Field(default_factory=lambda: f"plan_{uuid4().hex[:12]}")  # auto-generated
    goal: str
    steps: list[PlanStep] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    max_iterations: int = 5
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
```

> **Drift from v1.0 spec:** `plan_id`, `steps`, and `created_at` all have
> auto-generated defaults. The spec showed them as required fields.

### `StepArtifact`

```python
class StepArtifact(BaseModel):
    step_id: str
    tool_result: dict[str, Any] | None = None
    text_output: str = ""
    ok: bool = True
    error: str | None = None
```

Matches spec exactly.

### `Critique`

```python
class Critique(BaseModel):
    plan_id: str
    passed: bool
    failures: list[str] = Field(default_factory=list)
    repair_steps: list[PlanStep] = Field(default_factory=list)  # bounded: max 3
```

Matches spec exactly.

### `AgenticRunRecord`

```python
class AgenticRunRecord(BaseModel):
    run_id: str = Field(default_factory=lambda: f"ag_{uuid4().hex[:12]}")  # auto-generated
    goal: str
    plan: Plan
    artifacts: list[StepArtifact] = Field(default_factory=list)
    critique: Critique
    final_answer: str = ""
    episode_summary: str = ""
    total_tokens: int = 0
    wall_ms: int = 0
    dry_run: bool = False
    iterations: int = 1          # ← NEW: actual iteration count reached
```

> **Drift from v1.0 spec:** `run_id` has an auto-generated default; `iterations`
> field was missing from the spec entirely.

### `AgenticPlanError`

```python
class AgenticPlanError(RuntimeError):
    """Raised when LLM plan generation fails after retries."""
```

Not mentioned in the v1.0 spec; present in `brain/tasks/model.py`.

---

## 3. ModelRouter (as-built)

### Tiers

| Tier | Use case | Default model | Default providers |
|------|----------|--------------|-------------------|
| `FAST` | Critique, extraction, episode summary | `claude-haiku-4-5-20251001` | `["anthropic", "openai", "local"]` |
| `DEEP` | Planning, reasoning, generation | `claude-sonnet-4-6` | `["anthropic", "openai", "local"]` |
| `FALLBACK` | Offline / dev | `LocalEchoProvider` | — |

> **Drift from v1.0 spec:** Default provider lists include `"local"` as a
> third fallback. The spec showed only `["anthropic", "openai"]`.

### Config (`~/.config/secondbrain/config.toml`)

```toml
[model_router]
fast_providers = ["anthropic", "openai"]
fast_model     = "claude-haiku-4-5-20251001"
deep_providers = ["anthropic", "openai"]
deep_model     = "claude-sonnet-4-6"
```

Config is optional — all keys fall back to built-in defaults when absent.

### API

```python
from brain.providers.router import ModelRouter

router = ModelRouter()
provider = router.for_planning()    # DEEP tier
provider = router.for_extraction()  # FAST tier
provider = router.for_critique()    # FAST tier
provider = router.route(ModelTier.FALLBACK)  # explicit fallback
```

If the provider chain fails to initialise, `route()` silently falls back to
`LocalEchoProvider` and logs a warning.

---

## 4. PromptRegistryV2

### Storage

`~/.config/secondbrain/_registry.json` — persistent sidecar index:

```json
{
  "agentic.planner.system": [
    {
      "version": "v1",
      "sha256": "abc123...",
      "text": "...",
      "tags": ["agentic"],
      "registered_at": "..."
    }
  ]
}
```

Falls back to `PromptStore.resolve()` for unknown IDs. Relocatable via
`PromptRegistryV2.from_settings(settings)` if `settings.paths.prompts_dir` is
set.

### Key prompts

| ID | Role |
|----|------|
| `agentic.planner.system` | System prompt for `LLMPlanner` DEEP call |
| `agentic.critic.system` | System prompt for critic FAST call |
| `agentic.repair.system` | Repair prompt when JSON parsing fails |

`LLMPlanner` resolves `agentic.planner.system` from the registry at call time;
falls back to the inline `_PLANNER_SYSTEM` constant if the registry is absent or
the key is not registered.

---

## 5. Runtime Lifecycle (as-built)

```
AgenticRuntime.run(goal, ctx, available_tool_ids=None)
│
│  dry_run = ctx.metadata.get("dry_run", False)
│  router  = ModelRouter()
│  planner = LLMPlanner(router, prompt_registry)
│  critic  = _AgenticCritic(router)          ← private class
│
│  span("agentic.run")  ← attributes: goal, run_id, dry_run
│
├─ span("agentic.plan")
│    LLMPlanner.plan(goal, ctx, available_tool_ids) → Plan
│    │  DEEP model call; tool_choice="none" (structured JSON only)
│    │  JSON parse → Plan
│    └─ retry once on parse failure; single-step fallback if both fail
│
├─ for iteration in range(1, plan.max_iterations + 1):
│
│    ├─ span("agentic.execute.<iteration>")
│    │    extra_steps = best_critique.repair_steps if best_critique else None
│    │    _execute_plan(plan, ctx, registry, dry_run, extra_steps)
│    │    │  steps = _topo_sort(plan.steps + extra_steps)
│    │    │  for step in steps:
│    │    │      if budget exhausted → StepArtifact(ok=False, error="budget exhausted")
│    │    │      else → _run_step(step, ctx, executor, dry_run)
│    │    │             dry_run  → StepArtifact(text_output="[dry-run] ...")
│    │    │             no tool  → StepArtifact(text_output="[no-tool] ...")
│    │    │             tool     → ToolExecutor.execute(ctx, step.tool_id, step.args)
│    │    └─ → list[StepArtifact]
│    │
│    ├─ if dry_run: best_critique = Critique(passed=True); break
│    │
│    ├─ span("agentic.critique.<iteration>")
│    │    _AgenticCritic.critique(plan, artifacts, ctx, iteration)
│    │    │  for each step with success_criteria:
│    │    │      if artifact missing → failure
│    │    │      if artifact.ok=False → failure
│    │    │      else → FAST model evaluates criterion → passed/failed
│    │    │  if iteration < 2: repair = _repair_steps(...) up to 3
│    │    └─ Critique(passed = (no failures) OR (iteration >= 2))
│    │
│    └─ if critique.passed: break
│
│  _synthesize(goal, artifacts) → final_answer
│    "[step_id] text_output" per artifact, newline-joined
│
│  AgenticRunRecord(
│    run_id, goal, plan, artifacts, critique,
│    final_answer, episode_summary,
│    total_tokens=0,        ← not yet measured
│    wall_ms, dry_run,
│    iterations=iteration,  ← actual loop count
│  )
│
│  _store_episode(record, ctx)
│    EpisodicMemory.store(key="agentic.<run_id>", value=record.model_dump())
│
└─ return AgenticRunRecord
```

### Bounded repair strategy

| Iteration | Behaviour |
|-----------|-----------|
| 1 | Full critique; up to 3 repair steps generated; loop continues |
| ≥ 2 | `passed = True` regardless of failures; repair steps skipped; loop exits |

The exact predicate in `_AgenticCritic.critique()`:

```python
passed = (not failures) or (iteration >= 2)
```

This guarantees termination with no infinite loop.

### Dry-run activation

Dry-run is controlled via `RunContext.metadata`, **not** a constructor argument:

```python
ctx = RunContext.create(agent_name="agentic", intent=goal)
ctx.metadata["dry_run"] = True          # ← set before calling run()
record = runtime.run(goal, ctx)
assert record.dry_run is True
assert record.critique.passed is True   # always passes in dry-run
```

---

## 6. Error Handling

| Error | Strategy |
|-------|----------|
| LLM call fails (planning) | `LLMPlanner._call_llm` catches exception; returns `""` → triggers retry; after retry, `_fallback()` returns single-step plan |
| JSON parse fails (Plan) | `_try_parse` returns `None` → retry with repair prompt; if still `None` → `_fallback()` |
| Tool not found in registry | `StepArtifact(ok=False, error=<exc>)` — loop continues |
| `ToolExecutor.execute` raises | Caught in `_run_step`; `StepArtifact(ok=False, error=str(exc))` |
| Budget exhausted | `ctx.budget.remaining_tool_calls() <= 0` → `StepArtifact(ok=False, error="budget exhausted")` |
| All providers fail | `ModelRouter.route()` falls back to `LocalEchoProvider`; plan will be an echo of the prompt |
| Critic FAST call fails | `_eval_criterion` catches exception; logs warning; assumes `passed=True` |
| Repair generation fails | `_repair_steps` catches exception; logs warning; returns `[]` |
| EpisodicMemory store fails | `_store_episode` catches exception; logs debug; record still returned |

---

## 7. Model Routing Policy Table

| Operation | Tier | Provider method |
|-----------|------|----------------|
| Plan generation | `DEEP` | `router.for_planning()` |
| Criterion evaluation | `FAST` | `router.for_critique()` |
| Repair step generation | `FAST` | `router.for_critique()` |
| Episode summary | not LLM-generated | `_synthesize()` is deterministic |

> **Drift from v1.0 spec:** "Episode summary" used a FAST model call in the
> spec. In the actual implementation `_synthesize()` is a deterministic string
> join — no LLM call.

---

## 8. Observability

OTEL spans emitted per `run()` call:

| Span name | Attributes |
|-----------|-----------|
| `agentic.run` | `goal` (truncated to 200 chars), `run_id`, `dry_run`, `iteration` (final), `wall_ms`, `passed` |
| `agentic.plan` | (inherits trace_id) |
| `agentic.execute.<N>` | (inherits trace_id) |
| `agentic.critique.<N>` | (inherits trace_id) |

> **Drift from v1.0 spec:** The spec listed `iteration_count` as a span
> attribute. The actual attribute is `iteration` (the last iteration value
> reached). `wall_ms` and `passed` were also added but not listed in the spec.

`AgenticRunRecord` is stored to `EpisodicMemory` under key `agentic.<run_id>`.

Inspect via:

```bash
sb traces correlation --session-id <id> --json   # full timeline
sb trace <run_id>                                 # short alias → sb traces show
```

---

## 9. Eval Loop

```bash
.venv/bin/python -m pytest tests/evals/suite_agentic.py -q
```

`suite_agentic.py` contains 15 eval cases exercising:
- Dry-run planning (no tools needed)
- Single-step tool execution
- Multi-step with `depends_on` ordering
- Critique pass / fail / repair
- Budget exhaustion path
- `LocalEchoProvider` fallback

---

## 10. Chat REPL Command Reference

All commands live in `brain/chat/commands/agentic_cmds.py`.

| Command | Class | Action |
|---------|-------|--------|
| `/plan <goal>` | `PlanCommand` | Run `LLMPlanner`, print Plan table |
| `/run` | `RunCommand` | Execute last `/plan` result via `AgenticRuntime` |
| `/why` | `WhyCommand` | Show last `Critique`: passed/failed + repair steps |
| `/context` | `ContextInspectCommand` | Show `ContextPackCompiler` output: injected packs + token counts |
| `/trace [run_id]` | `TraceInspectCommand` | Print last `run_id`; show trace correlation timeline |
| `/eval [suite]` | `EvalCommand` | Run eval suite inline; show scorecard |

---

## 11. Known Limitations

| Limitation | Notes |
|------------|-------|
| ~~Sequential execution~~ | ✅ Implemented: wave-based parallel lanes via `_compute_waves()` + `ThreadPoolExecutor`; independent steps run concurrently within each wave |
| `total_tokens` not measured | `AgenticRunRecord.total_tokens` is always `0`; token counting not yet wired |
| `cost_usd_cents` not enforced per step | `RunBudget` tracks it but enforcement is per-run, not per-step |
| No resumable workflows | `AgenticRuntime` is stateless between calls; `TaskGraph` is DAG-only |
| No online prompt A/B | `PromptRegistryV2.ab_test()` exists as a stub; not yet wired |
| Agentic replay not wired | `AgenticRunRecord` is stored in `EpisodicMemory`; no replay CLI |
| Critic uses FAST model | Complex plans may benefit from a DEEP critique; configurable in a future update |
| No gateway integration | `brain/agent_runtime/AgentRunner` (gateway sessions) does not yet use the Planner→Executor→Critic loop |
