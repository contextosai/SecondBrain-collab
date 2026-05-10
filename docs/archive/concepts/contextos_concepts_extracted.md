# ContextOS Concepts Extracted

This document summarizes the ContextOS concepts found in `/opt/contextosai` and maps each concept to how it should be realized inside SecondBrain.

## Sources reviewed

- `src/content/docs/overview.mdx`
- `src/content/docs/how-it-works.mdx`
- `src/content/docs/foundations/*.mdx` (cognitive-core, knowledge-graph, governance, orchestration, evaluation-observability, agentic-context-engineering)
- `src/content/docs/implementation/*.mdx` (context-pack, decision-catalog, intent-task-catalog, workflows)
- `src/content/docs/reference/architecture.mdx`
- `src/content/docs/reference/components/*.mdx` (orchestrator, tool-manager, observability, intent/risk/task components)
- `src/content/docs/glossary.mdx`
- `src/content/docs/reference/trusted-ai-agents-cloud.mdx`

## Core primitives (definition -> why it matters -> mapping to SecondBrain)

### 1) Cognitive Core
- **Definition:** A governed runtime loop: perceive, classify, compile context, plan, verify, decide, act, synthesize, evaluate, learn.
- **Why it matters:** Converts LLM behavior from “best effort” into bounded, auditable execution.
- **SecondBrain mapping:** Add a deterministic orchestration runtime layer on top of existing ingest/retrieval/context-pack modules.

### 2) One Brain, Many Adapters
- **Definition:** Central planning/governance brain with many tool adapters behind policy-enforced gateways.
- **Why it matters:** Separation of reasoning and action; easier governance and safer tool expansion.
- **SecondBrain mapping:** Keep local-first “brain” in `/brain`; add adapter registry + action gateway for all tool calls.

### 3) Sensors / Scouts / Events (signal capture)
- **Definition:** Perception stage captures runtime signals (request metadata, context signals, tool outcomes, policy outcomes, feedback).
- **Why it matters:** Reliable planning and risk-aware behavior requires structured signals, not raw text only.
- **SecondBrain mapping:** Normalize command/session/turn signals into structured events in SQLite; expose simple signal extractors from vault and runtime state.

### 4) Event Log (append-only lineage)
- **Definition:** Immutable lineage of decisions, tool calls, manifests, and outcomes.
- **Why it matters:** Auditability, replay, incident debugging, and evaluation.
- **SecondBrain mapping:** Extend SQLite with a canonical `events` table while preserving existing tables.

### 5) Context Graph
- **Definition:** Entity/relation graph (ontology-aligned) with evidence/provenance on edges.
- **Why it matters:** Better retrieval and traceable reasoning than keyword/vector-only search.
- **SecondBrain mapping:** Add local SQLite graph tables (nodes/edges), build from markdown/frontmatter/wiki-links/tags, and query from CLI.

### 6) Context Packs (working memory artifact)
- **Definition:** Versioned runtime artifact that bundles intent, policy, tools, evidence, memory, constraints, and gates.
- **Why it matters:** Reproducible, testable context assembly instead of ad-hoc prompts.
- **SecondBrain mapping:** Upgrade context pack schema to versioned Pydantic model; persist each generated pack in local state.

### 7) Decision Catalog + Task Graph + Intent model
- **Definition:** Typed decisions with evidence requirements plus intent-to-task templates and dependency-aware task graphs.
- **Why it matters:** Deterministic planning, compliance, and explainability.
- **SecondBrain mapping:** Extract/store decisions from notes, create task graph planner, and map intents/goals to templates.

### 8) Orchestration / Execution runtime
- **Definition:** Think -> Plan -> Act loop with plan verification and controlled execution.
- **Why it matters:** Prevents unsafe free-form tool use and enforces order of operations.
- **SecondBrain mapping:** Add orchestrator module that consumes context packs and executes task graphs via action gateway.

### 9) Tool / Adapter registry (capability contracts)
- **Definition:** Registry of capabilities with schema/permission constraints and execution policies.
- **Why it matters:** Tool safety, composability, and controlled surface area.
- **SecondBrain mapping:** Add explicit adapter registry for local filesystem/retrieval/graph/decisions/ingest actions.

### 10) Governance (policies, allowlists, guardrails, audit)
- **Definition:** Policy-first controls (deny by default, proof obligations, approval gates, runtime checks).
- **Why it matters:** Avoid unsafe actions and provide compliance evidence.
- **SecondBrain mapping:** Introduce local policy guardrails and confirmation gates (especially for write actions).

### 11) Evaluation (offline + online hooks)
- **Definition:** Regression harness with golden cases plus runtime metrics and reports.
- **Why it matters:** Catches regressions before release and tracks trust/performance over time.
- **SecondBrain mapping:** Add `sb eval` CLI to run deterministic checks and write markdown report locally.

## Implementation principles distilled for SecondBrain

- Preserve local-first memory: vault + local SQLite + local vector store remain source of truth.
- Prefer deterministic extraction/planning first; LLM augmentation is optional and guarded.
- Make every important stage produce auditable artifacts (events, manifests, pack/task/decision IDs).
- Keep action side effects behind a single allowlist gateway.
- Maintain backwards compatibility for existing CLI commands and output expectations.
