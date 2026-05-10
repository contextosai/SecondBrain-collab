# Runtime Overview

Current as of 2026-04-25. This page explains how a request moves through the
live runtime. For the implementation map, see
[runtime-map.md](runtime-map.md). For diagrams, see
[../visual/secondbrain-architecture.md](../visual/secondbrain-architecture.md).

## High-Level Flow

```mermaid
flowchart TD
  U["User, automation, channel, or SDK caller"]
  U --> S{"Entry surface"}
  S --> CLI["sb CLI"]
  S --> API["sb serve API / React UI / Mac shell"]
  S --> CH["Gateway channel"]
  S --> SDK["brain.sdk"]

  CLI --> INIT["Runtime initialization\nsettings + migrations + service factories"]
  API --> INIT
  CH --> INIT
  SDK --> INIT

  INIT --> CTX["Context assembly\nretrieval + context packs + memory + active session state"]
  CTX --> LOOP{"Runtime loop"}
  LOOP --> HARNESS["AgentHarness\ninteractive or serve chat turn"]
  LOOP --> AGENTIC["AgenticRuntime\nPlanner -> Executor -> Critic"]
  LOOP --> BG["Background session supervisor\nnative or bridge engine"]
  LOOP --> GWRUN["Gateway AgentRuntime\nchannel session turn"]
  LOOP --> WF["Task / workflow executor"]

  HARNESS --> GOV["Policy, approval, and tool gates"]
  AGENTIC --> GOV
  BG --> GOV
  GWRUN --> GOV
  WF --> GOV

  GOV --> TOOLS["Tool execution\nagent tools, kernel tools, MCP, integrations"]
  TOOLS --> LOOP
  LOOP --> OUT["Answer, artifact, action, or outbound message"]
  OUT --> STORE["Persist local state\nsplit SQLite DBs + vector/file artifacts"]
  STORE --> OBS["Observability and quality hooks\ntraces, observation envelopes, eval/improvement/autotune"]
```

## 1. A Request Enters

Most work enters through one of these surfaces:

- `sb`, assembled in `brain/cli/__init__.py`
- `sb chat`, implemented in `brain/chat/repl.py`
- `sb serve`, assembled in `brain/serve/app.py` and consumed by `serve-ui/src`
- gateway/channel sessions under `brain/gateway/` and `brain/channels/`
- durable session automation under `brain/background_sessions/`
- programmatic access through `brain/sdk/`

The same request may also originate from a scheduled automation, webhook,
background session retry, daemon worker, or UI command runner.

## 2. Runtime State Is Prepared

The runtime resolves settings, state paths, migrations, and shared service
objects before doing real work.

Main initialization paths:

- `brain/runtime/service_factory.py` for CLI/kernel-safe service access
- `brain/serve/services.py` for FastAPI service construction
- `brain/db/topology.py` for split SQLite database routing
- `brain/state/` and `brain/db/migrations/` for migrations and event stores

The current state topology is split across `runtime.db`, `memory.db`,
`knowledge.db`, `work.db`, `travel.db`, and `antahkarana.db`, with Chroma/vector
state and filesystem artifacts alongside them.

## 3. Context Is Assembled

Context is not just prompt stuffing. Depending on the surface and options, the
runtime combines:

- vault files and ingested/promoted knowledge
- source tracking and file hashes
- hybrid retrieval from `brain/retrieve/`
- context-pack compilation from `brain/context_packs/`
- persistent memory from `brain/memory/`
- active chat/session history from `brain/chat/session_store.py`
- Antahkarana/cognitive context when enabled
- task, workflow, project, and background-session metadata

Large contexts may be compacted before generation. Chat and serve paths share
the model-aware compaction helpers in `brain/context/` and
`brain/context_packs/`.

## 4. The Runtime Chooses A Loop

There is no single planner for the whole repo. The current runtime has several
purpose-built loops:

| Loop | Primary modules | Used for |
| --- | --- | --- |
| Chat turn harness | `brain/agent/harness.py`, `brain/chat/repl.py`, `brain/serve/chat_runtime.py` | interactive and web chat turns with tools, streaming, approvals, citations, and memory |
| Agentic runtime | `brain/agent/agentic.py`, `brain/tasks/llm_planner.py` | goal-directed Planner -> Executor -> Critic tasks |
| Background sessions | `brain/background_sessions/` | durable native/Claude/Codex sessions with heartbeats, checkpoints, artifacts, retry, and branching metadata |
| Gateway runtime | `brain/agent_runtime/runner.py`, `brain/gateway/` | channel-backed sessions, inbound dedupe, lanes, outbound delivery, and approval lifecycle |
| Workflow/task runtime | `brain/workflows/`, `brain/tasks/`, `brain/orchestrator/` | structured task graphs, workflow runs, and operational automations |
| Domain runtimes | `brain/data_agent/`, `brain/grounded/`, `brain/meeting/`, `brain/marketing/`, `brain/travel/`, `brain/antahkarana/` | specialized product surfaces built on shared context, memory, policy, and persistence |

## 5. Tools Execute Under Governance

Tool calls are classified and mediated before execution. Read-only operations,
local writes, external calls, bridge sessions, and network-backed integrations
do not share one permission path.

The main governance modules are:

- `brain/policies/`
- `brain/kernel/tooling/permissions.py`
- `brain/kernel/tooling/executor.py`
- `brain/agent/tool_scheduler.py`
- `brain/agent/tool_executor_v2.py`
- `brain/orchestrator/approvals.py`
- `brain/serve/routers/approvals.py`
- `brain/gateway/`

Serve chat publishes policy decisions over SSE. CLI chat renders permission
prompts directly. Background sessions can pause in `awaiting_approval` with an
approval request ID stored in `background_agent_sessions`.

## 6. Results Persist Locally

Results may write to:

- chat/session rows and `session_events`
- background session checkpoints and artifacts
- task/workflow/project tables
- memory review queues and durable memories
- knowledge, evidence, graph, and decision-catalog tables
- approval and policy records
- runtime observation envelopes and traces
- vector stores and filesystem artifacts

The local databases are the operational ledgers. Generated output directories,
vault files, Chroma state, logs, and built static UI assets are supporting local
state around those ledgers.

## 7. Observability Feeds Quality Loops

The runtime records enough detail to inspect and improve behavior locally:

- chat events and tool calls are persisted through `EventLog` and `SessionStore`
- serve chat event types are declared in `STREAM_EVENT_TYPES`
- the React client handles the matching set in `HANDLED_EVENT_TYPES`
- runtime observations live in `brain/obs/`
- evals, quality reports, simulations, conversation improvement, and autotune
  are handled by `brain/eval/`, `brain/evals/`, `brain/quality/`,
  `brain/simulations/`, `brain/improvement/`, and `brain/autotune/`

For a new stream event, update the serve event list, the UI reducer, and the
chat page rendering together. See
[../specs/agent-harness-frontend-contract.md](../specs/agent-harness-frontend-contract.md).
