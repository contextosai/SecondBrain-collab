# ContextOS -> SecondBrain Mapping Matrix

| ContextOS Primitive | Definition | Current state in SecondBrain | Gap | Proposed module(s) | CLI/API surface | Acceptance tests |
|---|---|---|---|---|---|---|
| Cognitive Core | Governed think/plan/act/evaluate loop | Partial: ingest/retrieve/context-pack/chat loop exist | No unified runtime loop with plan verification and task graph execution | `brain/orchestrator/runtime.py`, `brain/tasks/*` | `sb tasks plan`, `sb tasks run` | Task plan created and runnable in safe mode |
| One Brain, Many Adapters | Central reasoning core + pluggable tools | Partial: ad-hoc tool usage in chat harness | No explicit adapter contracts/registry for all actions | `brain/adapters/registry.py`, `brain/orchestrator/action_gateway.py` | Internal registry + orchestrator calls | Allowed adapters execute; denied adapter blocked and logged |
| Sensors/Scouts/Events | Runtime signal capture from input, tools, policies, outcomes | Partial: multiple log tables (`ingests/actions/answers/chat`) | No normalized event envelope for lineage/replay | `brain/state/event_log.py` + migration for canonical `events` | Internal `log_event()` API | Core commands emit event rows with expected fields |
| Event Log (append-only) | Immutable per-turn artifacts and lineage | Existing SQLite logs but fragmented | Missing single append-only event table covering all major operations | `brain/db/migrations/004_*.sql`, `brain/state/event_log.py` | Internal logging hooks in commands | `ingest/pack/graph/decisions/tasks` each logs `events` record |
| Context Graph | Nodes/edges with provenance for GraphRAG | None | No graph storage/build/query path | `brain/graph/store.py`, `brain/graph/builder.py`, `brain/graph/query.py` | `sb graph build/query/show` | Build creates nodes/edges from fixtures; show/query works |
| Context Packs | Versioned working-memory artifact | Existing dataclass pack builder | Not versioned, not persisted, missing task plan + policy controls | `brain/context_packs/schema_v2.py`, `brain/context_packs/service.py` | `sb pack "<intent>" --json/--md --topk --web` | Pack has required fields + persisted JSON + citations |
| Decision Catalog | Typed decisions + rationale + evidence requirements | Basic `decision-extract` writes files | No durable catalog/index + graph linkage | `brain/decisions/catalog.py` | `sb decisions extract/list` | Extraction stores entries and list returns them |
| Intent/Task model + Task Graph | Intent templates -> dependency graph execution | None | No planner/task graph model | `brain/tasks/model.py`, `brain/tasks/planner.py` | `sb tasks plan` | Planned graph has steps, deps, risk, tool requirements |
| Orchestration Runtime | Verify and execute task graph under governance | Partial chat tool loop | No deterministic task runtime + approval gates | `brain/orchestrator/runtime.py` | `sb tasks run [--yes]` | Read-only actions run without prompt; write requires confirmation |
| Tool/Adapter Registry | Capability contracts, schema/permission checks | Partial in chat tools | No centralized contracts across commands/runtime | `brain/adapters/registry.py` | Internal adapter API | Invalid args/unknown capability rejected consistently |
| Governance Guardrails | Allowlist, deny-by-default, audit + approval gates | Minimal (implicit) | No explicit policy object + action gate enforcement | `brain/policies/guardrails.py`, `brain/orchestrator/action_gateway.py` | `sb tasks run --yes` semantics | Write action blocked without `--yes` and event logged |
| Evaluation + Regression | Offline tests + report artifact | Existing pytest suite; no CLI eval report | No unified eval CLI/report writing | `brain/eval/runner.py` | `sb eval` | Report written under `brain/eval/reports/` and command succeeds |
| Codified Context (Hot/Tiered) | Tiered hot-memory constitution + specialist routing + subsystem docs | Partial: layered `AGENTS.md`, profile-based specialists, context packs | Missing deterministic subsystem APIs and stale-spec preflight | `brain/context/*`, `brain/cli/context.py`, `contracts/registry/context_subsystems.yaml` | `sb context *`, `sb pack --strict`, `sb tasks plan/run --strict` | Registry/retrieval/drift/CLI tests pass with deterministic output |

## Notes for implementation sequencing

1. Start with shared foundations (`events`, graph tables, catalog tables, task graph tables).
2. Build deterministic graph/decision/task modules first.
3. Upgrade context pack service and wire to CLI while preserving existing output compatibility.
4. Add orchestration/action gateway and adapter registry.
5. Add tests and `sb eval` report runner.

## Codified Context Status (2026-03-04)

Implemented in this phase:

1. Subsystem registry contract at `contracts/registry/context_subsystems.yaml`.
2. Codified-context service APIs:
   - `list_subsystems()`
   - `get_files_for_subsystem()`
   - `search_context_documents()`
   - `find_relevant_context()`
   - `suggest_agent()`
3. Drift detector API (`detect(base_ref, strict)`), used by `sb context drift`.
4. Context pack routing hints (`routing_hints`) and codified-context events.
5. Preflight drift warnings in `sb pack` and `sb tasks plan/run/resume` with strict-mode blocking.
