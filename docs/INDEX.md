# Documentation Index

_Auto-generated; do not hand-edit. Regenerate with `sb codebase docs-index --write`._

_Generated 2026-05-10T13:48:20.115392+00:00 from `docs` (102 markdown files indexed; excluded subdirs: archive)._

Use this as a routing table — read the linked file directly when you need the detail. Don't try to hold every doc in working memory.

## (top-level)

- [`MEMORY_API.md`](MEMORY_API.md) — **SecondBrain Memory API v1** — > **AI you can audit. Memory that improves itself.** A memory + > grounded-retrieval API that other agents (Claude Code, Cursor, ChatGPT, >…
- [`PLUGGING_INTO_CLAUDE_CODE.md`](PLUGGING_INTO_CLAUDE_CODE.md) — **Plugging into the SecondBrain Memory API** — The SecondBrain **Memory API** is the durable memory + grounded-retrieval layer agents plug into. **AI you can audit:** every response carr…
- [`QUALITY.md`](QUALITY.md) — **Memory API v1 — Published Quality Scorecard** — The Memory API's brand promise is **AI you can audit**: every memory-bearing response carries a [`Citation`](../contracts/memory_api_v1.yam…
- [`README.md`](README.md) — **Docs Index** — Use this as the human-facing docs entrypoint.
- [`agent-harness-claude-code-learnings.md`](agent-harness-claude-code-learnings.md) — **Agent Harness Claude Code Learnings** — SecondBrain already had several pieces of a governed local agent runtime:
- [`autodata.md`](autodata.md) — **AutoData — Agentic Self-Instruct** — > Re-implementation of Meta AI's > [AutoData](https://facebookresearch.github.io/RAM/blogs/autodata/) > (Kulikov et al., 2026) inside Secon…
- [`chat_reliability.md`](chat_reliability.md) — **`sb chat` Reliability Architecture** — *Added 2026-04-16 — see `brain/chat/transport_events.py`, `brain/chat/transport.py`, `brain/chat/turn_journal.py`, `brain/chat/commands/dia…
- [`embeddings.md`](embeddings.md) — **Embeddings & Retrieval** — SecondBrain ships a pluggable embedding stack with seven providers, two modern API rerankers, query expansion, adaptive top-k, and an offli…
- [`integrations_architecture.md`](integrations_architecture.md) — **Integrations Architecture** — SecondBrain integrates three external services — Ollama, n8n, and Dify — without replacing any part of its cognitive core. The core (planni…
- [`testing_strategy.md`](testing_strategy.md) — **Testing Strategy** — SecondBrain has outgrown the "put new coverage in one more smoke file" phase. The practical strategy going forward should be:

## `architecture/`

- [`architecture/adapters-and-tools.md`](architecture/adapters-and-tools.md) — **Adapters And Tools** — Current as of 2026-04-25.
- [`architecture/observability.md`](architecture/observability.md) — **Observability** — Current as of 2026-04-25.
- [`architecture/runtime-map.md`](architecture/runtime-map.md) — **Runtime Map** — Current as of 2026-04-25. This page maps runtime concepts to the current implementation. Use it when deciding where a change belongs before…
- [`architecture/runtime-overview.md`](architecture/runtime-overview.md) — **Runtime Overview** — Current as of 2026-04-25. This page explains how a request moves through the live runtime. For the implementation map, see [runtime-map.md]…

## `builders/`

- [`builders/add-a-tool.md`](builders/add-a-tool.md) — **Add A Tool** — The smallest public builder path is to add a custom tool using `brain.patterns`.
- [`builders/evals.md`](builders/evals.md) — **Evals** — SecondBrain has multiple eval and quality layers already.
- [`builders/workforce-specs.md`](builders/workforce-specs.md) — **Workforce Specs** — This page is for contributors and automation authors extending the AI workforce layer. For the operator workflow, start with [guides/workfo…

## `components/`

- [`components/a2a.md`](components/a2a.md) — **A2A** — SecondBrain’s `brain/a2a` package now treats the local queue as a delivery layer for A2A-shaped contracts rather than as a standalone bespo…
- [`components/antahkarana/api.md`](components/antahkarana/api.md) — **Antahkarana API** — The Antahkarana package exposes the cognitive-loop primitives used by the CLI and chat runtime. Builder integrations should prefer the publ…
- [`components/antahkarana/overview.md`](components/antahkarana/overview.md) — **Antahkarana** — Antahkarana is the cognitive loop that sits above the core runtime in SecondBrain.
- [`components/architecture.md`](components/architecture.md) — **SecondBrain Technical Architecture** — Current as of 2026-04-25. This is the active implementation-aligned architecture reference for `/opt/SecondBrain`.
- [`components/data-agent/api.md`](components/data-agent/api.md) — **Data Agent API** — `DataAgent` is the advanced grounded answer surface for analytical and structured questions.
- [`components/kernel/overview.md`](components/kernel/overview.md) — **brain/kernel — SecondBrain Kernel Reference** — _Last updated: 2026-03-02 (as-built, corrected against source)_
- [`components/marketing/overview.md`](components/marketing/overview.md) — **Marketer** — `sb marketer` is the campaign-planning agent surface in SecondBrain.
- [`components/mcp/api.md`](components/mcp/api.md) — **MCP API** — SecondBrain ships a curated **MCP Marketplace** registry and CLI for discovering, searching, and configuring Model Context Protocol servers.
- [`components/mcp/overview.md`](components/mcp/overview.md) — **MCP In SecondBrain** — SecondBrain treats MCP as a governed capability plane rather than a loose collection of server-specific adapters.
- [`components/patterns/overview.md`](components/patterns/overview.md) — **Agent Patterns** — SecondBrain ships a canonical agent-pattern library in `/opt/SecondBrain/brain/patterns/`.
- [`components/travel/overview.md`](components/travel/overview.md) — **Travel** — `sb travel` is the domain-specific travel planning surface in SecondBrain.

## `contributor/`

- [`contributor/README.md`](contributor/README.md) — **DevEx Docs** — This directory is the contributor-facing entrypoint for working on SecondBrain itself.
- [`contributor/agent-operability.md`](contributor/agent-operability.md) — **Agent Operability** — SecondBrain is designed to be worked on by coding agents under human direction. Keep the repo legible enough that an agent can discover con…
- [`contributor/cli-change-checklist.md`](contributor/cli-change-checklist.md) — **CLI Change Checklist** — Use this checklist whenever a change adds, removes, renames, or changes behavior for an `sb` command, option, argument, help string, defaul…
- [`contributor/component-test-entrypoints.md`](contributor/component-test-entrypoints.md) — **Component Test Entrypoints** — Use this page to choose the smallest useful validation loop for the component you touched. Start with the narrow loop, then expand only whe…
- [`contributor/quickstart.md`](contributor/quickstart.md) — **SecondBrain Contributor Quickstart** — This is the main setup path for contributors working from a user-owned local checkout.

## `demos/`

- [`demos/developer-workflow.md`](demos/developer-workflow.md) — **Developer Workflow Demo** — This demo is for users who want to evaluate SecondBrain as a builder surface after the personal-knowledge demo works. It stays offline-frie…
- [`demos/personal-knowledge.md`](demos/personal-knowledge.md) — **Personal Knowledge Demo** — This is the main new-user demo. It proves that SecondBrain can ingest a small local corpus, build local context, and answer from citations…

## `explanations/`

- [`explanations/how-context-works.md`](explanations/how-context-works.md) — **How Context Works** — SecondBrain does not treat "context" as just prompt stuffing.

## `getting-started/`

- [`getting-started/QUICKSTART_DOCKER.md`](getting-started/QUICKSTART_DOCKER.md) — **Docker quickstart** — Bring up the SecondBrain Memory API in a single container with `docker compose up`. This is the shortest path from a clean machine to a run…
- [`getting-started/index.md`](getting-started/index.md) — **Getting Started** — SecondBrain is a local-first runtime for retrieval, memory, governed execution, and agent workflows. This page is the new-user path: get on…
- [`getting-started/provider-keys.md`](getting-started/provider-keys.md) — **Provider Keys** — This is the active setup guide for configuring provider secrets in SecondBrain.

## `guides/`

- [`guides/automations-routines.md`](guides/automations-routines.md) — **Automations and routines** — SecondBrain integrates **recurring automations** (similar in spirit to scheduled/API agent “routines”): you define a prompt and schedule on…
- [`guides/chat.md`](guides/chat.md) — **`sb chat`** — `sb chat` is the interactive REPL for grounded, tool-using conversations in SecondBrain.
- [`guides/gateway.md`](guides/gateway.md) — **Gateway** — The gateway is SecondBrain's persistent runtime surface for channel-backed sessions, approvals, and outbound delivery state.
- [`guides/grounded-reasoning.md`](guides/grounded-reasoning.md) — **Grounded Reasoning** — The grounded reasoning subsystem is the closed-corpus reasoning path behind `sb grounded`.
- [`guides/ingest-and-context.md`](guides/ingest-and-context.md) — **Ingest And Context** — This guide covers the current ingestion path, promoted knowledge flow, and context-compilation surfaces.
- [`guides/integrations.md`](guides/integrations.md) — **Optional Integrations Operator Guide** — SecondBrain can use Ollama, n8n, Dify, and plugin-backed connectors such as Microsoft Teams without giving up planning, memory, approvals,…
- [`guides/memory.md`](guides/memory.md) — **Memory** — SecondBrain has a first-class persistent memory subsystem exposed through `sb memory`.
- [`guides/plugins.md`](guides/plugins.md) — **Plugins** — SecondBrain plugins are declarative capability bundles. A plugin manifest tells operators which connector, kernel tool, MCP server, skill,…
- [`guides/quality-control-plane.md`](guides/quality-control-plane.md) — **Quality Control Plane** — The quality control plane unifies runtime traces, eval suites, grounded trajectories, autotune runs, and conversation improvement reports i…
- [`guides/workflows.md`](guides/workflows.md) — **Workflows** — SecondBrain workflow support lives under `sb workflow` and the `brain/workflows/` package.
- [`guides/workforce.md`](guides/workforce.md) — **AI Workforce** — SecondBrain workforces are declarative, local-first teams of background agents. They reuse existing runtime primitives instead of adding a…

## `harness/`

- [`harness/collaborators/artifact-store.md`](harness/collaborators/artifact-store.md) — **ArtifactStore** — **File:** `brain/agent/artifact_store.py`
- [`harness/collaborators/reflection-engine.md`](harness/collaborators/reflection-engine.md) — **ReflectionEngine** — **File:** `brain/agent/reflection_engine.py`
- [`harness/collaborators/replay-control.md`](harness/collaborators/replay-control.md) — **ReplayControl** — **File:** `brain/agent/replay_control.py`
- [`harness/collaborators/thinking-manager.md`](harness/collaborators/thinking-manager.md) — **ThinkingManager** — **File:** `brain/agent/thinking.py`
- [`harness/collaborators/tool-executor.md`](harness/collaborators/tool-executor.md) — **BoundedToolExecutor** — **File:** `brain/agent/tool_executor_v2.py`
- [`harness/collaborators/tool-outcomes.md`](harness/collaborators/tool-outcomes.md) — **ToolOutcomes — Typed Outcome Union** — **File:** `brain/agent/tool_outcomes.py`
- [`harness/collaborators/tool-scheduler.md`](harness/collaborators/tool-scheduler.md) — **ToolScheduler** — **File:** `brain/agent/tool_scheduler.py`
- [`harness/collaborators/turn-budget.md`](harness/collaborators/turn-budget.md) — **TurnBudget & DeadlineToken** — **File:** `brain/agent/turn_budget.py`
- [`harness/collaborators/turn-finalizer.md`](harness/collaborators/turn-finalizer.md) — **TurnFinalizer** — **File:** `brain/agent/turn_finalizer.py`
- [`harness/collaborators/turn-preparer.md`](harness/collaborators/turn-preparer.md) — **TurnPreparer** — **File:** `brain/agent/turn_preparer.py`
- [`harness/collaborators/turn-state.md`](harness/collaborators/turn-state.md) — **TurnRuntimeState** — **File:** `brain/agent/turn_state.py`
- [`harness/data-flow.md`](harness/data-flow.md) — **Agent Harness — A Turn End-to-End** — This document traces every stage in `AgentHarness.run_turn()`, in execution order.
- [`harness/harness-api.md`](harness/harness-api.md) — **AgentHarness — API Reference** — **File:** `brain/agent/harness.py`
- [`harness/harness-comparison-and-improvement-plan.md`](harness/harness-comparison-and-improvement-plan.md) — **Agent Harness Comparison And Improvement Plan** — _Added 2026-04-22. This is an implementation-aligned comparison between SecondBrain and a reference harness pattern assembled from direct s…
- [`harness/index.md`](harness/index.md) — **Agent Harness — Technical Documentation** — The **Agent Harness** is SecondBrain's bounded chat-turn executor. It takes a user message, assembles context, runs a tool-calling loop aga…
- [`harness/overview.md`](harness/overview.md) — **Agent Harness — Overview & Architecture** — `AgentHarness` is a **thin façade**: it holds no mutable per-turn state after `__init__`. All per-turn data lives in a `TurnRuntimeState` o…
- [`harness/testing.md`](harness/testing.md) — **Agent Harness — Testing Guide** — ---

## `integrations/`

- [`integrations/apple-local-m365.md`](integrations/apple-local-m365.md) — **Local Apple Data Plane for Microsoft 365 / Exchange** — This integration lets SecondBrain read Microsoft 365 / Exchange email and calendar data locally on macOS without using Microsoft Graph, Ent…
- [`integrations/claude-code.md`](integrations/claude-code.md) — **Claude Code Integration** — This guide covers how SecondBrain integrates with Claude Code — turning your vault into a live context layer inside every coding session.
- [`integrations/music.md`](integrations/music.md) — **Local Music Integration** — SecondBrain includes a local-first music preference subsystem currently backing Spotify. It operates exclusively in the local runtime datab…
- [`integrations/outlook-mac.md`](integrations/outlook-mac.md) — **Outlook Ingestion on macOS** — This guide shows how to pull selected Microsoft Outlook messages into SecondBrain on a local Mac.

## `reference/`

- [`reference/builder-apis.md`](reference/builder-apis.md) — **Builder API Inventory** — This page records the supported builder-facing imports and commands for SecondBrain. Import from these package facades rather than from int…
- [`reference/cli.md`](reference/cli.md) — **SecondBrain CLI Guide** — This guide covers the main command families that are current in the live `sb` CLI.
- [`reference/patterns/async.md`](reference/patterns/async.md) — **Async Patterns** — All sync patterns have async equivalents that never block the event loop. The key concurrency primitive is **`run_concurrent()`** — runs N…
- [`reference/patterns/compose.md`](reference/patterns/compose.md) — **Pattern Composition** — Two primitives for building multi-step agentic pipelines out of simpler patterns.
- [`reference/patterns/hitl.md`](reference/patterns/hitl.md) — **Human-in-the-Loop Agent** — `HITLAgent` adds **approval gates** to the ReAct loop. Before every tool call, a `review_fn` is called with a `HITLStep` describing the pro…
- [`reference/patterns/index.md`](reference/patterns/index.md) — **Pattern API Reference** — This section groups the API-facing documentation for the public agent-pattern surfaces in `/opt/SecondBrain/brain/patterns/`.
- [`reference/patterns/memory.md`](reference/patterns/memory.md) — **Conversation Memory** — `ConversationMemory` gives any pattern a persistent, searchable short-term memory. Add past interactions, retrieve recent history, keyword-…
- [`reference/patterns/multi_agent.md`](reference/patterns/multi_agent.md) — **Multi-Agent Orchestrator** — `MultiAgentOrchestrator` fans out to multiple sub-agents in parallel using `ThreadPoolExecutor`, then synthesises their outputs.
- [`reference/patterns/plan_execute.md`](reference/patterns/plan_execute.md) — **Plan & Execute Agent** — The **Plan-and-Execute** pattern (Wang et al., 2023) separates planning from execution: 1. **Plan**: LLM generates a list of discrete steps…
- [`reference/patterns/prompts.md`](reference/patterns/prompts.md) — **Prompt Registry** — `brain.patterns.prompts` ships a versioned, centralized registry of all pattern prompts. Override any system prompt without touching patter…
- [`reference/patterns/rag.md`](reference/patterns/rag.md) — **RAG Agent** — `RAGAgent` (Lewis et al., 2020) retrieves relevant chunks before generating an answer, grounding the response in supplied documents rather…
- [`reference/patterns/react.md`](reference/patterns/react.md) — **ReAct Agent** — The **ReAct** pattern (Yao et al., 2022) interleaves reasoning (*Thought*) and acting (*Action*) steps. The agent iterates until it reaches…
- [`reference/patterns/reflexion.md`](reference/patterns/reflexion.md) — **Reflexion Agent** — **Reflexion** (Shinn et al., 2023) generates an answer, critiques it, then refines. The agent stops early if the critique finds no issues.
- [`reference/patterns/streaming.md`](reference/patterns/streaming.md) — **Streaming ReAct Agent** — `StreamingReActAgent` wraps the ReAct pattern with a generator interface. Instead of blocking until a final answer, it **yields `PatternEve…
- [`reference/patterns/testing.md`](reference/patterns/testing.md) — **Testing Agent Patterns** — `brain.patterns.testing` provides first-class utilities for writing deterministic, fast, zero-API-key tests against any pattern.
- [`reference/patterns/tools.md`](reference/patterns/tools.md) — **Tool Specs** — `ToolSpec` and the `@tool` decorator wrap plain Python functions with typed metadata — name, description, and a JSON-schema parameter defin…
- [`reference/patterns/tracing.md`](reference/patterns/tracing.md) — **Pattern Tracing** — `TracedPattern` wraps any `BasePattern` with OpenTelemetry spans so every run appears in your observability backend (Arize Phoenix, Jaeger,…
- [`reference/providers.md`](reference/providers.md) — **Providers API** — SecondBrain uses a shared provider interface so runtime surfaces can swap between local and cloud-backed models.
- [`reference/sdk-stability.md`](reference/sdk-stability.md) — **SDK Stability** — Current as of 2026-05-04.
- [`reference/skills.md`](reference/skills.md) — **Skills Reference** — _Auto-generated; do not hand-edit. Regenerate with `sb skills docs-write`._

## `releases/`

- [`releases/v0.3.0-draft.md`](releases/v0.3.0-draft.md) — **v0.3.0 Draft Release Notes** — SecondBrain is now a public local-first runtime for grounded retrieval, memory, governed execution, and offline-friendly agent patterns.

## `roadmap/`

- [`roadmap/v0.3.md`](roadmap/v0.3.md) — **v0.3 Roadmap** — A credible public release of the existing repo:

## `specs/`

- [`specs/agent-harness-frontend-contract.md`](specs/agent-harness-frontend-contract.md) — **Agent Harness Frontend Contract** — Added 2026-04-21. This document is the implementation-aligned source of truth for how agent runtime state reaches frontend clients.
- [`specs/context-pack.md`](specs/context-pack.md) — **Context Pack Spec** — A context pack is the bounded runtime context assembled for one question, task, or turn.
- [`specs/policy-and-approvals.md`](specs/policy-and-approvals.md) — **Policy And Approvals** — Open-source users need to understand when SecondBrain reads, writes, asks for approval, or reaches outside the machine.

## `user-guides/`

- [`user-guides/cognitive-briefs.md`](user-guides/cognitive-briefs.md) — **Cognitive briefs and capture pipeline** — End-to-end user guide for the **daily brief**, **weekly synthesis**, and the **Telegram + Readwise** capture adapters. Together they turn S…
- [`user-guides/knowledge-assimilation.md`](user-guides/knowledge-assimilation.md) — **Knowledge assimilation lifecycle** — SecondBrain can now track an idea as it moves from raw intake to reflected understanding to practiced knowledge.
- [`user-guides/memory-layer-integrations.md`](user-guides/memory-layer-integrations.md) — **Memory layer integration guide** — SecondBrain can serve as the durable memory and grounded retrieval layer for Claude Code, Cursor, Codex, ChatGPT, custom agents, and local…

## `visual/`

- [`visual/README.md`](visual/README.md) — **Visual Docs Index** — This folder contains Mermaid diagrams synced to the current runtime in `/opt/SecondBrain`.
- [`visual/example-flow.md`](visual/example-flow.md) — **Example End-to-End Flow (Refreshed 2026-04-25)** — User runs an interactive planning/research session, adjusts runtime behavior live, asks a grounded question, and then inspects the local st…
- [`visual/secondbrain-architecture.md`](visual/secondbrain-architecture.md) — **SecondBrain Visual Architecture (Refreshed 2026-04-25)** — This page visualizes the current implementation in `/opt/SecondBrain` as a local-first runtime with multiple operator surfaces, governed to…
