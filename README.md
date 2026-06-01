# SecondBrain

[![CI](https://github.com/contextosai/SecondBrain-collab/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/contextosai/SecondBrain-collab/actions/workflows/ci.yml?query=branch%3Amain)
[![Docs](https://github.com/contextosai/SecondBrain-collab/actions/workflows/docs.yml/badge.svg?branch=main)](https://github.com/contextosai/SecondBrain-collab/actions/workflows/docs.yml?query=branch%3Amain)
[![PyPI](https://img.shields.io/pypi/v/secondbrain-os.svg)](https://pypi.org/project/secondbrain-os/)
[![Python](https://img.shields.io/pypi/pyversions/secondbrain-os.svg)](https://pypi.org/project/secondbrain-os/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Code style: ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)
[![Code of Conduct](https://img.shields.io/badge/code%20of%20conduct-contributor%20covenant-5e60ce.svg)](CODE_OF_CONDUCT.md)
[![GitHub issues](https://img.shields.io/github/issues/contextosai/SecondBrain-collab.svg)](https://github.com/contextosai/SecondBrain-collab/issues)
[![GitHub stars](https://img.shields.io/github/stars/contextosai/SecondBrain-collab.svg?style=social)](https://github.com/contextosai/SecondBrain-collab/stargazers)

SecondBrain is a local-first agent operating system for grounded work: cognition, memory, governed tools, durable sessions, workflows, quality loops, and bounded self-improvement in one inspectable runtime.

The ambition is simple: build the best local-first agent system a builder can run, inspect, extend, and trust. This repository is open source end to end. Some surfaces are more mature than others, but the runtime, docs, examples, fixtures, and quality loops are all here.

![SecondBrain architecture infographic](media/secondbrain-infographic.png)

The image above is the compact architecture view. The detailed v2 visual below
is the market-facing story: the problem SecondBrain solves, the trust loop it
creates, the Memory API adoption wedge, the governed runtime underneath it, and
the proof points that make the claim auditable.

![SecondBrain detailed trust-loop infographic](media/secondbrain-infographic-detailed-v2.png)

Read it left to right:

1. **Problem** - agents forget context, answers lack provenance, actions can be
   unsafe, and sessions are hard to replay.
2. **Trust loop** - SecondBrain helps agents remember, cite, decide, act, trace,
   evaluate, and improve in one closed loop.
3. **Adoption wedge** - start with Memory API v1 for ingest, recall, context
   packs, grounded answers, decisions, open loops, and audit logs.
4. **Trusted runtime** - hybrid retrieval, governed action, durable sessions,
   review-first workforces, streaming visibility, and quality gates work
   together instead of living as disconnected tools.
5. **Proof** - published scorecards and replayable tests keep the sales claim
   tied to evidence: memory with receipts, governed action, durable sessions,
   and quality gates.

## Memory API v1 — AI you can audit. Memory that improves itself.

SecondBrain ships a **Memory API** that other agents (Claude Code, Cursor,
Codex, ChatGPT, custom) plug into via HTTP and MCP. Every response carries
a `Citation` envelope (`chunk_hash`, `source_path`, `anchor`, `text_span`,
`score`, `retrieved_at`) so callers can audit every claim back to the
chunk that produced it.

It is not a static index. The Antahkarana cognitive stack
(Chitta synthesis, Manas predictive context, Viveka quality gate, Karma
outcome ledger) and Autotune's prompt-mutation loop are wired into the
serving path itself. Every layer's contribution is published as a
counter and as a JSON envelope at `GET /v1/cognitive/uplift` — so the
self-improvement claim is auditable, not marketing. If a layer doesn't
fire, its counter stays at zero and you'll see it.

- **Public `/v1/` HTTP routes** — see [`docs/MEMORY_API.md`](docs/MEMORY_API.md) and the OpenAPI contract at [`contracts/memory_api_v1.yaml`](contracts/memory_api_v1.yaml)
- **MCP tools** with named parity for the same surface, including the knowledge assimilation lifecycle
- **Citation density gate** on grounded answers — refuses thin-evidence answers by default
- **Cognitive uplift, observable** — `GET /v1/cognitive/uplift` and `secondbrain_*_total` Prometheus counters expose what each layer (Chitta, Manas, Viveka, Karma, Autotune) contributed; the "Cognitive uplift" section of [`docs/QUALITY.md`](docs/QUALITY.md) explains how to read them
- **Published quality scorecard** — [`docs/QUALITY.md`](docs/QUALITY.md)
  - Synthetic seed: `nDCG@10 = 0.94`, `MRR = 0.94`, `recall@10 = 1.00`
  - Dogfood (SB on SB): **2.1× better recall and 3.5× better precision than grep**
- **One-command run** — `make quickstart-docker` brings up `sb serve` with the Memory API live at `http://localhost:8765/v1/`
- **Multi-tenancy** behind `SB_MULTI_TENANT=1` — per-workspace token, vault, state; design at [`docs/multi_tenancy_design.md`](docs/multi_tenancy_design.md)

```bash
eval "$(uv run sb serve-token env)"
curl -H "Authorization: Bearer ${SB_SERVE_TOKEN}" \
     -H "Content-Type: application/json" \
     -d '{"query":"migration plan","top_k":5}' \
     http://localhost:8765/v1/memory/recall
```

Every memory-bearing response from the Memory API is end-to-end verified by
[`tests/test_memory_api_v1_e2e.py`](tests/test_memory_api_v1_e2e.py) — a
single round-trip test that exercises the core routes in sequence and asserts
the Citation envelope invariant on every memory-bearing response.

## The Short Version

- Local-first runtime: state, traces, memory, knowledge, approvals, and artifacts live on your machine.
- More than chat or RAG: SecondBrain combines grounded retrieval, persistent memory, policy-aware tools, workflows, background sessions, and eval-driven improvement.
- Cognitive layer: Antahkarana adds attention, identity, goals, judgment, reflection, and pressure signals around agent turns.
- Promotion-aware knowledge: raw capture becomes promoted knowledge, then compiled context for the current task.
- Memory with governance: working, episodic, and long-term memory flows through review, distillation, contradiction checks, and maintenance.
- Governed action: read-only, local write, network, delegated, and destructive work go through different policy and approval paths.
- Continuous improvement: traces, evals, replay cases, conversation improvement, and autotune feed a quality control plane.
- Builder surfaces: `sb`, `brain.sdk`, `brain.patterns`, MCP, A2A, workflows, custom tools, and provider routing are designed to be extended.

## Why SecondBrain Exists

Most AI tooling gives you one useful slice: chat, search, orchestration, tools, evals, or memory. Real agentic work needs those pieces to behave as one system.

SecondBrain is built around a fuller loop:

1. sense local files, notes, projects, channels, and runtime events
2. promote useful facts, decisions, evidence, and memories
3. compile bounded context for the current turn or task
4. reason through a chat, agentic, workflow, gateway, or background loop
5. execute tools under explicit policy and approval modes
6. persist traces, outcomes, artifacts, and proposed memory updates
7. turn failures into replay cases, eval pressure, and bounded improvement work

That makes SecondBrain a local agent platform with a Memory API on top,
not just another assistant shell.

## Agent OS Stack

```mermaid
flowchart TD
  USER["Builder / operator / automation"]

  subgraph SURFACES["Entry surfaces"]
    CLI["sb CLI"]
    UI["serve UI / Mac shell"]
    SDK["brain.sdk"]
    GATEWAY["Gateway / channels"]
  end

  subgraph COGNITION["Cognitive layer"]
    AK["Antahkarana\nattention, goals, judgment,\nreflection, pressure"]
  end

  subgraph RUNTIME["Runtime loops"]
    CHAT["Chat harness\nstreaming, tools, citations"]
    AGENTIC["AgenticRuntime\nPlanner -> Executor -> Critic"]
    BG["Durable background sessions\nnative / Claude / Codex"]
    WF["Workflows and routines"]
    GW["Gateway agent runtime"]
  end

  subgraph CONTEXT["Context, memory, knowledge"]
    INGEST["Capture / ingest"]
    PROMOTE["Promoted knowledge"]
    PACK["Context packs"]
    MEMORY["Working / episodic / long-term memory"]
    RETRIEVE["Hybrid retrieval"]
  end

  subgraph GOVERNANCE["Governance and tools"]
    POLICY["Policies and approvals"]
    KERNEL["Kernel tooling and budgets"]
    TOOLS["Local tools / MCP / A2A / integrations"]
  end

  subgraph STATE["Local state"]
    DB[("Split SQLite\nruntime, memory, knowledge,\nwork, travel, antahkarana")]
    ART["Vault, vectors, logs,\ncheckpoints, artifacts"]
  end

  subgraph QUALITY["Quality and improvement"]
    OBS["Traces and observations"]
    EVAL["Evals, replay cases,\nquality gates"]
    AUTO["Autotune and improvement"]
  end

  USER --> CLI
  USER --> UI
  USER --> SDK
  USER --> GATEWAY
  CLI --> AK
  UI --> AK
  SDK --> AK
  GATEWAY --> AK
  AK --> CHAT
  AK --> AGENTIC
  AK --> BG
  AK --> WF
  AK --> GW
  CHAT --> PACK
  AGENTIC --> PACK
  BG --> PACK
  WF --> PACK
  GW --> PACK
  INGEST --> PROMOTE
  PROMOTE --> RETRIEVE
  RETRIEVE --> PACK
  MEMORY --> PACK
  CHAT --> POLICY
  AGENTIC --> POLICY
  BG --> POLICY
  WF --> POLICY
  GW --> POLICY
  POLICY --> KERNEL
  KERNEL --> TOOLS
  TOOLS --> STATE
  PACK --> STATE
  MEMORY --> STATE
  STATE --> OBS
  OBS --> EVAL
  EVAL --> AUTO
  AUTO --> PROMOTE
```

## What Makes It Different

- Antahkarana cognitive stack: chat and agent flows can pass through structured attention, goals, identity, judgment, guardrails, memory, witness-style audit, and functional-state monitoring before or around tool execution. The docs frame it as a Vedic-inspired engineering model, with clear boundaries between traditional Antahkaran faculties and modern runtime responsibilities. See [docs/components/antahkarana/stack.md](docs/components/antahkarana/stack.md).
- Promotion-aware knowledge flow: `sb capture`, `sb ingest`, and `sb ingest-pipeline` move material from raw capture to promoted knowledge to compiled runtime context.
- Memory distillation: SecondBrain separates working memory, episodic event streams, and curated long-term memory. Sleep-time sessions can synthesize proposed durable memories into a review queue instead of writing them silently.
- Governed execution: tool calls are classified by side effect level, mediated through policy and approval records, and persisted for later inspection.
- Durable agent work: chat sessions, background sessions, checkpoints, branch/resume metadata, artifacts, and approval waits are stored locally so long-running work can be inspected and recovered.
- Quality pressure: traces, runtime observations, eval suites, grounded trajectories, replay cases, conversation improvement reports, and autotune runs feed one quality control plane.

## Agentic Capabilities

- Grounded chat: `sb chat` supports retrieval, citations, governed tools, streaming, reflection, resumable sessions, health gates, provider routing, project workspaces, and optional Antahkarana processing.
- Agentic tasks: `AgenticRuntime` runs goal-directed Planner -> Executor -> Critic loops over kernel tools and persisted traces.
- Background sessions: durable native, Claude, and Codex-backed sessions can run with heartbeats, checkpoints, artifacts, approval pauses, retries, and branch metadata.
- Workflows and routines: `sb workflow` runs repeatable local specs, schedules tasks, and supports recurring workflow automations.
- MCP capability plane: SecondBrain discovers, scores, governs, and invokes MCP tools, resources, prompts, and local context endpoints.
- A2A capability plane: local agent queues are projected into A2A-style messages, tasks, artifacts, cards, HTTP routes, streaming, and replayable task events.
- Public pattern library: `brain.patterns` includes ReAct, Plan-and-Execute, Reflexion, RAG, HITL, Multi-Agent orchestration, streaming, async helpers, tracing, prompts, tools, and deterministic testing utilities.
- Domain agents: grounded reasoning, Data Agent, meetings, marketing, travel, Antahkarana, and other domain surfaces reuse the same context, memory, policy, and persistence layers.

## Autotune And Continuous Improvement

SecondBrain autotune is constrained optimization, not unrestricted self-editing.

Autotune improves declared lanes such as prompt behavior or retrieval behavior while keeping mutation scope explicit. Lane specs define the mutable files, evaluators, benchmark packs, and acceptance rules. Each candidate keeps its run record, diff, metrics, and cognitive trace.

Current autotune work is Antahkarana-supervised and self-directing:

- `Prana`, `Manas`, `Buddhi`, and `Viveka` gate budget, priority, attempt framing, and mutation safety before changes are applied.
- deterministic evaluators and ensemble acceptance decide whether a candidate is kept.
- promotion gates block unsafe promotion when baselines are missing, smoke evidence failed, lanes are paused, or judge agreement is insufficient.
- accepted candidates are preserved as candidate branches, not auto-merged.
- meta-learning computes promotion rates by lane and mutation strategy, then stores useful strategy priors as Chitta procedural memory.
- self-improvement scans regrets, run history, grounded trajectories, and stalled goals to seed ranked improvement targets.

Useful commands:

```bash
sb autotune list
sb autotune validate repl_prompt
sb autotune bench repl_prompt
sb autotune run repl_prompt --pack smoke
sb autotune report repl_prompt --last 5
sb autotune self-diagnose
sb autotune improve --dry-run
sb quality summary
sb quality gate --surface all
```

See [brain/autotune/README.md](brain/autotune/README.md) and [docs/guides/quality-control-plane.md](docs/guides/quality-control-plane.md).

## Quickstart

The fastest first run is the repo-local quickstart. It keeps config, state, and a mutable demo-vault copy inside this checkout. The copy is seeded from synthetic `demo_vault/` fixtures and does not require an LLM provider key for the first successful answer.

You need Python 3.12 or 3.13. SecondBrain pins this range because some
ML/observability deps (protobuf, opentelemetry-proto) don't yet ship 3.14
wheels under their constraint ranges. If your default `python3` is outside
the supported range, point the Makefile at a newer interpreter:

```bash
make quickstart PYTHON_BIN=/path/to/python3.12
```

```bash
git clone https://github.com/contextosai/SecondBrain-collab.git
cd SecondBrain-collab

make quickstart
```

What that does:

- creates `.venv/`
- installs the package in editable mode
- writes portable config under `.secondbrain/config/`
- uses repo-local state under `.secondbrain/state/`
- points the vault at `.secondbrain/demo_vault`, seeded from `demo_vault/`
- ingests the demo vault, builds the offline context index, and asks a citation-first question with `--no-synthesize`
- runs the offline ReAct pattern example

If you prefer to see each step:

```bash
make setup
make doctor-local
make demo-knowledge
python examples/patterns/01_react_agent.py
```

You should see `sb doctor` report a usable repo-local workspace, `sb context index` report indexed context rows, and `sb ask --no-synthesize` return relevant demo-vault citations instead of trying to call a provider.

## First Commands

After `make setup`, activate the virtualenv when you want to run `sb` directly:

```bash
source .venv/bin/activate

export SB_CONFIG=$PWD/.secondbrain/config/config.yaml
export SB_STATE_DIR=$PWD/.secondbrain/state
export SB_VAULT_DIR=$PWD/.secondbrain/demo_vault

sb --help
sb doctor
sb ingest "$SB_VAULT_DIR/00_inbox/orion-launch-notes.md"
sb ingest "$SB_VAULT_DIR/03_decisions/2026-04-18-release-scope.md"
sb ingest "$SB_VAULT_DIR/04_meetings/2026-04-19-product-sync.md"
sb context index
sb ask "What are the main active priorities for the Orion release?" --no-synthesize
```

Use `sb onboard` when you are ready to configure your own vault and normal operator defaults:

```bash
mkdir -p vault
sb onboard --vault "$PWD/vault" --approval-mode safe --skip-knowledge --skip-index
sb home
```

Add documents to `vault/`, then run:

```bash
sb ingest vault/
sb context index
sb ask "What changed this week?" --no-synthesize
```

Provider-backed synthesis is optional. Once you configure provider keys, remove `--no-synthesize` or pass `--provider` / `--model`.

## Core Workflows

### Personal Knowledge

- ingest the synthetic `demo_vault/`
- build the offline context index
- ask grounded questions with citations before enabling provider synthesis

See [docs/demos/personal-knowledge.md](docs/demos/personal-knowledge.md).

### Builder Workflow

- run offline agent-pattern examples
- add a custom tool with the public `brain.patterns.tools.tool` decorator
- inspect public library surfaces for `brain.sdk` and `brain.patterns`

See [docs/demos/developer-workflow.md](docs/demos/developer-workflow.md) and [examples/custom_tool](examples/custom_tool/README.md).

### Operator Workflow

- run `sb chat` with project context, memory, tools, streaming, and approvals
- start durable background sessions for longer work
- use `sb workflow` and routines for repeatable local operations
- inspect quality, memory, context packs, and approvals through CLI or `sb serve`

See [docs/guides/chat.md](docs/guides/chat.md), [docs/guides/workflows.md](docs/guides/workflows.md), and [docs/guides/automations-routines.md](docs/guides/automations-routines.md).

### Fixture Gallery

- seed realistic synthetic work data across release ops, incidents, meetings, support, marketing, analytics, governance, and personal planning
- evaluate SecondBrain by data shape, operator role, runtime surface, and side-effect level

See [examples/README.md](examples/README.md) and [examples/use-cases](examples/use-cases/README.md).

## Architecture Reading Path

Start here when you want the system model rather than one command:

- [docs/getting-started/index.md](docs/getting-started/index.md) for the new-user path
- [docs/components/architecture.md](docs/components/architecture.md) for the implementation-aligned architecture
- [docs/architecture/runtime-overview.md](docs/architecture/runtime-overview.md) for request flow through the runtime
- [docs/visual/secondbrain-architecture.md](docs/visual/secondbrain-architecture.md) for larger Mermaid diagrams
- [docs/components/antahkarana/overview.md](docs/components/antahkarana/overview.md) for the cognitive loop
- [docs/components/antahkarana/stack.md](docs/components/antahkarana/stack.md) for the Antahkarana runtime responsibility map, visuals, boundaries, and implementation references
- [docs/guides/ingest-and-context.md](docs/guides/ingest-and-context.md) for capture, promotion, and context compilation
- [docs/guides/memory.md](docs/guides/memory.md) for working, episodic, durable, and review-backed memory
- [docs/guides/quality-control-plane.md](docs/guides/quality-control-plane.md) for traces, evals, replay cases, gates, and autotune
- [brain/autotune/README.md](brain/autotune/README.md) for bounded optimization and self-improvement
- [docs/guides/chat.md](docs/guides/chat.md) for interactive agent sessions
- [docs/guides/workflows.md](docs/guides/workflows.md) for repeatable local workflows
- [docs/components/mcp/overview.md](docs/components/mcp/overview.md) for governed MCP capabilities
- [docs/components/a2a.md](docs/components/a2a.md) for local A2A-shaped agent messaging

## Extending SecondBrain

The cleanest extension points today are:

- `brain.patterns` for offline-safe agent patterns and deterministic tests
- custom tools built with `brain.patterns.tools.tool`
- workflow specs and registries under `sb workflow`
- MCP servers and local context resources
- A2A agent cards and local registered-agent execution
- provider/model configuration and routing
- SDK integrations through `brain.sdk`
- domain agents that reuse context, memory, policy, and persistence instead of creating a parallel stack

Start with [docs/builders/add-a-tool.md](docs/builders/add-a-tool.md), [docs/builders/evals.md](docs/builders/evals.md), and [docs/reference/builder-apis.md](docs/reference/builder-apis.md).

## Safety And Governance

SecondBrain is local-first, but local-first does not mean unbounded. Safety comes from explicit boundaries:

- state is local and inspectable
- optional integrations are opt-in
- provider-backed features only use providers you configure
- read-only, local-write, network, delegated, and destructive tool classes do not share one permission path
- approvals are persisted and can pause live chat, gateway work, and background sessions
- MCP stdio launches are command-validated and consent-gated
- memory writes can go through review, provenance, contradiction checks, confidence, decay, and pinning
- autotune mutates only declared lanes and keeps accepted candidates behind reviewable branches and promotion gates

See [SECURITY.md](SECURITY.md) and [docs/specs/policy-and-approvals.md](docs/specs/policy-and-approvals.md).

## Support Levels

Everything in the repo is open source. Current support levels are intentionally explicit:

- Core supported path: setup, doctor, ingest, context, ask, chat basics, `brain.sdk`, `brain.patterns`, docs, examples, contracts, and repo-local demos.
- Advanced shipped systems: Antahkarana, autotune, quality control, grounded reasoning, gateway, background sessions, workflows, MCP, A2A, travel, marketing, and other domain agents.
- Integration-heavy surfaces: Apple, Outlook, Slack, Gmail, n8n, Dify, Mac app, optional browser and sandbox flows, and live external connector paths.

The repo already contains substantially more than a minimal early release. The goal is to make the whole system understandable, runnable, and reviewable while hardening the most valuable paths first.

See [docs/roadmap/v0.3.md](docs/roadmap/v0.3.md) and [docs/releases/v0.3.0-draft.md](docs/releases/v0.3.0-draft.md).

## Contributing

Start with:

- [CONTRIBUTING.md](CONTRIBUTING.md)
- [docs/contributor/quickstart.md](docs/contributor/quickstart.md)
- [docs/README.md](docs/README.md)

For docs navigation, read [docs/INDEX.md](docs/INDEX.md) before diving into the docs tree.
