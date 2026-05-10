# SecondBrain Claude Code Guide

You are working in the SecondBrain repo (clone it anywhere; commands assume the repo root
as cwd) — a local-first runtime for grounded retrieval, memory, context packs, governed
tools, automations, and agent workflows.

## Runtime

- Python: `.venv/bin/python` (relative to repo root)
- Primary CLI after install: `sb`
- Wrapper when needed from repo root: `./scripts/sb`
- Preferred first reads: `AGENTS.md`, `docs/INDEX.md`, then the specific docs it routes to.
- Worktree rule: start with `git status`; never revert unrelated local edits.

## Core Commands

```bash
sb --help
sb doctor
sb ingest <path>
sb ask "<question>"
sb pack "<intent>"
sb context index
sb context compile "<intent>" --json
sb data-agent ask "<question>" --json
sb grounded answer "<question>" --json
sb open-loops
sb open-loops-fix [--all|--pick N,N|--dry-run]
sb decision-extract <markdown-file>
sb decisions extract <file-or-dir> --json
sb decisions emit <key> <title>          # key must be a.b.c format
sb decisions namespaces
sb memory search "<topic>" --json
sb meeting extract --text "..." [--title "..."] [--json]
sb workflow --help
sb mcp servers
sb serve
sb wiki search "<q>" / sb wiki graph / sb wiki synthesize
sb codebase index / sb codebase search "<q>" / sb codebase context
sb claude run "<task>" [--context <topic>]
sb codex run "<task>" [--context <topic>]
sb agentic run "<task>" [--provider NAME] [--thinking-budget N]
sb kernel info / sb kernel tools / sb kernel namespaces
sb marketer [opts]
sb memory migrate --from chroma --to lancedb [--dry-run]
```

## Vector Backends

SecondBrain supports a pluggable vector backend behind a single `VectorBackend`
Protocol (see `brain/memory/indexes/`). The chosen backend is resolved per
process from `SB_VECTOR_BACKEND` env or `settings.retrieval.vector_backend`.

| Backend | Status | When |
|---|---|---|
| `lancedb` | **default** | Embedded columnar; vector + future FTS + multimodal |
| `sqlite_vec` | optional (`pip install sqlite-vec`) | Lite mode — single `.so`, shares one SQLite file |
| `qdrant` | optional (`pip install qdrant-client`) | Server / power mode (set `SB_QDRANT_URL`) |
| `chroma` | legacy | Back-compat for existing `state/chroma/` installs |
| `memory` | always | In-process fallback for tests / ephemeral runs |

Persistence layout:

```
state/
  retrieval/         # default — LanceDB / sqlite-vec / qdrant local data
    memory/
    source_evidence/
  chroma/            # legacy — only used when SB_VECTOR_BACKEND=chroma
```

On the first start of a non-Chroma backend, SB **auto-migrates** legacy
`state/chroma/` into `state/retrieval/` and writes a sentinel file
(`.migrated_chroma_to_<backend>`) to make the migration idempotent. To run
explicitly: `sb memory migrate --from chroma --to lancedb`.

Quality loops:

```bash
make test              # full suite (excludes known-broken)
make test-kernel       # kernel tests
make test-meeting      # meeting copilot tests
make test-marketer     # marketing agent tests
make lint              # ruff check
make fmt               # ruff format
.venv/bin/python -m pytest tests/test_X.py -q --override-ini="addopts="  # single file
```

Use narrower tests for small changes. For shared state, thread-heavy runtimes, memory,
retrieval, or embedding startup, prefer serial execution with `pytest -n 0` for that slice.

After adding any CLI commands, regenerate the UI schema:
```bash
.venv/bin/python -m brain.cli ui-schema --write-default
```

## Known pre-existing failures — do NOT investigate
- `tests/test_flights_mcp.py` — requires internal MCP server not available locally
- `tests/test_travel_cognitive.py` — hotel MCP unavailable + behavior drift from b57bfcd
- `tests/test_e2e_smoke.py` — 240s subprocess timeout in CI environment

## Vault Schema

- `vault/00_inbox/`: captured notes, action items, and raw incoming material.
- `vault/01_projects/`: project notes and active working material.
- `vault/03_decisions/`: human-readable decision records and extracted decision notes.
- `vault/08_git_docs_links/`: ingested repository documentation snapshots.
- Markdown is the durable user-facing format. Keep filenames descriptive and stable.
- Prefer `sb ingest <path>` or capture/meeting commands over ad hoc writes when content
  should enter retrieval, memory, or event logs.

## Decision Namespaces

Decision records use stable dot-separated keys. Current high-signal namespaces include:

- `support.meeting.extract`
- `support.meeting.followup`
- `travel.*`
- `data_agent.*`
- `workflow.*`
- `runtime.*`

For runtime decisions, use `sb decisions keys`, `sb decisions records`, and the code under
`brain/decisions/`. When introducing a new decision family, keep the key stable, add tests,
and update the relevant namespace/catalog code.

## Agent Capability Matrix

| Need | Preferred surface |
| --- | --- |
| Vault-grounded Q&A | `sb ask`, `sb data-agent ask`, MCP `sb_ask` |
| Context bundle for a task | `sb pack`, `sb context compile`, MCP `sb_pack` |
| Data or analytics question | `sb data-agent ask` |
| Closed-corpus research answer | `sb grounded answer`, MCP `sb_grounded_answer` |
| Recall from vault or memory | `sb memory`, MCP `sb_recall` |
| Open loops and TODOs | `sb open-loops`, MCP `sb_open_loops` |
| Decision extraction | `sb decision-extract`, `sb decisions extract`, MCP `sb_decision_extract` |
| Meeting transcript processing | `sb meeting`, MCP `sb_meeting_extract` |
| Synthetic QA dataset generation | `sb autodata generate`, MCP `sb_autodata_propose_validate` (see [docs/autodata.md](docs/autodata.md)) |
| MCP operator/debug work | `sb mcp ...` |
| Workflow orchestration | `sb workflow ...` |

## MCP Inventory

Project Claude Code config lives at `.claude/settings.json` and registers:

```json
{
  "mcpServers": {
    "secondbrain": {
      "command": "${CLAUDE_PROJECT_DIR}/.venv/bin/python",
      "args": ["-m", "brain.mcp.cc_server"]
    }
  }
}
```

`brain/mcp/cc_server.py` exposes these tools (server name: `secondbrain`):

| Tool | Args | Use when |
|---|---|---|
| `secondbrain_recall` | `query, top_k=8` | Quick vault lookup |
| `secondbrain_ask` | `question` | Multi-source synthesis |
| `secondbrain_ingest` | `path` | Add file to vault index |
| `secondbrain_pack` | `intent` | Pre-task context loading |
| `secondbrain_open_loops` | — | Review what's pending |
| `secondbrain_decision_extract` | `text` | Parse decisions from markdown |
| `secondbrain_meeting_extract` | `transcript, title=""` | Full meeting processing |
| `secondbrain_grounded_answer` | `question, top_k=5` | Evidence-chain research QA |
| `secondbrain_autodata_propose_validate` | `pack="core", iterations=30, seed=0, temperature=0.1` | Meta-opt proposes AutoData tuning; autotune lane judges; returns verdict (read-only) |

Smoke test (list tools):

```bash
printf '{"jsonrpc":"2.0","id":"1","method":"tools/list","params":{}}\n' \
  | .venv/bin/python -m brain.mcp.cc_server
```

The separate `sb serve` MCP endpoint is implemented in `brain/serve/routers/mcp.py`
for Streamable HTTP local-context serving.

## Hooks (`.claude/settings.json`)

Three hooks are active in this project:

| Event | Trigger | Action |
|---|---|---|
| `SessionStart` (startup) | New session | Inject vault stats + MCP tool list as system message |
| `PostToolUse` (Edit\|Write) | Any file edit | Auto-ingest `.md` files under `vault/` into vector store |
| `PreToolUse` (Bash) | `rm -rf *` | Block with policy error |

Hook scripts live in `brain/mcp/hooks/`. The ingest hook fires asynchronously
so it never blocks Claude's response.

## Skills, Agents, and Output Styles

All in `.claude/`:

| Type | Location | Count | How to invoke |
|---|---|---|---|
| Skills | `.claude/skills/` | 9 | `/sb-ask`, `/sb-ingest`, `/sb-pack`, `/sb-open-loops`, `/sb-decision-extract`, `/sb-meeting`, `/sb-weekly-review`, `/sb-grounded`, `/sb-data-agent` |
| Agents | `.claude/agents/` | 5 | `sb-researcher`, `sb-decision-maker`, `sb-meeting-copilot`, `sb-data-analyst`, `sb-travel-planner` |
| Output styles | `.claude/output-styles/` | 4 | `decision-log`, `meeting-notes`, `kb-entry`, `data-insight` |

## Routine Templates

7 Claude Code Routine templates in `brain/routines/templates/`:

```bash
sb routines templates list              # all templates
sb routines templates show <name>       # full prompt + deploy command
sb routines templates init <name>       # output prompt ready to paste
```

| Template | Trigger | Schedule |
|---|---|---|
| `daily-ingest-sweep` | Schedule | nightly 2am |
| `open-loops-review` | Schedule | weekdays 8am |
| `decision-quality-audit` | Schedule | Mon 9am |
| `kb-link-health` | Schedule | Wed 9am |
| `alert-triage` | API | on-demand |
| `meeting-followup` | API | on-demand |
| `pr-review` | GitHub | PR opened |

## Inbound Channels (sb serve)

When `sb serve` is running, external systems can push events via bearer token (`SB_CHANNEL_TOKEN`):

```bash
POST /inbound/ingest   — ingest a file path or raw text
POST /inbound/alert    — triage an alert against vault context
POST /inbound/meeting  — process a transcript through meeting copilot
GET  /inbound/health   — check if channels are enabled (no auth)
```

## Agent SDK

```python
from brain.agent_sdk import (
    SecondBrainRunner, readonly_config, research_config,
    load_claude_md_agents, default_hook_matchers,
)

# Default: research mode, no extras
runner = SecondBrainRunner()
result = runner.run_sync("summarise open loops")
print(result.text, result.cost_usd)

# Opt-in extras: in-process hooks + subagents + AskUserQuestion
runner = SecondBrainRunner(
    options=research_config(interactive=True, with_subagents=True),
    enable_default_hooks=True,           # event-log + vault-audit + content-safety
    agents=load_claude_md_agents(),      # registers .claude/agents/*.md programmatically
)

# Fork an existing session to explore an alternate branch
result = runner.run_sync("try a different angle", resume=session_id, fork_session=True)

# CLI:
sb sdk run "<prompt>" [--mode readonly|research|coding] [--resume <id>] \
              [--fork] [--interactive] [--with-agents] [--no-default-hooks]
sb sdk fork <session-id> "<prompt>"
sb sdk configs
```

In-process hooks (when `enable_default_hooks=True`):
- `PostToolUse` — `event_log_hook`: appends `sdk_tool_call` events
- `PreToolUse` (Edit|Write) — `vault_audit_hook`: logs `sdk_vault_write` for paths under `vault/`
- `UserPromptSubmit` — `content_safety_hook`: blocks prompts that trip `brain.security.content_safety` rules

## Data Model

- `EpisodicMemory`: per-session or per-trace events and short-lived run context.
- `MemoryStore` / `MemoryRetriever`: durable long-term memory retrieval and lifecycle.
- `ContextPack`: bounded, task-specific bundle of facts, decisions, open loops,
  episode state, evidence, conflicts, and routing hints.
- `WorkingSet`: active operational context for a task/session; do not confuse it with
  durable vault memory.
- `EventLog`: append-only audit trail for ingest, answers, actions, evals, and runtime events.

## Safety

- Default to read-only inspection unless the user explicitly asks for side effects.
- Never delete user data, reset branches, force-push, or run destructive shell commands without
  explicit instruction.
- Email, calendar, messages, external posts, and other real-world side effects require explicit
  confirmation.
- `sb_ingest` and capture flows write to state/vault/indexes. Use them only when adding content
  is intended.
- Avoid network access and new heavyweight dependencies unless the task clearly requires them.

## Test Baseline

No persistent failing tests are blessed here. If a check fails, treat it as real until you can
show it is unrelated to your change with a targeted reproduction and clear evidence.
