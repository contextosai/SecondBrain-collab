# SecondBrain Visual Architecture (Refreshed 2026-04-25)

This page visualizes the current implementation in `/opt/SecondBrain` as a
local-first runtime with multiple operator surfaces, governed tool execution,
durable background sessions, split SQLite state, and a browser/Mac operator UI.

## How To Read This Diagram Set

- Blue nodes: operator/runtime surfaces
- Purple nodes: shared runtime loops and kernel primitives
- Yellow nodes: governance, approval, and policy controls
- Green nodes: local persistence and artifacts
- Orange nodes: adapters, external bridges, and integration IO

---

## 1) Component Topology - Surfaces, Runtime Loops, Governance, And State

```mermaid
%%{init: {
  "theme": "base",
  "themeVariables": {
    "background": "#FFFDF7",
    "primaryColor": "#D8ECFF",
    "primaryBorderColor": "#0B5CAD",
    "primaryTextColor": "#0D2740",
    "lineColor": "#4A5968",
    "secondaryColor": "#FFE8CF",
    "tertiaryColor": "#E9F8EB"
  }
}}%%
flowchart LR
  USER["User / Operator"]

  subgraph SURFACES["Entry Surfaces"]
    CLI["sb CLI\nbrain/cli/__init__.py"]
    SERVE["sb serve FastAPI\nbrain/serve/app.py"]
    UI["React operator UI\nserve-ui/src"]
    MAC["Mac shell\nmac/SecondBrainMac"]
    SDK["SDK\nbrain/sdk"]
    CHANNELS["Gateway channels\nHTTP / Telegram / inbound"]
  end

  subgraph RUNTIME["Runtime Loops"]
    CHAT["Chat runtime\nbrain/chat\nbrain/serve/chat_runtime.py"]
    HARNESS["AgentHarness\nbounded chat turn"]
    AGENTIC["AgenticRuntime\nPlanner -> Executor -> Critic"]
    BG["Background sessions\nnative / claude / codex"]
    GWRUN["Gateway AgentRuntime\nchannel sessions"]
    WORKFLOW["Tasks + workflows\nbrain/tasks\nbrain/workflows"]
    DAEMON["Optional daemon\nsweeper / queue / harness refresh"]
  end

  subgraph CONTEXT["Context And Memory"]
    INGEST["Ingest + codebase sensors"]
    RET["Hybrid retrieval"]
    PACK["Context packs"]
    MEMORY["Memory subsystem"]
    KNOW["Knowledge, graph, ontology,\nentities, captures"]
  end

  subgraph GOV["Governance"]
    POLICY["Policies + approval modes"]
    APPROVALS["Approval records + requests"]
    KERNEL["Kernel\nRunContext / budgets / tooling"]
    TOOLS["Agent + kernel tool registries"]
  end

  subgraph EXT["Adapters And Capability Planes"]
    MCP["MCP"]
    INTS["Connectors + integrations"]
    BRIDGES["Claude/Codex bridges"]
    SKILLS["Skills + agent registry"]
    PROVIDERS["Provider registry/router"]
  end

  subgraph STATE["Local State"]
    DB[("Split SQLite\nruntime, memory, knowledge,\nwork, travel, antahkarana")]
    VEC["Vector stores\nstate/retrieval (LanceDB default)"]
    FS["Vault, artifacts,\nlogs, backups, static UI"]
  end

  subgraph QUALITY["Quality And Observability"]
    OBS["Observation envelopes\ntraces + session events"]
    QC["Quality / eval / simulation\nimprovement / autotune"]
  end

  USER --> CLI
  USER --> UI
  UI --> SERVE
  MAC --> SERVE
  SDK --> CHAT
  SDK --> AGENTIC
  CHANNELS --> GWRUN

  CLI --> CHAT
  CLI --> AGENTIC
  CLI --> WORKFLOW
  CLI --> BG
  CLI --> DAEMON
  SERVE --> CHAT
  SERVE --> BG
  SERVE --> WORKFLOW

  CHAT --> HARNESS
  BG --> HARNESS
  BG --> AGENTIC
  BG --> BRIDGES
  GWRUN --> POLICY
  HARNESS --> TOOLS
  AGENTIC --> KERNEL
  WORKFLOW --> KERNEL
  DAEMON --> BG

  HARNESS --> PACK
  PACK --> RET
  RET --> KNOW
  HARNESS --> MEMORY
  INGEST --> KNOW
  INGEST --> VEC

  TOOLS --> POLICY
  KERNEL --> POLICY
  POLICY --> APPROVALS
  TOOLS --> MCP
  TOOLS --> INTS
  TOOLS --> SKILLS
  HARNESS --> PROVIDERS
  AGENTIC --> PROVIDERS
  GWRUN --> PROVIDERS

  APPROVALS --> DB
  CHAT --> DB
  BG --> DB
  GWRUN --> DB
  WORKFLOW --> DB
  MEMORY --> DB
  KNOW --> DB
  INTS --> DB
  MCP --> DB
  OBS --> DB
  QC --> DB
  FS --> DB
  RET --> VEC

  HARNESS --> OBS
  AGENTIC --> OBS
  GWRUN --> OBS
  OBS --> QC

  classDef surface fill:#D8ECFF,stroke:#0B5CAD,color:#0D2740,stroke-width:2px;
  classDef runtime fill:#EDE7F6,stroke:#5E35B1,color:#1A0050,stroke-width:2px;
  classDef gov fill:#FFF6CC,stroke:#B88700,color:#4C3900,stroke-width:2px;
  classDef state fill:#E9F8EB,stroke:#1B7D3A,color:#104A24,stroke-width:2px;
  classDef adapter fill:#FFE8CF,stroke:#C45E00,color:#4A2A00,stroke-width:2px;

  class CLI,SERVE,UI,MAC,SDK,CHANNELS surface;
  class CHAT,HARNESS,AGENTIC,BG,GWRUN,WORKFLOW,DAEMON,INGEST,RET,PACK,MEMORY,KNOW,OBS,QC runtime;
  class POLICY,APPROVALS,KERNEL,TOOLS gov;
  class DB,VEC,FS state;
  class MCP,INTS,BRIDGES,SKILLS,PROVIDERS adapter;
```

---

## 2) Chat Turn Flow - CLI And Serve Chat

```mermaid
%%{init: {
  "theme": "base",
  "themeVariables": {
    "background": "#FFFDF7",
    "lineColor": "#4A5968"
  }
}}%%
flowchart TD
  U["User message"]
  U --> SURF{"Surface"}
  SURF --> REPL["CLI ChatRepl\nbrain/chat/repl.py"]
  SURF --> ROUTER["Serve chat router\nbrain/serve/routers/chat.py"]
  ROUTER --> SSE["QueueCallbacks + SSE\nbrain/serve/chat_runtime.py"]
  REPL --> STATE["ChatSessionState\nslash command config"]
  SSE --> STATE

  STATE --> PROMPT["PromptBuilder\nprofile, skills, instructions"]
  STATE --> CTX["Context assembly\nretrieval, context packs,\nmemory, Antahkarana"]
  PROMPT --> HARNESS["AgentHarness.run_turn"]
  CTX --> HARNESS

  HARNESS --> PREP["TurnPreparer + TurnBudget"]
  PREP --> LLM["Provider generate/tool-call loop"]
  LLM --> DECIDE{"Tool call?"}
  DECIDE -- "no" --> FINAL["TurnFinalizer\ncitations, memory, decisions"]
  DECIDE -- "yes" --> SCHED["ToolScheduler\nsafe waves"]
  SCHED --> POLICY{"Policy / approval gate"}
  POLICY -- "blocked or denied" --> OUTCOME["Typed ToolDenied outcome"]
  POLICY -- "allowed" --> EXEC["BoundedToolExecutor"]
  EXEC --> OUTCOME["ToolOutcome\nok, error, timeout, denied, artifact"]
  OUTCOME --> LLM
  FINAL --> STORE[("runtime.db\nchat_messages, tool_calls,\nsession_events, observations")]

  SSE --> CLIENT["serve-ui reducer\nserve-ui/src/lib/chat.ts"]
  CLIENT --> DRIFT["Startup stream-event drift check\nGET /stream-events"]
```

---

## 3) Durable Background Agent Sessions

```mermaid
%%{init: {
  "theme": "base",
  "themeVariables": {
    "background": "#FFFDF7",
    "lineColor": "#4A5968"
  }
}}%%
flowchart TD
  START["Start request\nCLI, serve UI, automation,\nor workflow"]
  START --> REQ["BackgroundSessionStartRequest\nengine, runner_kind, goal,\ncwd, model, approval mode"]
  REQ --> STORE[("BackgroundSessionStore\nruntime.db")]
  STORE --> ROW["background_agent_sessions\nqueued / running /\nawaiting_approval / terminal"]
  ROW --> SUP["BackgroundSessionSupervisor\nserve lifecycle"]
  ROW --> DAEMON["Daemon sweeper\norphan and stale session cleanup"]
  SUP --> WORKER["session worker\nheartbeat + attempts"]
  WORKER --> ENGINE{"Engine"}

  ENGINE -- "native/chat" --> CHAT["AgentHarness chat run"]
  ENGINE -- "native/agentic" --> AGENTIC["AgenticRuntime"]
  ENGINE -- "claude/codex bridge" --> BRIDGE["ExternalBridgeAdapter\nClaudeSessionAdapter\nCodexSessionAdapter"]

  CHAT --> APPROVAL{"Write-capable?"}
  AGENTIC --> APPROVAL
  BRIDGE --> APPROVAL
  APPROVAL -- "needs approval" --> APR["approval_requests\nstatus awaiting_approval"]
  APR --> WORKER
  APPROVAL -- "allowed" --> RUN["Execute and collect output"]
  RUN --> CKPT["background_agent_checkpoints\nsummary + resume_cursor"]
  RUN --> ART["background_agent_artifacts\nfinal output and files"]
  RUN --> EVENTS["session_events\nsession_state / checkpoint"]
  EVENTS --> WS["WebSocket/SSE surfaces\noperator UI updates"]
  CKPT --> STORE
  ART --> STORE
```

---

## 4) Operator UI And Local Daemon Surface

```mermaid
%%{init: {
  "theme": "base",
  "themeVariables": {
    "background": "#FFFDF7",
    "lineColor": "#4A5968"
  }
}}%%
flowchart LR
  BROWSER["Browser or Mac shell"] --> APP["React app\nserve-ui/src/App.tsx"]
  APP --> API["API client\nserve-ui/src/lib/api.ts"]
  APP --> WSCLIENT["WS client\nserve-ui/src/lib/ws-client.ts"]
  APP --> CHATUI["Chat stream reducer\nserve-ui/src/lib/chat.ts"]

  API --> FASTAPI["sb serve FastAPI\nbrain/serve/app.py"]
  WSCLIENT --> FASTAPI
  CHATUI --> FASTAPI

  FASTAPI --> ROUTERS["Routers\nchat, sessions, approvals,\nautomations, memory, quality,\nwork, runs, MCP, A2A, wiki"]
  FASTAPI --> SERVICES["ServeServices\nsettings, event_log,\ntrace_store, approval_policy,\nCLI schema"]
  FASTAPI --> RUNTIMES["Process runtimes\nworkflow automations,\nsession automations,\nbackground supervisor,\nWS hub"]

  ROUTERS --> DB[("Split SQLite state")]
  SERVICES --> DB
  RUNTIMES --> DB
  FASTAPI --> STATIC["Static UI mount\nbrain/serve/static"]
```

---

## 5) Persistence Map - Split SQLite Domains

```mermaid
%%{init: {
  "theme": "base",
  "themeVariables": {
    "background": "#FFFDF7",
    "lineColor": "#4A5968"
  }
}}%%
flowchart TB
  TOP["brain/db/topology.py\nTOPOLOGY_VERSION = 2"]

  TOP --> RUNTIME[("runtime.db")]
  TOP --> MEMORY[("memory.db")]
  TOP --> KNOWLEDGE[("knowledge.db")]
  TOP --> WORK[("work.db")]
  TOP --> TRAVEL[("travel.db")]
  TOP --> ANTAH[("antahkarana.db")]

  RUNTIME --- RT["chat sessions/messages, tool calls,\nevents, approvals, gateway queues,\nintegrations, A2A, observations,\nbackground sessions, artifacts,\nsubagent runs"]
  MEMORY --- MEM["working memory, episodes,\nlong-term memories, memory links,\nreview queue, institutional memory,\nlifecycle state"]
  KNOWLEDGE --- KNOW["raw/promoted artifacts, facts,\nevidence, graph/entity data,\ncontext items, captures,\ningest sources, people identity,\ndecision catalog"]
  WORK --- WK["tasks, workflows, task workspaces,\nprojects, commitments, actions,\nquality/eval/autotune/improvement,\nagent and skill registry governance"]
  TRAVEL --- TV["travel goals, events,\npreferences, plans,\nloyalty programs"]
  ANTAH --- AH["Antahkarana cognitive state\nchitta, manas, ahamkara,\nkarma, sankalpa, sabha"]

  TOP --> LEGACY["Legacy migration chain\n001_initial_schema.sql\nthrough 048_chat_turn_journal.sql"]
  TOP --> SPLIT["Split domain migrations\nruntime 001-010\nmemory 001-004\nknowledge 001-003\nwork 001-007\ntravel 001"]
  TOP --> SIDE["Filesystem state\nvault, retrieval (LanceDB), artifacts,\nlogs, backups, built UI"]
```

---

## 6) Capability And Extension Planes

```mermaid
%%{init: {
  "theme": "base",
  "themeVariables": {
    "background": "#FFFDF7",
    "lineColor": "#4A5968"
  }
}}%%
flowchart LR
  PROFILE["Agent profile\nsettings.agents.profiles"] --> TOOLREG["AgentToolRegistry"]
  TOOLSETS["Toolsets\nbrain/agent/toolsets"] --> TOOLREG
  KTOOLS["Kernel tools\nbrain/kernel/tools\nbrain/kernel/tooling"] --> TOOLREG
  SKILLS["Skills\nbrain/skills discovery,\nregistry, router, runtime"] --> TOOLREG
  MCP["MCP\nbrain/mcp\nbrain/adapters/mcp"] --> TOOLREG
  INTS["Integrations + connectors\nbrain/integrations\nbrain/connectors"] --> TOOLREG
  PROVIDERS["Providers\nbrain/providers"] --> HARNESS["AgentHarness\nAgenticRuntime\nGateway runtime"]
  TOOLREG --> HARNESS

  CLI_SCHEMA["CLI schema\nsb ui-schema\nbrain/ui_schema/cli_schema.json"] --> UI["Operator UI\ncommand palette / runner"]
  WORKFLOWS["Workflows\nbrain/workflows\nops/workflows"] --> ORCH["Tasks + orchestrator"]
  PATTERNS["Agent patterns\nbrain/patterns"] --> BUILDERS["Builder-facing APIs"]
  BRIDGES["Claude/Codex bridge sessions\nbrain/superpowers\nbackground_sessions/bridges.py"] --> BGS["Background sessions"]
```

---

## 7) Optional Local Daemon

```mermaid
%%{init: {
  "theme": "base",
  "themeVariables": {
    "background": "#FFFDF7",
    "lineColor": "#4A5968"
  }
}}%%
flowchart TD
  CLI["sb daemon start/restart/status/tick/stop"] --> SERVICE["brain/daemon/service.py"]
  SERVICE --> SUP["Supervisor\npoll loop + signal handling"]
  SUP --> HEART["Heartbeat\npid + daemon.heartbeat"]
  SUP --> SWEEP["SweeperWorker\nbackground session cleanup"]
  SUP --> QUEUE["TaskQueueWorker\nLocalTaskQueue"]
  SUP --> REFRESH["HarnessRefreshWorker\nprobe installed bridge CLIs"]
  QUEUE --> TASKDB[("daemon_tasks.db")]
  SWEEP --> RUNTIME[("runtime.db\nbackground_agent_sessions")]
  REFRESH --> STATE["harness cache / diagnostics"]
```

---

## Source Cross-Check

- CLI command composition: `/opt/SecondBrain/brain/cli/__init__.py`
- FastAPI app assembly: `/opt/SecondBrain/brain/serve/app.py`
- Serve service wiring: `/opt/SecondBrain/brain/serve/services.py`
- React operator shell: `/opt/SecondBrain/serve-ui/src/App.tsx`
- Chat REPL: `/opt/SecondBrain/brain/chat/repl.py`
- Serve chat runtime and stream event contract: `/opt/SecondBrain/brain/serve/chat_runtime.py`
- UI stream reducer: `/opt/SecondBrain/serve-ui/src/lib/chat.ts`
- Agent harness: `/opt/SecondBrain/brain/agent/harness.py`
- Agent harness collaborators: `/opt/SecondBrain/brain/agent/turn_preparer.py`, `turn_state.py`, `turn_budget.py`, `tool_scheduler.py`, `tool_executor_v2.py`, `turn_finalizer.py`
- Agentic runtime: `/opt/SecondBrain/brain/agent/agentic.py`
- Background sessions: `/opt/SecondBrain/brain/background_sessions/`
- Gateway runtime: `/opt/SecondBrain/brain/agent_runtime/runner.py`
- Optional daemon: `/opt/SecondBrain/brain/daemon/`
- Runtime service factory: `/opt/SecondBrain/brain/runtime/service_factory.py`
- State database topology: `/opt/SecondBrain/brain/db/topology.py`
- Current migration sets: `/opt/SecondBrain/brain/db/migrations/` and split domain folders under it
- MCP and adapters: `/opt/SecondBrain/brain/mcp/`, `/opt/SecondBrain/brain/adapters/mcp/`
- Integrations/connectors: `/opt/SecondBrain/brain/integrations/`, `/opt/SecondBrain/brain/connectors/`
- Quality/eval/autotune: `/opt/SecondBrain/brain/quality/`, `/opt/SecondBrain/brain/eval/`, `/opt/SecondBrain/brain/evals/`, `/opt/SecondBrain/brain/autotune/`
