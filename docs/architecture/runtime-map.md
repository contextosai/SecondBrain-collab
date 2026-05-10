# Runtime Map

Current as of 2026-04-25. This page maps runtime concepts to the current
implementation. Use it when deciding where a change belongs before editing code.

## Entry Surfaces

| Concept | Implementation |
| --- | --- |
| CLI router | `brain/cli/__init__.py` |
| Interactive chat | `brain/chat/repl.py`, `brain/chat/commands/`, `brain/chat/transport.py` |
| Local daemon API | `brain/serve/app.py`, `brain/serve/services.py`, `brain/serve/routers/` |
| React operator UI | `serve-ui/src/App.tsx`, `serve-ui/src/pages/`, `serve-ui/src/lib/api.ts` |
| Static UI served by daemon | `brain/serve/static_ui.py`, `brain/serve/static/` |
| Mac shell | `mac/SecondBrainMac/` |
| SDK facade | `brain/sdk/` |
| Gateway/channel ingress | `brain/gateway/`, `brain/channels/` |
| Durable background sessions | `brain/background_sessions/`, `brain/cli/sessions.py`, `brain/serve/routers/sessions.py` |
| Optional daemon worker | `brain/daemon/`, `brain/cli/daemon_cmd.py` |

## Runtime Initialization

| Concept | Implementation |
| --- | --- |
| CLI/kernel-safe shared services | `brain/runtime/service_factory.py` |
| Serve shared services | `brain/serve/services.py` |
| Settings and paths | `brain/config.py` |
| State database topology | `brain/db/topology.py` |
| Migrations | `brain/db/migrations/`, `brain/db/migrator.py`, `brain/state/` |
| UI CLI schema | `brain/ui_schema/`, `brain/ui_schema/cli_schema.json` |

## Runtime Loops

There is not one global planner. The main loops are:

| Loop | Implementation | Notes |
| --- | --- | --- |
| Chat turn executor | `brain/agent/harness.py` | Bounded tool-calling loop used by CLI and serve chat. |
| Chat REPL | `brain/chat/repl.py` | Interactive shell, slash commands, provider/model/profile changes, transcripts, terminal callbacks. |
| Serve chat runtime | `brain/serve/chat_runtime.py` | SSE queue/callback bridge, stream event contract, approval resume path. |
| Agentic runtime | `brain/agent/agentic.py` | Planner -> Executor -> Critic loop for goal-directed tasks. |
| LLM task planner | `brain/tasks/llm_planner.py` | Plan generation used by agentic/task paths. |
| Gateway session runtime | `brain/agent_runtime/runner.py` | Channel sessions, compaction, memory, gateway tools, outbound events. |
| Workflow/task execution | `brain/workflows/`, `brain/tasks/`, `brain/work_graph/`, `brain/orchestrator/` | Structured work and automation runs. |
| AI workforce execution | `brain/workforce/` | Declarative role teams compiled into background sessions, Work Graph context, project artifacts, and session automations. |
| Background session supervisor | `brain/background_sessions/runtime.py` | Starts native chat/agentic sessions or external Claude/Codex bridge sessions. |
| Background session automations | `brain/background_sessions/automations.py`, `brain/serve/session_automation_runtime.py` | Scheduled durable sessions and scout-style runs. |
| Daemon poll loop | `brain/daemon/supervisor.py`, `brain/daemon/workers.py` | Optional single-machine worker for sweeps, task queue draining, and harness refresh. |

## Agent Harness Collaborators

The chat harness is intentionally a thin facade over smaller collaborators:

- turn preparation: `brain/agent/turn_preparer.py`
- mutable per-turn state: `brain/agent/turn_state.py`
- budgets/deadlines: `brain/agent/turn_budget.py`
- tool scheduling: `brain/agent/tool_scheduler.py`
- bounded execution: `brain/agent/tool_executor_v2.py`
- outcome typing: `brain/agent/tool_outcomes.py`
- replay/idempotency: `brain/agent/replay_control.py`
- reflection: `brain/agent/reflection_engine.py`
- finalization: `brain/agent/turn_finalizer.py`
- artifacts: `brain/agent/artifact_store.py`
- callbacks: `brain/agent/callbacks.py`

See [../harness/index.md](../harness/index.md) for the deeper harness docs.

## Context, Retrieval, And Knowledge

| Concept | Implementation |
| --- | --- |
| Context pack service | `brain/context_packs/service.py` |
| Context pack builder/schema | `brain/context_packs/builder.py`, `brain/context_packs/schema_v2.py`, `brain/context_packs/contracts.py` |
| Context compiler/compaction | `brain/context/`, `brain/context/compiler.py`, `brain/context/compaction.py` |
| Hybrid retrieval | `brain/retrieve/`, especially `brain/retrieve/hybrid.py` |
| Vector store and file hashes | `brain/state/vector_store.py`, `brain/state/file_hashes.py` |
| Ingest/source tracking | `brain/ingest/`, `brain/cli/ingest.py`, `brain/db/migrations/*ingest*` |
| Promoted knowledge | `brain/knowledge/` |
| Graph/entity/ontology | `brain/graph/`, `brain/identity/`, `brain/ontology/` |
| Codebase sensor | `brain/codebase/`, `brain/cli/codebase_cmd.py` |
| Apple/local source integrations | `brain/apple/`, `docs/integrations/apple-local-m365.md`, `brain/db/migrations/*apple*` |

## Memory Layers

| Concept | Implementation |
| --- | --- |
| Kernel memory bundle | `brain/kernel/memory.py` |
| Persistent memory store | `brain/memory/store.py`, `brain/memory/models.py` |
| Memory retrieval | `brain/memory/retriever.py` |
| Memory review and promotion | `brain/memory/review_queue.py`, `brain/db/migrations/memory/` |
| Institutional memory | `brain/institutional/`, `brain/db/migrations/memory/003_institutional_memory.sql` |
| Antahkarana memory/cognitive state | `brain/antahkarana/chitta/`, `brain/db/topology.py` |

## Governance, Policy, And Approvals

| Concept | Implementation |
| --- | --- |
| Policy bundles and execution modes | `brain/policies/` |
| Kernel permission model | `brain/kernel/tooling/permissions.py` |
| Kernel tool executor | `brain/kernel/tooling/executor.py` |
| Chat tool scheduling/execution | `brain/agent/tool_scheduler.py`, `brain/agent/tool_executor_v2.py` |
| Command safety | `brain/policies/command_safety.py` |
| Orchestrator approvals | `brain/orchestrator/approvals.py`, `brain/orchestrator/action_gateway.py` |
| Serve approvals router | `brain/serve/routers/approvals.py` |
| Gateway approval lifecycle | `brain/gateway/` |
| Background session approval state | `brain/background_sessions/runtime.py`, `brain/background_sessions/store.py` |

## Tools, Adapters, And Capabilities

| Concept | Implementation |
| --- | --- |
| Chat/runtime tool registry | `brain/agent/tools.py` |
| Toolsets | `brain/agent/toolsets/` |
| Kernel tool registry | `brain/kernel/tooling/registry.py` |
| Kernel tools | `brain/kernel/tools/` |
| MCP registry and execution | `brain/mcp/`, `brain/adapters/mcp/` |
| Skill discovery/routing | `brain/skills/` |
| Agent registry/builder | `brain/agent_builder/`, `brain/agent_sdk/` |
| Provider registry/router | `brain/providers/` |
| Integrations | `brain/integrations/`, `brain/connectors/` |
| External coding-agent bridges | `brain/superpowers/`, `brain/background_sessions/bridges.py` |
| Agent patterns | `brain/patterns/` |

## Serve UI And Stream Contract

| Concept | Implementation |
| --- | --- |
| FastAPI app assembly | `brain/serve/app.py` |
| Shared services | `brain/serve/services.py` |
| WebSocket hub | `brain/serve/ws_hub.py`, `brain/serve/routers/ws.py` |
| Chat SSE runtime | `brain/serve/chat_runtime.py` |
| Stream event type source of truth | `brain/serve/chat_runtime.py::STREAM_EVENT_TYPES` |
| UI reducer handled event set | `serve-ui/src/lib/chat.ts::HANDLED_EVENT_TYPES` |
| Chat page rendering | `serve-ui/src/pages/ChatPage.tsx` |
| API client | `serve-ui/src/lib/api.ts` |
| Startup drift check | `GET /stream-events` in `brain/serve/routers/core.py` plus UI diff in `serve-ui/src/App.tsx` |

When adding a chat stream event, update all stream-contract files in the same
change. The browser warns when it receives a server event the reducer does not
handle.

## Observability, Quality, And Improvement

| Concept | Implementation |
| --- | --- |
| Runtime observation envelopes | `brain/obs/`, `brain/db/migrations/runtime/008_observation_envelopes.sql` |
| Decision traces | `brain/obs/trace_store.py`, `brain/cli/traces.py` |
| Chat/session logging | `brain/state/event_log.py`, `brain/chat/session_store.py` |
| Quality control plane | `brain/quality/` |
| Evals | `brain/eval/`, `brain/evals/` |
| Simulations | `brain/simulations/` |
| Conversation improvement | `brain/improvement/` |
| Autotune | `brain/autotune/` |
| Reports | `brain/reports/`, `brain/cli/report_cmd.py` |

## Persistence

The split topology is defined in `brain/db/topology.py`.

| Database | Tables owned |
| --- | --- |
| `runtime.db` | runtime events, chat sessions/messages, tool calls, approvals, integrations, gateway queues, A2A runtime, music runtime, observations, background sessions, subagent runs |
| `memory.db` | working memory, episodes, long-term memories, review queue, institutional memory, memory lifecycle |
| `knowledge.db` | raw/promoted artifacts, facts, evidence, graph and entity tables, context items, captures, ingest sources, people identity, decision catalog |
| `work.db` | tasks, workflows, task workspaces, projects, commitments, actions, quality/eval/autotune/improvement state, agent and skill registry governance |
| `travel.db` | travel goals, events, preferences, plans, loyalty programs |
| `antahkarana.db` | Antahkarana cognitive-layer tables |

Legacy top-level migrations currently run through `048_chat_turn_journal.sql`.
Split domain migrations currently include runtime `001` through `010`, memory
`001` through `004`, knowledge `001` through `003`, work `001` through `007`,
and travel `001`.
