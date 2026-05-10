# Agent Harness Capabilities

Last updated: **2026-02-18**

Reference for `brain/agent/harness.py`, `brain/agent/tools.py`, and related
modules. Describes what the harness supports, how each capability is
implemented, and what remains genuinely absent.

---

## 1. Turn Execution Model

`AgentHarness.run_turn()` orchestrates a single user→assistant exchange:

```
run_turn(session_id, history, user_message, top_k, web_mode, show_citations)
  ↓
1. Memory retrieval  — MemoryRetriever.retrieve_for_context()
2. Context pack      — get_context_pack compatibility view (pre-turn, not agent-driven)
3. System prompt     — base prompt + thinking prefix + runtime metadata + memory context
4. Tool loop         — up to max_steps iterations
   ├── provider.generate() / _consume_stream()
   ├── For each tool call → _run_tool_call() → permission gate → execute → serialize
   └── After tool calls → optional reflection step
5. Citation append   — local (file anchors) + web (URLs)
6. Memory extraction — MemoryExtractor.extract_turn()
7. Autonomous learn  — AutonomousResearchLearner.observe_turn()
8. Return TurnResult
```

**`TurnResult` fields:**

| Field | Type | Contents |
|---|---|---|
| `text` | `str` | Final assistant response (with citations appended) |
| `local_citations` | `list[str]` | Vault file anchors cited during the turn |
| `web_citations` | `list[dict]` | Web sources (title, url) from web_search |
| `rendered_content_paths` | `list[str]` | Paths to web-rendered content saved to disk |
| `context_pack_json` | `dict \| None` | The context pack assembled for this turn |
| `input_tokens` | `int` | Total input tokens across all LLM calls in the turn |
| `output_tokens` | `int` | Total output tokens across all LLM calls in the turn |

---

## 2. Prompt Construction

The harness does not build prompts itself — it delegates to `PromptBuilder`
(from `brain/agent/prompts.py`) which is passed in as the `system_prompt`
string. The following sections are assembled before the tool loop:

| System message | Content | Always present? |
|---|---|---|
| Base system prompt | Profile role text (e.g. travel, coder, default) | Yes |
| `[Safety]` block | No independent goals; read-only default; no destructive ops | Yes (except NONE mode) |
| `[Tool call style]` | Narrate before/after each tool call | Yes (except NONE mode) |
| `[Memory recall]` | Search vault before answering; cite sources | FULL mode only |
| Instruction layers | AGENTS.md hierarchy from cwd upward | When files exist |
| Permission policy | Current PermissionMode description | Yes |
| Vault/project/task context | Chunk count, active projects, pending tasks | FULL mode only |
| Runtime metadata | session_id, provider, model (authoritative) | When values known |
| Memory context | Recalled LTM/WM relevant to the user message | When memory enabled |
| Context pack | Pre-fetched JSON context pack for this turn | Yes |

**PromptMode** (passed to `PromptBuilder.build()`):

| Mode | Use case | Sections excluded |
|---|---|---|
| `FULL` | Main agent (user-facing turns) | None |
| `MINIMAL` | Sub-agents — lighter context | vault, projects, tasks, memory recall |
| `NONE` | Utility tasks — identity only | Everything except identity line |

---

## 3. Thinking and Reflection

### Thinking levels (`ThinkLevel`)

Controlled by `--think-level` / `think_level` in `AgentProfileSettings`:

| Level | Token budget | Prompt prefix |
|---|---|---|
| `off` | 0 | None |
| `low` | 500 | "Think briefly before responding. Consider the key aspects." |
| `medium` | 2000 | "Wrap your reasoning in `<think>...</think>` before your answer." |
| `high` | 5000 | "Think deeply. Wrap all reasoning in `<think>...</think>`. Be thorough before answering." |

### Reflection (`ThinkingManager`)

- `reflect_every` — reflects every N turns (0 = never)
- `reflect_on_tool_error` — triggers reflection when a tool returns an error
- Reflection is a separate LLM call (30 s timeout) to a "reflective assistant" prompt
- Result includes `reflection`, `should_continue`, `suggested_action`, `confidence`
- Tool errors are cleared from tracking after reflection

---

## 4. Tool Output Truncation

**Status: ✅ Supported** (was incorrectly listed as missing)

`_serialize_tool_output_for_model()` enforces hard limits before any tool
result reaches the LLM context window:

| Limit | Value | Applied to |
|---|---|---|
| `TOOL_MESSAGE_MAX_CHARS` | 12 000 chars | Total serialized tool output |
| `TOOL_PAYLOAD_MAX_STRING_CHARS` | 3 000 chars | Any individual string value |
| `TOOL_PAYLOAD_MAX_ITEMS` | 200 items | Any list at depth 0 (100 at depth 1+) |
| `TOOL_PAYLOAD_MAX_KEYS` | 80 keys | Any dict at depth 0 (40 at depth 1+) |
| `TOOL_PAYLOAD_MAX_DEPTH` | 4 | Nesting depth before `"<truncated:max_depth>"` |

When the total serialized output exceeds 12 000 chars, a `warning: tool_output_truncated`
envelope is returned with `omitted_chars` and a `preview` of the first ≈11 500 chars.

`list_directory` also has a special compact path: entries are pre-truncated to
200 items before general truncation runs, with `entry_count` and
`omitted_entries` metadata injected.

---

## 5. Core Tools (always available)

| Tool | Kind | Description |
|---|---|---|
| `local_search` | read | Hybrid vector + keyword search over vault chunks; returns anchors for citation |
| `get_context_pack` | read | Build the compatibility JSON context-pack view for an intent (`context_pack.v1_compat`) |
| `web_search` | read | ADK Google Search grounding; hidden when `web_mode=off` |
| `ingest_path` | **write** | Ingest a local file or directory into the vector index |
| `open_loops` | read | Return TODO/OPENLOOP markers from vault markdown files |
| `list_agent_profiles` | read | List available agent profiles and their behavior defaults |

**Memory tools** (when `settings.memory.enabled = true`):

| Tool | Kind | Description |
|---|---|---|
| `memory_recall` | read | Hybrid semantic + FTS search over long-term memories; filter by category/status |
| `memory_store` | **write** | Store a new long-term memory (pending by default; requires approval) |
| `memory_update` | **write** | edit / pin / unpin / merge / reinforce / deprecate / approve / delete a memory |

**Sub-agent tools** (when `--subagents` enabled):

| Tool | Kind | Description |
|---|---|---|
| `spawn_subagent` | read | Spawn a named sub-agent for a task in a given profile lane |
| `check_subagent` | read | Poll or wait for a sub-agent result by ID |
| `run_agent_team` | read | Run coordinated planner + research + critic team and merge outputs |

---

## 6. Modular Tool Sets

Enabled via `--tool-set <name>` (repeatable) or per-profile `tool_sets` config.

### `code`

| Tool | Kind |
|---|---|
| `read_file` | read |
| `list_directory` | read |
| `write_file` | **write** |
| `edit_file` | **write** |
| `analyze_code` | read |

### `git`

| Tool | Kind |
|---|---|
| `git_status` | read |
| `git_diff` | read |
| `git_log` | read |
| `git_commit` | **write** |

### `projects`

| Tool | Kind |
|---|---|
| `create_project` | **write** |
| `update_project` | **write** |
| `project_status` | read |

### `research`

| Tool | Kind |
|---|---|
| `summarize_document` | read |
| `compare_sources` | read |
| `generate_report` | **write** |

### `testing`

| Tool | Kind |
|---|---|
| `run_tests` | read |

### `workflow`

| Tool | Kind |
|---|---|
| `run_shell` | **write** (user approval) |
| `http_request` | read/write (GET read; mutating methods require write confirmation) |
| `schedule_task` | **write** |

### `travel`

**Goal lifecycle:**

| Tool | Kind |
|---|---|
| `travel_create_goal` | **write** |
| `travel_generate_plans` | **write** |
| `travel_simulate` | read |
| `travel_recommend` | **write** |
| `travel_book` | **write** |
| `travel_list_goals` | read |
| `travel_get_goal` | read |
| `travel_monitor` | read |
| `travel_list_preferences` | read |
| `travel_list_intents` | read |
| `travel_list_decisions` | read |
| `travel_kg_seed` | **write** |
| `travel_kg_query` | read |
| `travel_midway_stays` | read |
| `travel_answer_query` | read |
| `travel_semantic_preview` | read |
| `travel_cognitive` | read |

**MCP flights** (require MCP server reachable):

| Tool | Description |
|---|---|
| `flights_mcp_search` | Search flights by route / date / passengers |
| `flights_mcp_fare_calendar` | Cheapest fares by date for a route |
| `flights_mcp_review` | Detailed flight pricing by contextHashKey |
| `flights_mcp_baggage` | Baggage allowance for a flight |
| `flights_mcp_cancellation` | Cancellation penalty rules |
| `flights_mcp_date_change` | Date change penalty rules |
| `flights_mcp_all_fares` | All fare types for a specific flight |
| `flights_mcp_details` | Detailed flight info |

**MCP hotels** (require MCP server reachable):

| Tool | Description |
|---|---|
| `hotels_mcp_search` | Search hotels by city / dates / guests |
| `hotels_mcp_detail` | Detailed hotel info |
| `hotels_mcp_static_detail` | Static amenities and policies |
| `hotels_mcp_reviews` | User reviews |
| `hotels_mcp_price` | Pricing information |
| `hotels_mcp_city_highlights` | City highlights and popular areas |
| `hotels_mcp_hotel_highlights` | Hotel-specific highlights |
| `hotels_mcp_qna` | Hotel Q&A |

---

## 7. Permission Model

Write tools are gated by `PermissionMode`:

| Mode | Write tool behaviour |
|---|---|
| `PLAN` | Immediately blocked — `ToolResult(error="Plan mode blocks write tool: …")` |
| `ASK` | Returns `"Write confirmation required"` on first call; harness calls `on_write_confirm` callback; if approved, re-executes with `confirm_write=True` |
| `AUTO_EDIT` | Executes without confirmation |
| `BYPASS` | Executes without restriction |

`http_request` has special logic: GET/HEAD/OPTIONS are always read-only; POST/PUT/PATCH/DELETE are treated as write calls and gated accordingly.

Write tools tracked: `ingest_path`, `memory_store`, `memory_update` (core set).
Additional write tools from modular sets (e.g. `write_file`, `git_commit`,
`run_shell`) are also gated when registered.

---

## 8. Streaming

**Status: ✅ Supported**

- `AgentHarness(stream=True)` activates `_consume_stream()` in the tool loop.
- `provider.generate_stream()` yields typed events: `text_delta`, `tool_call_start`, `done`.
- Text deltas are forwarded to `callbacks.on_stream_chunk(chunk: str)`.
- Tool calls collected during stream are executed after `done`.
- Streaming is a harness constructor flag — not a separate CLI `--stream` flag.

---

## 9. Callbacks Protocol

`AgentCallbacks` is a structural protocol (`typing.Protocol`). Four built-in
implementations are provided in `brain/agent/callbacks.py`:

| Class | Purpose |
|---|---|
| `NullCallbacks` | No-op implementation (default when no callbacks supplied) |
| `TerminalCallbacks` | Rich terminal rendering with streaming, thinking, tool call display |
| `CompositeCallbacks` | Fan-out — forwards every event to a list of child callbacks |
| `LoggingCallbacks` | Structured Python logger output; skips individual stream chunks |

**Callback methods:**

| Method | Signature | Fired when |
|---|---|---|
| `on_turn_start` | `(session_id, turn_number)` | Turn begins |
| `on_thinking` | `(text)` | Thinking phase text available |
| `on_stream_chunk` | `(chunk)` | Streaming text delta arrives |
| `on_tool_call` | `(name, arguments)` | Tool is about to execute |
| `on_tool_result` | `(name, result)` | Tool execution completed |
| `on_reflection` | `(result: ReflectionResult)` | Reflection step finished |
| `on_response` | `(text)` | Final response text available |
| `on_turn_end` | `(session_id)` | Turn finishes |
| `on_usage` | `(input_tokens, output_tokens)` | Token counts for the turn |
| `on_write_confirm` | `(tool_name, arguments) → bool` | Write confirmation required |

---

## 10. Sub-Agent System

### SubAgentRegistry

- Max 5 concurrent sub-agents (configurable via `max_concurrent`).
- Each sub-agent runs `harness.run_turn()` in its own thread with an empty history.
- A2A bus integration: `publish()` on spawn, `ack()` on success, `nack()` on failure/cancel.
- Lifecycle: `PENDING → RUNNING → COMPLETED | FAILED | CANCELLED`.
- `cleanup_completed(max_age_s=3600)` removes stale handles.

### LaneManager

Sub-agents execute in named execution lanes via `ThreadPoolExecutor`:

| Lane | `max_concurrent` | Priority | Timeout |
|---|---|---|---|
| `default` | 3 | NORMAL | 300 s |
| `research` | 2 | NORMAL | 600 s |
| `fast` | 5 | HIGH | 300 s |
| `background` | 1 | LOW | 300 s |
| *(custom)* | 2 | NORMAL | 300 s |

Unknown lane names auto-create with default config.

---

## 11. Memory Integration

Two memory hooks run per turn in `AgentHarness`:

| Hook | When | What it does |
|---|---|---|
| `MemoryRetriever.retrieve_for_context()` | Before tool loop | Fetches top-12 LTM/WM items relevant to the user message; `preference`/`habit`/`preference_signal` items are also passed as `memory_preferences` to `get_context_pack` |
| `MemoryExtractor.extract_turn()` | After response | Extracts structured memories from the user message, assistant response, and tool results |

Memory retrieval failures are silently swallowed — the turn continues without
memory context rather than erroring.

---

## 12. Autonomous Research Learning

When an `AutonomousResearchLearner` is wired in, `observe_turn()` is called
after every response. This enables ignorance detection (the system queues
research tasks when the agent expresses uncertainty) and strategy evolution
from corrective feedback. Failures are silently swallowed.

---

## 13. Context Compaction

**Status: ✅ Supported**

Implemented in `brain/context/compaction.py` (`ContextCompactor`):

- Triggers when conversation history exceeds `context.max_tokens`.
- System messages are always preserved.
- Most recent `context.preserve_recent` turns kept verbatim.
- Older turns are summarized in batches of `context.summarize_batch_size` via LLM.
- Summary injected as a `[Context summary]` system message.

---

## 14. Human-in-the-Loop

**Status: ✅ Supported**

Three layers of human gates:

1. **PermissionMode write gate** — `PLAN` blocks, `ASK` pauses and calls `on_write_confirm`.
2. **`on_write_confirm` callback** — `TerminalCallbacks` renders an interactive y/n prompt; `NullCallbacks` returns `False` (deny by default).
3. **ActionGateway** — separate governance layer for task-graph tool execution (`brain/orchestrator/action_gateway.py`); not part of the chat harness.

---

## 15. Skill Tool Aliases

Dynamic skill-tool aliases are registered at `AgentToolRegistry` init time via
`_register_skill_tools()`. Each `skill.yaml` tool binding creates a tool named
`skill_<skill>_<tool>` that delegates to the underlying registered tool with
pre-filled defaults. Write aliases inherit the same permission gates as the
underlying tool.

The MCP toolset also supports a separate alias path for selected external
capabilities. Those aliases use names like `mcp_<server>_<tool>`, are built
only from cached MCP discovery, and remain routed through the normal MCP
policy/approval/tracing layer rather than bypassing the generic bridge.

---

## 16. Known Gaps

| Capability | Status | Notes |
|---|---|---|
| **Dangling tool repair** | ✅ Fixed | `responded_ids` tracks which tool call IDs received a result. If an exception aborts the inner loop, error `tool` messages are injected for every unresponded ID so the message history is always consistent. |
| **Tool call deduplication** | ✅ Fixed | `seen_tool_calls` (MD5 of `name:sorted_args_json`) is maintained per turn. Exact duplicate calls return a `{"warning": "duplicate_tool_call", "skipped": true}` result instead of executing again. |
| **Prompt caching** | ✅ Fixed | `AnthropicMessagesProvider._to_anthropic_messages()` now returns system messages as content blocks. The first (largest, most static) block carries `cache_control: {"type": "ephemeral"}`, caching the main system prompt across turns. `anthropic-beta: prompt-caching-2024-07-31` header is sent automatically. Cache token counts (`cache_read_tokens`, `cache_creation_tokens`) are tracked in `ProviderResult` and `TurnResult`. |
| **Result offload to file** | ✅ Fixed | When serialized tool output exceeds `TOOL_MESSAGE_MAX_CHARS` (12 k chars) after compaction, the full result is written to `TOOL_OFFLOAD_DIR` (`$TMPDIR/sb_tool_offload/`) and a compact reference envelope (`note: tool_output_offloaded`, `file_path`, `total_chars`, hint to use `read_file`) is passed to the model. Falls back to truncation only if the disk write fails. |
| **Timeout per tool call** | ✅ Fixed | `_run_tool_call_timed()` wraps each call in a `ThreadPoolExecutor` and enforces `min(TOOL_CALL_TIMEOUT_S=45s, remaining_turn_budget)` per call. On timeout the executor is detached (`shutdown(wait=False)`) and an error dict is returned immediately so the harness continues without blocking. |
| **`on_stream_chunk` in Protocol** | ✅ Fixed | `on_stream_chunk(chunk: str)` added to `AgentCallbacks` Protocol and `NullCallbacks`. Previously calling it with default `NullCallbacks` when `stream=True` would raise `AttributeError` at runtime. |
