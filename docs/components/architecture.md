# SecondBrain Technical Architecture

Current as of 2026-04-25. This is the active implementation-aligned
architecture reference for `/opt/SecondBrain`.

## Purpose

- describe the runtime surfaces a user or operator can enter through
- show how chat turns, background sessions, workflows, and integrations share
  context, policy, tools, and persistence
- map the current split-state storage layout and the modules that own it
- point maintainers to the source files that should be checked before changing a
  boundary

## System Overview

```mermaid
flowchart LR
  USER["User / Operator"]

  subgraph SURFACES["Entry surfaces"]
    CLI["sb CLI\nbrain/cli/__init__.py"]
    SERVE["Local daemon API\nbrain/serve/app.py"]
    UI["React operator UI\nserve-ui/src"]
    SDK["SDK facade\nbrain/sdk/"]
    GATE["Gateway + channels\nbrain/gateway/\nbrain/channels/"]
    MAC["Mac shell\nmac/SecondBrainMac/"]
  end

  subgraph LOOPS["Runtime loops"]
    CHAT["Chat REPL / serve chat\nbrain/chat/\nbrain/serve/chat_runtime.py"]
    HARNESS["AgentHarness\nbrain/agent/harness.py"]
    AGENTIC["AgenticRuntime\nbrain/agent/agentic.py"]
    BG["Durable background sessions\nbrain/background_sessions/"]
    GWRUN["Gateway AgentRuntime\nbrain/agent_runtime/runner.py"]
    WF["Tasks + workflows\nbrain/tasks/\nbrain/workflows/"]
  end

  subgraph CONTEXT["Context, memory, and knowledge"]
    INGEST["Ingest + source tracking\nbrain/ingest/\nbrain/codebase/"]
    RET["Hybrid retrieval\nbrain/retrieve/"]
    PACK["Context packs\nbrain/context_packs/"]
    MEM["Memory subsystem\nbrain/memory/"]
    KNOW["Knowledge + graph\nbrain/knowledge/\nbrain/graph/"]
  end

  subgraph GOV["Governance"]
    POLICY["Policies + approvals\nbrain/policies/\nbrain/orchestrator/approvals.py"]
    KERNEL["Kernel primitives\nbrain/kernel/"]
    TOOLS["Tool registries\nbrain/agent/tools.py\nbrain/kernel/tooling/"]
  end

  subgraph EXT["Capabilities and integrations"]
    MCP["MCP plane\nbrain/mcp/\nbrain/adapters/mcp/"]
    INT["Connectors + integrations\nbrain/connectors/\nbrain/integrations/"]
    BRIDGE["Claude/Codex bridges\nbrain/superpowers/\nbrain/background_sessions/bridges.py"]
    PATTERNS["Agent patterns\nbrain/patterns/"]
  end

  subgraph STATE["Local state"]
    DBS[("Split SQLite state\nruntime.db, memory.db,\nknowledge.db, work.db,\ntravel.db, antahkarana.db")]
    VEC["Vector stores\nstate/retrieval (LanceDB default)"]
    VAULT["Vault + local files\nvault/"]
    ART["Artifacts, reports, traces\nstate_dir / out / logs"]
  end

  subgraph QUALITY["Observability and quality"]
    OBS["Runtime observations\nbrain/obs/"]
    QA["Quality / eval / autotune\nbrain/quality/\nbrain/eval/\nbrain/evals/\nbrain/autotune/"]
    SIM["Simulation + improvement\nbrain/simulations/\nbrain/improvement/"]
  end

  USER --> CLI
  USER --> UI
  UI --> SERVE
  MAC --> SERVE
  SDK --> CHAT
  SDK --> AGENTIC
  GATE --> GWRUN
  CLI --> CHAT
  SERVE --> CHAT
  SERVE --> BG
  CLI --> AGENTIC
  CLI --> WF
  CLI --> MCP
  CLI --> INT

  CHAT --> HARNESS
  BG --> HARNESS
  BG --> AGENTIC
  BG --> BRIDGE
  HARNESS --> TOOLS
  AGENTIC --> KERNEL
  GWRUN --> POLICY
  WF --> KERNEL

  HARNESS --> PACK
  PACK --> RET
  RET --> KNOW
  RET --> VAULT
  HARNESS --> MEM
  INGEST --> KNOW
  INGEST --> VEC

  TOOLS --> POLICY
  TOOLS --> MCP
  TOOLS --> INT
  KERNEL --> POLICY
  POLICY --> DBS

  CHAT --> DBS
  BG --> DBS
  GWRUN --> DBS
  WF --> DBS
  MEM --> DBS
  KNOW --> DBS
  EXT --> DBS
  OBS --> DBS
  QA --> DBS
  SIM --> DBS
  HARNESS --> OBS
```

## Entry Surfaces

### `sb` CLI

The CLI is assembled in `brain/cli/__init__.py`. It is still the broadest
operator surface and registers command groups for chat, ingest/context,
knowledge, memory, workflows, gateway, sessions, superpowers, daemon,
grounded reasoning, autotune, quality, MCP, providers, integrations, travel,
marketing, Antahkarana, Indriya, codebase sensors, and other domain commands.

For user-facing CLI changes, keep `brain/ui_schema/cli_schema.json` in sync
with `sb ui-schema --write-default`.

### `sb serve` and the operator UI

`brain/serve/app.py` builds the local FastAPI daemon used by the browser UI and
Mac shell. It mounts routers for chat, sessions, approvals, automations,
integrations, context packs, memory, quality, runs, work, notifications,
superpowers, MCP, A2A, wiki, and WebSocket streams, then serves the built React
UI from `brain/serve/static/`.

`serve-ui/src/App.tsx` is the current operator UI shell. It routes to cockpit,
chat, agent runs, automations, approvals, knowledge, memory, quality, context
packs, superpowers, cognition, CLI runner, settings, and docs.

### Gateway and channels

Gateway/channel execution is separate from the chat REPL. Channel adapters feed
`brain/gateway/`, which handles dedupe, routing, session lanes, outbound queues,
and approvals. The runtime turn loop for gateway sessions lives in
`brain/agent_runtime/runner.py`.

### SDK and Mac shell

`brain/sdk/` provides programmatic access to stable runtime functions. The Mac
app under `mac/SecondBrainMac/` is a shell over the same local daemon and CLI
capabilities, not a separate backend.

## Runtime Loops

### Chat turns

Interactive chat (`brain/chat/repl.py`) and serve chat
(`brain/serve/chat_runtime.py`) both converge on `AgentHarness`. The harness is
a bounded turn executor with dedicated collaborators for preparation, budgets,
tool scheduling, tool execution, replay control, reflection, and finalization.
It emits tool activity, retrieval, thinking, usage, approval, and diagnostic
events through callback interfaces.

### Durable background sessions

`brain/background_sessions/` persists long-running sessions in the runtime DB.
A session can run with:

- `engine=native`, `runner_kind=chat` through the chat harness
- `engine=native`, `runner_kind=agentic` through `AgenticRuntime`
- `engine=claude` or `engine=codex`, `runner_kind=bridge` through external CLI
  bridge adapters

Background sessions record status, heartbeats, checkpoints, artifacts, parent
or branch metadata, approval request IDs, and retry/expiry settings. `sb serve`
starts a `BackgroundSessionSupervisor`; `sb daemon start/restart/status/stop`
controls a separate optional local worker process for periodic maintenance and
queued work.

### Agentic tasks and workflows

`brain/agent/agentic.py` implements the goal-directed Planner -> Executor ->
Critic loop. Planning uses `brain/tasks/llm_planner.py`; execution is kernel
tooling-backed; critique and trace persistence feed the quality/control-plane
stores.

Workflow and task execution live under `brain/workflows/`, `brain/tasks/`,
`brain/work_graph/`, and `brain/orchestrator/`.

### Domain agents

Domain-specific surfaces reuse the same primitives rather than owning separate
policy or storage stacks. Examples include `brain/data_agent/`,
`brain/grounded/`, `brain/meeting/`, `brain/marketing/`, `brain/travel/`,
`brain/antahkarana/`, and the Indriya runtime under
`brain/antahkarana/indriya/`.

## Context, Memory, And Knowledge

The runtime context plane combines:

- local sources and ingest tracking from `brain/ingest/`
- codebase indexing from `brain/codebase/`
- hybrid retrieval from `brain/retrieve/`
- compiled context packs from `brain/context_packs/` and `brain/context/`
- persistent memories from `brain/memory/`
- promoted knowledge, entities, graphs, captures, and evidence from
  `brain/knowledge/`, `brain/graph/`, `brain/ontology/`, and related packages

`brain/runtime/service_factory.py` and `brain/serve/services.py` are the main
places that construct shared services such as settings, migrations, event logs,
retrievers, memory stores, vector stores, and approval policies.

## Governance And Tool Execution

SecondBrain treats read-only, local write, network, and externally delegated
actions differently.

The main governance areas are:

- `brain/policies/` for execution and approval modes
- `brain/kernel/run_context.py` and `brain/kernel/tooling/` for kernel-level
  tool execution, budgets, and permission checks
- `brain/agent/tools.py` and `brain/agent/toolsets/` for chat/runtime tools
- `brain/orchestrator/action_gateway.py` and
  `brain/orchestrator/approvals.py` for higher-level action mediation
- `brain/serve/routers/approvals.py` for operator UI approval flows
- `brain/gateway/` for channel approval lifecycles

MCP, external integrations, and Claude/Codex bridge sessions must pass through
these policy surfaces when they can perform side effects.

## Persistence Topology

SecondBrain is local-first and SQLite-centered. The current topology is split by
domain in `brain/db/topology.py`:

| Database | Main responsibilities |
| --- | --- |
| `runtime.db` | chat sessions/messages, tool calls, events, gateway queues, approvals, integrations, A2A runtime, background sessions, observations, subagent runs |
| `memory.db` | working memory, episodes, long-term memories, review queue, institutional memory, lifecycle data |
| `knowledge.db` | raw and promoted artifacts, facts, evidence, graph/entity data, context items, captures, ingest sources, decision catalog, people identity |
| `work.db` | tasks, workflows, task workspaces, projects, actions, reports, eval/quality/autotune/improvement state, agent/skill registry governance |
| `travel.db` | travel goals, events, preferences, plans, loyalty programs |
| `antahkarana.db` | cognitive-layer state for Antahkarana packages |

Vector state lives under the configured Chroma directory. Vault content,
artifacts, reports, backups, logs, and generated UI files are local filesystem
state around the SQLite ledgers.

## Observability And Quality

Runtime observability is intentionally local:

- `brain/obs/` stores decision traces and runtime observation envelopes
- chat/session events are persisted through `brain/chat/session_store.py` and
  `brain/state/event_log.py`
- serve chat publishes SSE events from `brain/serve/chat_runtime.py`
- `serve-ui/src/lib/chat.ts` reduces the stream into UI state and warns when the
  server emits an unhandled event type
- quality, eval, simulation, improvement, and autotune loops live under
  `brain/quality/`, `brain/eval/`, `brain/evals/`, `brain/simulations/`,
  `brain/improvement/`, and `brain/autotune/`

## Extension Points

Prefer the existing extension points before adding a new runtime layer:

- CLI commands under `brain/cli/`
- agent toolsets under `brain/agent/toolsets/`
- kernel tools under `brain/kernel/tools/` and `brain/kernel/tooling/`
- skill bundles discovered by `brain/skills/`
- MCP servers and governance under `brain/mcp/`
- integration/connectors under `brain/integrations/` and `brain/connectors/`
- workflow specs and stores under `brain/workflows/`
- provider implementations under `brain/providers/`
- agent patterns under `brain/patterns/`
- operator UI routes under `serve-ui/src/pages/` plus matching serve routers

## Reading Order For Maintainers

- [../architecture/runtime-map.md](../architecture/runtime-map.md)
- [../architecture/runtime-overview.md](../architecture/runtime-overview.md)
- [../visual/secondbrain-architecture.md](../visual/secondbrain-architecture.md)
- [../harness/index.md](../harness/index.md)
- [../guides/chat.md](../guides/chat.md)
- [../guides/ingest-and-context.md](../guides/ingest-and-context.md)
- [../guides/memory.md](../guides/memory.md)
- [../guides/workflows.md](../guides/workflows.md)
- [../guides/gateway.md](../guides/gateway.md)
- [../specs/agent-harness-frontend-contract.md](../specs/agent-harness-frontend-contract.md)
- [mcp/overview.md](mcp/overview.md)
- [antahkarana/overview.md](antahkarana/overview.md)
