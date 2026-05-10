# SecondBrain - Brain Module

Local-first agentic knowledge management with semantic search, context packs, and multi-agent capabilities.

## Quick Start

```bash
# Activate the virtual environment
source .venv/bin/activate

# Run guided setup
sb onboard

# Ingest your vault
sb ingest vault/

# Find open loops and TODOs
sb open-loops

# Ask questions with citations
sb ask "What are my current projects?"

# Generate a context pack
sb pack "Plan the API redesign"

# Start interactive chat with enhanced reasoning
sb chat --think-level medium

# Chat with provider failover and sub-agents
sb chat --failover --subagents
```

## CLI Commands

### Knowledge Management

| Command | Description |
|---------|-------------|
| `sb ingest <path>` | Ingest markdown/pdf/text (incremental by default) |
| `sb ingest <path> --force` | Force re-ingest all files |
| `sb ingest-repo <url-or-path>` | Clone a git repo and ingest its docs |
| `sb ingest-repo <url> --include "docs/**,*.md"` | Ingest only matching files from a repo |
| `sb ingest-repo /local/repo --branch main` | Ingest a specific branch from a local repo |
| `sb context index` | Build the optional offline context index on top of promoted knowledge |
| `sb ask "<question>"` | Answer grounded in vault with citations |
| `sb pack "<intent>"` | Output a JSON Context Pack compiled from promoted knowledge first |
| `sb export-pack "<intent>" --format json` | Export the compatibility Context Pack JSON view (`context_pack.v1_compat`) |
| `sb export-pack "<intent>" --format md` | Export the compatibility Context Pack Markdown view (`context_pack.v1_compat`) |
| `sb open-loops` | Scan vault for TODO/OPENLOOP markers |
| `sb decision-extract <file>` | Extract decisions and actions to vault |
| `sb decision-extract <file> --json-out <path>` | Also write structured JSON findings (open_count, recommendation, findings[]) |
| `sb agents build --auto -d "<desc>"` | LLM auto-build: description → full agent + prompts in one step |
| `sb agents build` | Interactive 9-stage wizard to create an agent |
| `sb agents build-adk "<objective>"` | Generate ADK multi-agent builder blueprint + scaffold bundle |

### Interactive Chat

| Command | Description |
|---------|-------------|
| `sb chat` | Start basic chat session |
| `sb chat --think-level <level>` | Set thinking depth: off/low/medium/high |
| `sb chat --reflect-every <n>` | Enable reflection every N turns |
| `sb chat --failover` | Enable provider failover chain |
| `sb chat --subagents` | Enable sub-agent spawning |
| `sb chat --permission-mode <mode>` | Chat tool mode: ask/plan/auto_edit/bypass |
| `sb chat --tool-set <name>` | Enable selected modular tool sets (repeatable) |
| `sb chat --skill-root <path>` | Load dynamic skill-tool aliases from skill roots |
| `sb chat --session <id>` | Continue existing session |
| `sb chat --export <path> --session <id>` | Export session to JSONL |
| `sb chat --import <path>` | Import JSONL session |

### Graph & Tasks

| Command | Description |
|---------|-------------|
| `sb graph build` | Build context graph from vault |
| `sb graph query "<query>"` | Query graph nodes |
| `sb graph show <node-id>` | Show node with neighbors |
| `sb decisions extract <file>` | Extract decisions to catalog |
| `sb decisions list` | List decision catalog |
| `sb tasks plan "<goal>"` | Plan a deterministic task graph |
| `sb tasks approve <graph-id>` | Approve a planned task graph artifact |
| `sb tasks run <graph-id> --approve-plan` | Approve + execute in one command |
| `sb tasks status <graph-id>` | Show task graph + plan artifact status |
| `sb registry list/show/set/promote/diff` | Manage layered registry snapshots (`agent_profiles`, `task_templates`, etc.) |
| `sb plan "<goal>"` | Shortcut for `sb tasks plan` |
| `sb run <graph-id>` | Execute a planned task graph; `sb run <pattern> "<task>"` still runs agent patterns |
| `sb approve <graph-id>` | Shortcut for `sb tasks approve` |
| `sb status <graph-id>` | Shortcut for `sb tasks status` |
| `sb permissions` | Show effective permission mode, rules, and blocked terms |
| `sb tools --permission-mode ask --web auto` | Show chat tool availability/status |
| `sb tools --tool-set code --tool-set git` | Show tool availability for selected sets |
| `sb tools --skill-root ./skills --json` | Show loaded dynamic skill-tool aliases |
| `sb tool-sets --json` | List available tool sets and profile defaults |
| `sb models --provider openai --json` | List provider model catalog (API-backed where available) |
| `sb skills list --path ./skills --json` | Discover local skill packs |
| `sb sessions list --json` | List recent chat sessions |
| `sb sessions show <id> --json` | Inspect one session's messages and tool calls |
| `sb permissions --check ingest --args-json '{"path":"vault"}'` | Evaluate a capability decision |
| `sb diff` | Show git diff for current repository |

### Research & Intelligence

| Command | Description |
|---------|-------------|
| `sb research brief --daily` | Generate daily "What Matters" brief from configured sources |
| `sb research brief --sources "url,dir"` | Brief from custom sources |
| `sb research brief --charter agents` | Filter by charter topic (repeatable) |
| `sb research brief --json` | Output brief as JSON |
| `sb research prototype <url-or-file>` | Analyze paper/blog for prototype plan |
| `sb research prototype <path> --scaffold` | Generate starter spike directory |
| `sb research prototype <url> --name slug` | Specify custom slug name |
| `sb brain dream --lookback-days 30` | Run cross-session synthesis and propose insights |
| `sb brain insights --status active` | List persisted intelligence insights |
| `sb brain insights --query "<text>"` | Search query-relevant insights via FTS ranking |
| `sb brain feedback "<context>" "<correction>" --type correction` | Record corrective feedback for meta-cognition |
| `sb brain evolve` | Derive strategy adjustments from unapplied feedback |

### Gateway

| Command | Description |
|---------|-------------|
| `sb gateway init` | Initialize gateway runtime tables |
| `sb gateway run` | Start persistent gateway session |
| `sb gateway doctor` | Diagnose gateway health |
| `sb gateway outbound` | Manage outbound message queue |
| `sb gateway identity` | Manage semantic identities |
| `sb gateway approvals` | Manage approval gates and requests |

### Memory

| Command | Description |
|---------|-------------|
| `sb memory list/search/show` | Inspect long-term memories |
| `sb memory add/edit/delete` | Manage memory entries |
| `sb memory maintenance/synthesize/decay/dedup` | Run memory hygiene workflows |
| `sb memory export/import` | Snapshot and merge memory data |

### Utilities

| Command | Description |
|---------|-------------|
| `sb doctor` | Validate dependencies/state and apply required DB migrations/repairs |
| `sb eval` | Run regression suite and generate report |
| `sb diff` | Show repository diff (supports `--staged`, `--name-only`) |

## Module Structure

```
brain/
├── cli.py                 # CLI entry point (Typer)
├── config.py              # Pydantic settings management
├── errors.py              # Structured error types
│
├── agent/                 # Agent system
│   ├── harness.py         # Bounded tool-calling runtime
│   ├── tools.py           # Tool registry (7 tools)
│   ├── thinking.py        # Thinking levels & reflection
│   ├── callbacks.py       # Streaming callbacks
│   ├── subagent.py        # Sub-agent spawning
│   ├── lanes.py           # Lane-based concurrency
│   └── retry.py           # Exponential backoff
│
├── chat/                  # Chat system
│   ├── repl.py            # Interactive REPL
│   └── session_store.py   # Session persistence & JSONL I/O
│
├── context/               # Context management
│   └── compaction.py      # Token budget compaction
│
├── providers/             # LLM providers
│   ├── __init__.py        # ProviderChain + provider registry
│   ├── base.py            # LLMProvider protocol
│   ├── openai_responses.py # OpenAI implementation
│   ├── gemini_rest.py     # Gemini provider (REST + tool calling)
│   └── anthropic_messages.py # Anthropic provider (Messages API)
│
├── state/                 # State layer
│   ├── db.py              # WAL-enabled SQLite connections
│   ├── event_log.py       # Append-only event logging
│   ├── vector_store.py    # Chroma vector storage
│   ├── file_hashes.py     # Incremental ingest tracking
│   ├── migrator.py        # Database migration runner
│   ├── registry_store.py  # Registry snapshot persistence helpers
│   └── migrations/        # SQL migration files
│
├── registry/              # Layered registry loaders (repo/vault/db)
├── contracts/registry/    # Committed registry defaults
│
├── ingest/                # Document parsing + shared ingest service
├── research/              # Research workflows (daily brief, paper-to-prototype)
├── retrieve/              # Hybrid retrieval (vector + keyword)
├── context_packs/         # Context pack schema & builder
├── graph/                 # Context graph store
├── decisions/             # Decision catalog
├── tasks/                 # Task planning
├── orchestrator/          # Action gateway & runtime
├── a2a/                   # Agent-to-agent messaging bus
├── channels/              # Communication channels (HTTP, Telegram)
├── cli/                   # CLI command modules
├── code/                  # Code analysis
├── connectors/            # File and data connectors
├── gateway/               # Persistent gateway runtime
├── identity/              # Semantic identity tracking
├── memory/                # Long-term memory system
├── intelligence/          # Dreamer, insight store, and meta-cognition loop
├── obs/                   # Observability (logging, metrics, tracing)
├── ontology/              # Glossary and ontology registry
├── projects/              # Project management
├── prompts/               # Prompt templates
├── runtime/               # Runtime contracts
├── security/              # Security and consent
├── skills/                # Skill discovery
├── adapters/              # Capability adapters (incl. MCP)
├── policies/              # Guardrails and allowlists
├── web/                   # Web search (Google ADK)
├── workflows/             # Workflow engine, scheduler helpers, and runtime
└── eval/                  # Evaluation tools
```

## Database Tables

The SQLite state layer is split across domain databases under `~/.secondbrain/state/` by default:

- `runtime.db`: events, chat, approvals, integrations, A2A, MCP, decision traces/records
- `memory.db`: working/episodic/long-term memory, insights, feedback, research queue
- `knowledge.db`: captures, facts, workflow assets, evidence, graph, ontology, registry snapshots
- `work.db`: projects, tasks, workflows, evals, agent registry, skill registry, autotune
- `travel.db`: travel planning state
- `antahkarana.db`: Antahkarana-only cognitive state

Representative runtime tables include:

### Runtime Tables
| Table | Description |
|-------|-------------|
| `events` | Unified event log (append-only) |
| `ingests` | File ingestion records |
| `answers` | Q&A history with context packs |
| `actions` | Audit log of all actions |
| `file_hashes` | Content hashes for incremental ingest |

### Chat Tables
| Table | Description |
|-------|-------------|
| `chat_sessions` | Session metadata (SQLite-first) |
| `chat_messages` | Message history |
| `tool_calls` | Tool invocation log |

### Knowledge Tables
| Table | Description |
|-------|-------------|
| `graph_nodes` | Context graph nodes |
| `graph_edges` | Context graph edges |
| `decision_catalog` | Extracted decisions |
| `task_graphs` | Planned task graphs |
| `task_steps` | Task graph steps |
| `plan_artifacts` | Plan lifecycle state (planned/approved/executed) |
| `registry_snapshots` | Layered registry snapshots (`scope`, `snapshot_name`, `payload_json`) |

### Gateway Tables
| Table | Description |
|-------|-------------|
| `session_events` | Gateway session event log |
| `approval_requests` | Pending approval requests |
| `approvals` | Resolved approval decisions |
| `command_approvals` | Command-level approval records |
| `identities` | Semantic identity records |
| `gateway_outbound_queue` | Outbound message queue |
| `gateway_inbound_dedupe` | Inbound message deduplication |

### Memory Tables
| Table | Description |
|-------|-------------|
| `long_term_memories` | Persistent memory entries |
| `memory_links` | Links between memories |
| `working_memory` | Short-lived working memory |
| `episodes` | Episodic memory containers |
| `episodic_events` | Events within episodes |

### A2A Tables
| Table | Description |
|-------|-------------|
| `a2a_messages` | Agent-to-agent messages |
| `a2a_dlq` | Dead-letter queue for failed messages |
| `a2a_agent_cards` | Agent capability cards |

### Policy Tables
| Table | Description |
|-------|-------------|
| `policy_bundles` | Policy bundle definitions |
| `approval_records` | Policy approval records |

### System Tables
| Table | Description |
|-------|-------------|
| `_migrations` | Applied schema migrations |

## Agentic Features

### Thinking Levels

Control reasoning depth with `--think-level`:

| Level | Token Budget | Use Case |
|-------|--------------|----------|
| `off` | 0 | Fast responses |
| `low` | ~500 | Brief consideration |
| `medium` | ~2000 | Reasoning in `<think>...</think>` before answer |
| `high` | ~5000 | Deep reasoning in `<think>...</think>`; thorough analysis |

### Provider Failover

With `--failover`, providers are tried in order:
1. Primary provider (from `--provider`)
2. Fallback providers (from config)
3. Local echo (last resort)

Failed providers enter cooldown before retry.

### Sub-Agent Spawning

With `--subagents`, the agent gains:
- `spawn_subagent` - Create parallel workers
- `check_subagent` - Monitor or await results

Sub-agents run in isolated lanes with bounded execution.

### Context Compaction

Long conversations auto-compact when over token budget:
- System messages preserved
- Recent N messages kept intact
- Older turns summarized

## Smoke Tests

Run these commands to verify the installation:

```bash
# 0. Check system health
sb doctor
# Expected: "All checks passed!"

# 1. Ingest the sample vault
sb ingest vault/
# Expected: Table of ingested files with chunk counts

# 2. Re-ingest (incremental - should skip unchanged)
sb ingest vault/
# Expected: "Skipped X unchanged files"

# 3. Force full re-ingest
sb ingest vault/ --force
# Expected: All files re-indexed

# 3b. Ingest from a remote git repo (docs only)
sb ingest-repo https://github.com/anthropics/anthropic-cookbook --depth 1 --include "*.md"
# Expected: Table of ingested markdown files from the repo

# 3c. Ingest from a local git repo
sb ingest-repo /path/to/local/repo --branch main
# Expected: Table of ingested files from the local repo

# 4. Check for open loops
sb open-loops
# Expected: Lists TODOs and OPENLOOP markers

# 5. Ask a question
sb ask "What are my current projects?"
# Expected: Relevant content with citations

# 6. Generate a context pack (JSON)
sb pack "What decisions have been made?"
# Expected: JSON output with relevant_facts, prior_decisions

# 7. Export pack as Markdown
sb export-pack "summarize projects" --format md
# Expected: Markdown formatted context pack

# 8. Start chat with thinking
sb chat --think-level low
# Expected: Interactive REPL with enhanced reasoning

# 9. Run test suite
python -m pytest tests/ -v
# Expected: all tests pass (93+ tests)

# 10. Check gateway health
sb gateway doctor
# Expected: Gateway health diagnostics output

# 11. List memories
sb memory list --json
# Expected: JSON array of long-term memories
```

## Architecture

### Ingest Pipeline

1. **Parsing**: Multiple formats supported:
   - Markdown (with frontmatter), Plain text
   - PDF (via pypdf)
   - Word documents (.docx) via python-docx
   - PowerPoint (.pptx) via python-pptx
   - HTML/HTM via beautifulsoup4
   - EPUB ebooks via ebooklib
   - CSV and Excel (.xlsx) via openpyxl

2. **Chunking**: Heading-aware for markdown, fixed-size with overlap for others

3. **Embedding**: sentence-transformers (all-MiniLM-L6-v2)

4. **Storage**: Chroma persistent vector store

### Retrieval

Hybrid approach combining:
- **Vector search**: Semantic similarity via embeddings
- **Keyword search**: ripgrep for exact matches
- **Deduplication**: Merged results with configurable weighting

### Agent Harness

Bounded tool-calling loop with:
- **Step limit**: 6 steps maximum
- **Timeout**: 60 seconds default
- **Thinking**: Optional reasoning enhancement (`<think>...</think>` at medium/high)
- **Reflection**: Periodic self-evaluation
- **Callbacks**: Rich terminal progress

### Prompt Mode

`PromptBuilder.build()` accepts a `mode: PromptMode` parameter that controls
prompt density for the current execution context:

| Mode | Sections included | When to use |
|------|------------------|-------------|
| `FULL` (default) | All sections: role, safety, instructions, tools, tool-style, permission, memory-recall, vault, projects, tasks, config | Main agent (user-facing turns) |
| `MINIMAL` | role, safety, instructions, tools, tool-style, permission, config | Sub-agents — no vault/project/task overhead |
| `NONE` | Identity line only | Background utility tasks |

Every non-NONE prompt includes a **[Safety]** block (no independent goals,
read-only default, no destructive ops, require confirmation for external
side-effects) and a **[Tool call style]** block (narrate before/after each
tool call in one line). `FULL` mode additionally includes a **[Memory recall]**
block (search vault before answering about prior decisions; cite sources).

### Context Packs

JSON structure containing:
- `intent`: User's question or goal
- `constraints`: Hard requirements
- `preferences`: Soft preferences
- `relevant_facts`: Retrieved content with file anchors (sorted by score; trimmed to `token_budget`)
- `prior_decisions`: Related decisions from vault
- `open_loops`: Unresolved items
- `allowed_actions`: What responses may suggest
- `success_criteria`: Quality measures

**Token budget enforcement**: `ContextPackService` accepts a `token_budget` parameter (default 800
tokens). After building a pack, `ContextPackV2.enforce_budget()` trims the lowest-scored facts until
the estimated token count fits within the budget. Dropped facts are logged as a
`context_pack.budget_trim` event.

## Configuration

Create `~/.config/secondbrain/config.yaml`:

```yaml
paths:
  vault: ./vault
  state_dir: ~/.secondbrain/state

# Model alias registry — override any alias or add custom ones
models:
  aliases:
    default:    claude-sonnet-4-6
    fast:       claude-haiku-4-5-20251001
    powerful:   claude-opus-4-6
    embed:      BAAI/bge-small-en-v1.5
    embed-mini: all-MiniLM-L6-v2

chunking:
  max_chunk_size: 1000
  overlap: 100

retrieval:
  top_k: 5
  vector_weight: 0.7
  embedding_model: "all-MiniLM-L6-v2"

ingest:
  incremental: true
  skip_hidden: true

resilience:
  providers: ["openai", "gemini", "local"]
  cooldown_seconds: 60
  max_retries: 3
  base_delay: 1.0
  max_delay: 60.0

context:
  max_tokens: 8000
  preserve_recent: 4
  auto_compact: true

reasoning:
  think_level: "off"
  reflect_every: 0
  reflect_on_tool_error: true

policies:
  permission_mode: "ask"   # ask | plan | auto_edit | bypass
  rules:
    - effect: "ask"
      capability_pattern: "ingest"
      args_pattern: "*"

research:
  sources:
    - "https://feeds.example.com/ai.rss"
    - "vault/00_inbox"
  charters: ["agents", "eval", "martech", "travel tech", "privacy"]
  max_items_per_run: 25
  enable_web: true
  briefs_dir: vault/05_playbooks/briefs
  prototypes_dir: vault/05_playbooks/prototypes
  spikes_dir: experiments/spikes
```

## Environment Variables

```bash
# Required
OPENAI_API_KEY="sk-..."

# Optional for Anthropic provider
ANTHROPIC_API_KEY="..."

# Optional
SB_OPENAI_MODEL="gpt-5.5"
SB_OPENAI_API_REGION="global"  # or "us"
# SB_OPENAI_API_BASE="https://us.api.openai.com"
# OPENAI_PROJECT_ID="proj_..."
# SB_OPENAI_MAX_RETRIES="2"
SB_GEMINI_MODEL="gemini-3.1-pro-preview"
SB_ANTHROPIC_MODEL="claude-opus-4-7"
SB_CONFIG="~/.config/secondbrain/config.yaml"
SB_STATE_DIR="~/.secondbrain/state"
SB_VAULT_DIR="./vault"

# For web search
GOOGLE_API_KEY="..."
SB_GEMINI_SEARCH_MODEL="gemini-2.0-flash"
```

## Governance

- **No destructive commands**: Read-only by default
- **Append-only logging**: All actions logged to SQLite
- **Local-first**: No external API calls required for core features
- **Bounded execution**: Agent steps and timeouts enforced
- **Sub-agent isolation**: Parallel workers inherit constraints
