# Agentic AI User Guide

Implementation-aligned guide for building, configuring, and extending agentic capabilities in SecondBrain.

For a practical build checklist, use: [add-new-agent-guide.md](add-new-agent-guide.md).

This guide is organized around 20 areas:
1. Architecture Overview
2. Agent Profiles
3. Step-by-Step Agent Creation Playbook
4. Custom Chat Tools
5. Modular Tool Sets
6. Skill Packs
7. Sub-Agents
8. Lane-Based Concurrency
9. LLM Providers
10. Thinking and Reflection
11. Callbacks and Observability
12. Orchestrator Capabilities
13. Kernel OS-Layer _(new)_
14. AgenticRuntime — Planner→Executor→Critic _(new)_
15. Domain Agents — Meeting and Marketing _(new)_
16. Permission Modes and Guardrails
17. Research Workflows
18. End-to-End Walkthrough
19. Testing
20. Reference

---

## 1. Architecture Overview

```mermaid
flowchart TD
    U["User"] --> CLI["sb CLI"]

    CLI --> CR["Chat REPL"]
    CR --> AH["Agent Harness\nbrain/agent/harness.py"]
    AH --> TR["Tool Registry"]
    AH --> LP["LLM Provider / ProviderChain"]
    AH --> EV["Event Log"]
    TR --> CORE["Core tools"]
    TR --> SETS["Modular tool sets"]
    TR --> SK["Dynamic skill tools"]
    TR --> SUB["Sub-agent tools"]
    SUB --> SR["Sub-agent Registry"]
    SR --> LM["Lane Manager"]

    CLI --> TP["Task Planner"]
    TP --> OR["Orchestrator Runtime"]
    OR --> AG["Action Gateway"]
    AG --> AR["Adapter Registry"]
    AG --> PE["Policy Engine"]
    AG --> EV
    EV --> ST["SQLite + Chroma state"]

    CLI --> AR2["AgenticRuntime\nbrain/agent/agentic.py"]
    AR2 --> MR["ModelRouter\nDEEP / FAST / FALLBACK"]
    AR2 --> LLP["LLMPlanner"]
    AR2 --> EXEC["_execute_plan\n(ToolExecutor per step)"]
    AR2 --> CRIT["_AgenticCritic"]
    AR2 --> EV

    CLI --> DA["Domain Agents"]
    DA --> MC["MeetingCopilotAgent\nbrain/meeting/"]
    DA --> MKT["MarketingAgent\nbrain/marketing/"]

    subgraph KERNEL["Kernel OS-Layer (brain/kernel/)"]
        RC["RunContext / RunBudget / SafetyMode"]
        TX["ToolExecutor → ToolPolicy → ToolRegistry"]
        MB["MemoryBundle\nworking · episodic · durable"]
    end

    AH --> KERNEL
    AR2 --> KERNEL
    MC --> KERNEL
    MKT --> KERNEL
```

### Design principles

- **Local-first**: primary data/state remains local (`vault/`, SQLite, Chroma).
- **Bounded execution**: chat turns have step/timeout limits; sub-agents have lane/concurrency limits; AgenticRuntime has `max_iterations` and `RunBudget`.
- **Governed writes**: permission mode + policy rules gate write-capable actions; kernel `ToolPolicy` enforces `SafetyClass` hierarchy for domain agents.
- **Modular extensibility**: tools, skills, providers, capabilities, profiles, and domain agents are independently extensible.
- **Auditability**: all chat/tool/action/task/domain-agent activity is logged through `EventLog` and `RuntimeDecisionRecord`.
- **Kernel as shared OS-layer**: `RunContext`, `ToolExecutor`, and `MemoryBundle` are reused by chat, AgenticRuntime, and all domain agents — one governed execution path.

---

## 2. Agent Profiles

Profiles live in `brain/config.py` (`AgentSettings.profiles`) and can be overridden in `~/.config/secondbrain/config.yaml`.

Registry layering for profiles:

1. Built-in defaults (`brain/config.py`)
2. Committed registry file (`contracts/registry/agent_profiles.yaml`)
3. Local vault override (`vault/_registries/agent_profiles.yaml`)
4. DB snapshot (`registry_snapshots.scope='agent_profiles'`, snapshot `active`)

Manage snapshots via CLI:

```bash
sb registry list --scope agent_profiles --json
sb registry show agent_profiles --snapshot active --json
sb registry set agent_profiles --file ./payload.yaml --snapshot canary
sb registry promote agent_profiles canary --to active
sb registry diff agent_profiles --from canary --to active --json
```

`sb registry show <scope> --snapshot active` is resilient when the DB snapshot is missing:
it returns a virtual `active` payload merged from committed (`contracts/registry/<scope>.yaml`)
and vault (`vault/_registries/<scope>.yaml`) layers.

To persist that virtual view into SQLite explicitly:

```bash
sb registry set agent_profiles \
  --file contracts/registry/agent_profiles.yaml \
  --snapshot active \
  --source bootstrap
```

### Built-in profiles

| Profile | Think | Web | Top-k | Max Steps | Timeout | Lane |
|---|---|---|---:|---:|---:|---|
| `default` | `off` | `auto` | 5 | 6 | 60s | `default` |
| `research` | `medium` | `auto` | 8 | 8 | 120s | `research` |
| `fast` | `off` | `off` | 3 | 4 | 30s | `fast` |
| `planner` | `high` | `auto` | 6 | 10 | 180s | `default` |
| `critic` | `high` | `off` | 6 | 8 | 120s | `default` |
| `coder` | `high` | `off` | 8 | 12 | 180s | `coder` |
| `execution` | `high` | `auto` | 8 | 12 | 240s | `workflow` |
| `pm` | `medium` | `off` | 5 | 10 | 120s | `default` |
| `researcher` | `high` | `on` | 10 | 12 | 240s | `research` |
| `workflow` | `medium` | `auto` | 5 | 15 | 300s | `workflow` |
| `travel` | `medium` | `on` | 5 | 12 | 180s | `default` |

Most built-ins default to tool sets: `code`, `git`, `people`, `projects`, `research`, `testing`, `workflow`.
The `travel` profile uses `tool_sets: ["travel"]`.
The `execution` profile is the supervised local-first option for multi-step project work: it starts with an execution brief, prefers local evidence first, separates read-only discovery from approval-gated write steps, and closes with a completion report.

Example:

```bash
sb chat --agent-profile execution --permission-mode ask
```

Quick travel command checks:

```bash
sb travel intents --json
sb travel ask "best flights from DEL to GOI under 12000" --dates 2026-12-20,2026-12-22 --json
sb travel decisions --limit 10 --json
sb travel semantic "plan a 4-day Goa trip under 60000 from DEL" --dates 2026-03-12,2026-03-16 --json
```

Cognitive multi-agent travel planning (in `sb chat`):

```text
/travel cognitive plan a 5-day beach trip from Delhi to Goa --budget 60000 --dates 2026-12-20,2026-12-25
/travel cognitive where should I go for an adventure vacation --budget 40000
/travel cognitive find hotels in Goa --dates 2026-12-20,2026-12-22 --trace
```

The cognitive planner uses 13 specialized sub-agents (flight research, hotel research, risk assessment, budget optimization, itinerary design, web verification, etc.) running concurrently via `LaneManager`, with cross-session memory recall and iterative confidence improvement. See `brain/travel/README.md` for full architecture.

### Create a custom profile

```yaml
agents:
  default_profile: default
  profiles:
    code_reviewer:
      description: "Security and quality-focused reviewer"
      think_level: high
      web_mode: auto
      top_k: 8
      max_steps: 12
      timeout_s: 180
      lane: research
      tool_sets: ["code", "git", "testing", "research"]
```

### Use profiles

```bash
sb agents list
sb chat --agent-profile code_reviewer
```

In-chat:

```text
/agent code_reviewer
/profile code_reviewer
```

### Profile fields

| Field | Type | Notes |
|---|---|---|
| `description` | `str` | Human-readable description |
| `think_level` | `str` | `off|low|medium|high` |
| `web_mode` | `str` | `on|off|auto` |
| `top_k` | `int` | 1..50 |
| `max_steps` | `int` | 1..20 |
| `timeout_s` | `int` | 5..600 |
| `lane` | `str` | Lane name for sub-agent execution |
| `tool_sets` | `list[str]` | Must exist in `AgentToolRegistry.AVAILABLE_TOOL_SETS` |

---

## 3. Step-by-Step Agent Creation Playbook

Use this section when you need a repeatable process that contributors can follow exactly.

### A) Add a new chat agent profile

1. Add the profile in `~/.config/secondbrain/config.yaml` (`agents.profiles.<name>`).
2. If this is a built-in profile, add it in `brain/config.py` under `AgentSettings.profiles`.
3. Add prompt text in `vault/_prompts/teams/agent/<name>.prompt.yaml` with prompt id `agent.profile.<name>`.
4. If globally shipped, add prompt defaults in `brain/prompts/defaults.py`.
5. Validate profile and prompt:
   - `sb agents list`
   - `sb chat --agent-profile <name>`
   - `sb chat prompt --agent-profile <name>`
6. Add tests in `tests/test_agent_profiles.py` and `tests/test_prompts.py`.
7. Run lint/tests before merge.

### B) Add a new meeting workflow role agent

1. Add local role class + orchestration wiring in `brain/decisions/meeting_agents.py`.
2. Add decision namespace key in `brain/decisions/namespace.py`.
3. Add ADK schema + node wiring in `brain/decisions/meeting_adk.py`.
4. Add prompt default id and text in `brain/prompts/defaults.py`.
5. Add team override prompt file in `vault/_prompts/teams/meeting/<role>.prompt.yaml`.
6. Ensure workflow step/output coverage in `brain/decisions/meeting_workflow.py`.
7. Add tests:
   - `tests/test_meeting_agents.py`
   - `tests/test_meeting_adk.py`
   - `tests/test_meeting_decisions_cli.py`
   - `tests/test_chat_meeting_flow.py`

Detailed instructions and templates: [add-new-agent-guide.md](add-new-agent-guide.md).

### D) Add a kernel-native deterministic agent

Follow **Path C** in [add-new-agent-guide.md](add-new-agent-guide.md):
- `brain/<domain>/models.py` — Pydantic input/output types
- `brain/<domain>/tools.py` — `ToolSpec` + callables (`SafetyClass.READ_ONLY`, `idempotent=True`)
- `brain/<domain>/agent.py` — `RunContext` + `ToolExecutor` + `MemoryBundle` + `emit_runtime_decision`
- `brain/decisions/namespace.py` — register `a.b.c` decision keys
- `brain/cli/<domain>_cmd.py` + register in `brain/cli/__init__.py`

See also: §13 (Kernel OS-Layer) in this guide.

### E) Add an LLM-directed kernel agent with deterministic fallback

Follow **Path D** in [add-new-agent-guide.md](add-new-agent-guide.md):
- Add `TOOL_SCHEMAS` + `TOOL_SCHEMA_NAME_MAP` alongside `TOOL_SPECS` (provider-safe names)
- Implement `_run_with_llm` (tool-calling loop + JSON synthesis) and `_run_deterministic` (fallback)
- Add `brain/<domain>/prompts.py` with `SYSTEM_PROMPT`

See `brain/meeting/` as the canonical reference.

### F) Add a multi-sub-agent deterministic pipeline

Follow **Path E** in [add-new-agent-guide.md](add-new-agent-guide.md):
- Map stages → typed contracts → individual sub-agent files → orchestrator
- Each stage calls `emit_runtime_decision`; `to_summary()` on the result for `--json` output

See `brain/marketing/` as the canonical reference.

### G) Use AgenticRuntime for a goal-directed agent

Follow **Path F** in [add-new-agent-guide.md](add-new-agent-guide.md):
- Register tools in `ToolRegistry`; configure `ModelRouter` if needed
- Call `AgenticRuntime().run(goal, ctx)` — the loop handles plan/execute/critique automatically

See §14 (AgenticRuntime) in this guide.

### C) Generate an ADK builder scaffold (`sb agents build-adk`)

Use this when you want a full multi-agent builder team package (blueprint,
role prompts, ADK Python scaffold, and smoke tests) in one command.

```bash
sb agents build-adk "Design the best multi-agentic AI agent builder for SecondBrain using ADK."
```

Optional flags:

- `--name <slug>` override generated bundle name.
- `--output-dir <path>` choose where bundle is written (default:
  `vault/05_playbooks/agent_builders/<slug>`).
- `--dry-run` preview generated files without writing.
- `--check-runtime` validate ADK imports before scaffold creation.
- `--force` overwrite existing scaffold files.

Generated bundle contents:

- `blueprint.json` typed role/stage contract
- `blueprint.md` architecture + policy/evaluation plan
- `adk_team.py` ADK pipeline scaffold (Sequential + optional Parallel stage)
- `test_adk_team.py` local smoke checks for generated artifacts
- `prompts/*.prompt.yaml` role-specific prompt files

---

## 4. Custom Chat Tools

Chat tools are registered in `AgentToolRegistry` (`brain/agent/tools.py`) as `ToolSpec`.

### `ToolSpec` and handler contract

```python
from brain.agent.tools import ToolSpec

ToolSpec(
    name="example_tool",
    description="Short, concrete description for the model.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
        },
        "required": ["query"],
    },
    fn=handler,  # (dict[str, Any]) -> dict[str, Any]
)
```

Handler expectations:
- Input: `dict[str, Any]`
- Output: `dict[str, Any]`
- Signal failure with `"error"` key.

### Registering tools

- Core tools: directly in `brain/agent/tools.py` (`_register_tools`).
- Modular tools: `brain/agent/tools_*.py` modules via `register_*_tools(registry)`.

### Write tools and permission gating

Mark write-capable tools explicitly:

```python
registry._write_tools.add("my_write_tool")
```

Runtime behavior:
- `ask`: write tools require confirmation.
- `plan`: write tools blocked.
- `auto_edit`: write tools allowed.
- `bypass`: all allowed.

Special case:
- `http_request` is dynamically treated as read/write:
  - `GET|HEAD|OPTIONS`: read behavior
  - `POST|PUT|PATCH|DELETE`: write behavior

### Web-conditional tools

`available_tool_schemas(web_mode)` hides `web_search` when web mode is `off`.

---

## 5. Modular Tool Sets

Available sets are defined in `AgentToolRegistry.AVAILABLE_TOOL_SETS`.

### Built-in sets

| Set | Module | Tools |
|---|---|---|
| `code` | `brain/agent/toolsets/code.py` | `read_file`, `list_directory`, `write_file`, `edit_file`, `analyze_code` |
| `git` | `brain/agent/toolsets/git.py` | `git_status`, `git_diff`, `git_log`, `git_commit` |
| `projects` | `brain/agent/toolsets/projects.py` | `create_project`, `update_project`, `project_status` |
| `research` | `brain/agent/toolsets/research.py` | `summarize_document`, `compare_sources`, `generate_report` |
| `browser` | `brain/agent/toolsets/browser.py` | `browser_run_flow` |
| `http` | `brain/agent/toolsets/http.py` | `http_profile_request`, `openapi_invoke` |
| `mcp` | `brain/agent/toolsets/mcp.py` | `mcp_list_capabilities`, `mcp_list_tools`, `mcp_call_tool`, `mcp_read_resource`, `mcp_get_prompt`, `mcp_compile_resource`, cached `mcp_<server>_<tool>` aliases |
| `sandbox` | `brain/agent/toolsets/sandbox.py` | `sandbox_run_code` |
| `connectors` | `brain/agent/toolsets/connectors_ext.py` | `github_list_pull_requests`, `github_list_issues`, `jira_search_issues`, `sentry_list_issues`, `calendar_list_events`, `email_search_messages`, `chat_send_message`, `tasks_list_items`, `tasks_create_item` |
| `analytics` | `brain/agent/toolsets/analytics.py` | `duckdb_query` |
| `eval` | `brain/agent/toolsets/eval_ext.py` | `eval_regression_suite` |
| `extract` | `brain/agent/toolsets/extract_ext.py` | `extract_document`, `extract_table_data` |
| `testing` | `brain/agent/toolsets/testing.py` | `run_tests` |
| `workflow` | `brain/agent/toolsets/workflow.py` | `run_shell`, `http_request`, `schedule_task` |
| `travel` | `brain/agent/toolsets/travel.py` | `travel_cognitive`, `travel_create_goal`, `travel_generate_plans`, `travel_simulate`, `travel_recommend`, `travel_book`, `travel_list_goals`, `travel_list_intents`, `travel_list_decisions`, `travel_get_goal`, `travel_monitor`, `travel_list_preferences`, `travel_kg_seed`, `travel_kg_query`, `travel_midway_stays`, `travel_answer_query`, `travel_semantic_preview` |

Core tools are always present (`local_search`, `open_loops`, `list_agent_profiles`, `get_context_pack`, `web_search`, `ingest_path`), independent of modular set selection. `get_context_pack` now returns the compatibility JSON context-pack view (`context_pack.v1_compat`) backed by the same compiled runtime path as `sb pack`.

### External tool set notes

- `browser_run_flow` supports a local Playwright path and an MCP proxy path (`mcp_server`, optional `mcp_tool`).
- `http_profile_request` and `openapi_invoke` read saved auth profiles from `state/auth_profiles.json`.
- MCP is mediated through `brain/mcp/`, which separates registry/discovery/policy/execution from the agent toolset surface.
- `mcp_list_capabilities` normalizes approved MCP tools, resources, and prompts into SecondBrain capability metadata.
- `mcp_list_tools` remains the tool-only view for chat loops that just need executable MCP tools.
- `mcp_call_tool`, `mcp_read_resource`, `mcp_get_prompt`, and `mcp_compile_resource` use the high-level MCP layer rather than calling raw transport primitives directly.
- Read-only MCP tools can also surface as cached first-class aliases such as `mcp_demo_search_notes` when they are governance-pinned or already scoring strongly from prior usage.
- Alias synthesis is cache-only and startup-safe: the registry will not hit remote MCP discovery just to materialize those first-class tool names.
- MCP aliases still route through the same policy, tracing, approval, scoring, and governance layers as `mcp_call_tool`.
- `sandbox_run_code` stores scripts and captured artifacts under `out/sandbox/<run_id>/`.
- `duckdb_query` supports source URIs in the form `csv:/path.csv`, `parquet:/path.parquet`, and `sqlite:/path.db#table`.
- `eval_regression_suite` writes a JSON report to `out/evals/<suite_name>.json`.
- `extract_document` can parse local files or fetch HTML/PDF URLs before extracting content.

### Saved auth profiles

Use connector auth profiles to avoid hardcoding headers or tokens into tool calls:

```bash
sb connectors auth-set github \
  --base-url https://api.github.com \
  --token-env GITHUB_TOKEN \
  --header Accept=application/vnd.github+json

sb connectors auth-list
sb connectors auth-show github
sb connectors auth-test github /user
sb connectors auth-delete github
```

The HTTP/OpenAPI and SaaS connector tool sets reuse the same saved profile format. Read-oriented HTTP methods such as `GET` remain read-like for permission gating; mutating methods continue to require write approval.

### Create a new tool set

1. Add module: `brain/agent/toolsets/<setname>.py` with `register_<setname>_tools(registry)`.
2. Add `<setname>` to `AgentToolRegistry.AVAILABLE_TOOL_SETS`.
3. Wire import/call in `_register_tools()` under the set check.
4. Optionally add set to profile `tool_sets`.
5. Add tests (`tests/test_tools_cli.py` style checks for filtering/availability).

### CLI usage

```bash
sb tool-sets --json
sb chat --tool-set code --tool-set git
sb tools --tool-set code --json
sb chat --tool-set mcp
sb chat --tool-set connectors --tool-set http --tool-set analytics --tool-set extract
```

---

## 6. Skill Packs

Skills are YAML-defined runtime aliases for existing tools; no Python changes required.

### Structure

```text
skills/
  my-skill/
    skill.yaml
    SKILL.md   # optional
```

### `skill.yaml` alias format

```yaml
name: my-skill
description: Workflow shortcuts
tools:
  - name: quick_status
    use: git_status
    description: Repo status shortcut
  - name: fast_ingest
    use: ingest_path
    defaults:
      path: vault/00_inbox
```

Notes:
- `tools` entries can be simple strings for discovery, but runtime alias binding needs mapping entries with `name` + `use`.
- `defaults` are merged first; runtime args override defaults.
- Required fields in target schema are automatically relaxed when filled by defaults.
- Alias names are normalized into `skill_<skill>_<tool>` and deduplicated.
- Write aliases inherit write gating from target tools.

### Discovery and resolution

`resolve_skill_roots()` resolution order:
1. Explicit `--skill-root` (or list of roots)
2. Default `./skills`
3. `$CODEX_HOME/skills` only when `--include-codex-home-skills` / `--include-codex-home` is enabled

Duplicate roots are resolved by absolute path; first occurrence wins.

### Commands

```bash
sb skills list --path ./skills --json
sb chat --skill-root ./skills
sb tools --skill-root ./skills --json
```

---

## 7. Sub-Agents

Sub-agents are isolated agent runs managed by `SubAgentRegistry` (`brain/agent/subagent.py`).

### Enable in chat

```bash
sb chat --subagents
```

This adds tools:
- `spawn_subagent`
- `check_subagent`
- `run_agent_team`

### Lifecycle

`pending -> running -> completed|failed|cancelled`

### Config model

`SubAgentConfig` fields:
- `name`, `task`
- `agent_type` (profile key)
- `lane`
- `timeout_s`, `max_steps`, `top_k`
- `web_mode`, `think_level`
- `context` (extensible metadata)

### Team workflow

`run_agent_team` behavior:
1. Spawns planner and research agents in parallel.
2. Waits for both.
3. Spawns critic with planner/research outputs as input.
4. Returns merged summary + per-role status.

Fallback:
- If `planner|research|critic` profiles are missing, it falls back to default/first configured profile.

In-chat:

```text
/team Review this release plan for risks and gaps
```

---

## 8. Lane-Based Concurrency

Lanes are bounded thread pools (`brain/agent/lanes.py`) used by sub-agents.

### Default lanes

| Lane | Max Concurrent | Priority | Timeout |
|---|---:|---|---:|
| `default` | 3 | `NORMAL` | 300s |
| `research` | 2 | `NORMAL` | 600s |
| `fast` | 5 | `HIGH` | 300s |
| `background` | 1 | `LOW` | 300s |

### Custom lane config

```python
from brain.agent.lanes import LaneManager, LaneConfig, LanePriority

lanes = LaneManager(
    configs={
        "default": LaneConfig(name="default", max_concurrent=3),
        "heavy": LaneConfig(name="heavy", max_concurrent=1, priority=LanePriority.LOW, timeout_s=900),
    }
)
```

### Runtime stats

Use `get_all_stats()` for per-lane:
- `active`
- `completed`
- `failed`
- `avg_duration_ms`

Note:
- Priority is currently configuration metadata; execution is still lane-local thread pool scheduling.

---

## 9. LLM Providers

Provider abstractions are in `brain/providers/base.py`; registry/failover is in `brain/providers/__init__.py`.

### Built-in providers

| Provider key | Class | Env var | Default model |
|---|---|---|---|
| `openai` | `OpenAIResponsesProvider` | `OPENAI_API_KEY` | `gpt-5-mini` |
| `gemini` | `GeminiProvider` | `GOOGLE_API_KEY` | `gemini-2.0-flash` |
| `anthropic` | `AnthropicMessagesProvider` | `ANTHROPIC_API_KEY` | `claude-3-7-sonnet-latest` |
| `local` | `LocalEchoProvider` | none | `local-echo` |

### Create a custom provider

1. Implement `LLMProvider.generate(...) -> ProviderResult`.
2. Parse tool-calling into `ToolCall` when needed.
3. Register factory via `register_provider("my_provider", factory)` in `brain/providers/__init__.py`.

Minimal shape:

```python
from brain.providers.base import LLMProvider, ProviderResult

class MyProvider(LLMProvider):
    @property
    def name(self) -> str:
        return "my_provider"

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        return ProviderResult(text="ok")
```

### Failover chain behavior

`ProviderChain`:
- Tries providers in order.
- Skips providers in cooldown.
- Fails over on rate-limit/unavailable/most transient failures.
- Stops failover on non-retryable `ProviderError`.

CLI:

```bash
sb chat --failover
```

### Model discovery and runtime switching

```bash
sb models --provider openai --json
```

In chat:

```text
/models
/model gpt-5-mini
/provider gemini gemini-2.0-flash
```

### ModelRouter — tier-based routing for domain agents and AgenticRuntime

`brain/providers/router.py` adds a tier layer on top of `ProviderChain`, used by
`LLMPlanner`, `_AgenticCritic`, and `MeetingCopilotAgent`:

| Tier | Use | Default model | Providers |
|------|-----|---------------|-----------|
| `DEEP` | Planning, reasoning, generation | `claude-sonnet-4-6` | `["anthropic","openai","local"]` |
| `FAST` | Critique, extraction, episode summary | `claude-haiku-4-5-20251001` | `["anthropic","openai","local"]` |
| `FALLBACK` | Offline / dev | `LocalEchoProvider` | — |

```python
from brain.providers.router import ModelRouter

router = ModelRouter()
provider = router.for_planning()    # DEEP tier
provider = router.for_extraction()  # FAST tier
provider = router.for_critique()    # FAST tier
```

Override defaults in `~/.config/secondbrain/config.toml`:

```toml
[model_router]
fast_providers = ["anthropic", "openai"]
fast_model     = "claude-haiku-4-5-20251001"
deep_providers = ["anthropic", "openai"]
deep_model     = "claude-sonnet-4-6"
```

If the provider chain fails to initialise, `route()` silently falls back to
`LocalEchoProvider` and logs a warning.

---

## 10. Thinking and Reflection

Thinking controls reasoning depth (`brain/agent/thinking.py`).

### Levels

| Level | Token budget hint |
|---|---:|
| `off` | 0 |
| `low` | ~500 |
| `medium` | ~2000 |
| `high` | ~5000 |

CLI:

```bash
sb chat --think-level high
sb chat --think-level medium --reflect-every 3
```

In-chat:

```text
/think off
/think medium
```

### Reflection behavior

Reflection runs when:
- `think_level != off`, and
- periodic cadence is hit (`reflect_every > 0`), or
- tool errors were recorded.

Programmatic usage:

```python
from brain.agent.thinking import ThinkingManager, ThinkingConfig, ThinkLevel

mgr = ThinkingManager(ThinkingConfig(level=ThinkLevel.MEDIUM, reflect_every=3))
mgr.on_turn_start()
if mgr.should_reflect():
    prompt = mgr.get_reflection_prompt(messages=[], tool_results=[])
```

---

## 11. Callbacks and Observability

### Callback protocol and implementations

`brain/agent/callbacks.py` provides:
- `AgentCallbacks` protocol
- `NullCallbacks`
- `TerminalCallbacks`
- `CompositeCallbacks`
- `LoggingCallbacks`

Typical callback events:
- turn start/end
- tool call/result
- reflection
- response/stream chunks
- write confirmation request

### Custom callback example

```python
from brain.agent.callbacks import NullCallbacks

class MetricsCallbacks(NullCallbacks):
    def __init__(self):
        self.tool_calls = 0
    def on_tool_call(self, name, arguments):
        self.tool_calls += 1
```

### Observability layers

- `EventLog` (`brain/state/event_log.py`): chat sessions/messages, tool calls, and canonical events.
- `GLOBAL_METRICS` (`brain/obs/metrics.py`): in-process counters/timings.
- `span(...)` (`brain/obs/tracing.py`): lightweight tracing spans.
- `log_event(...)` (`brain/obs/logging.py`): structured event output with correlation IDs.

`ActionGateway` uses metrics/tracing/logging around capability invocations.

---

## 12. Orchestrator Capabilities

The orchestrator path is deterministic task graph execution (separate from interactive chat).

### Built-in capabilities

From `brain/adapters/registry.py`:

| Capability | Read-only | Purpose |
|---|---|---|
| `filesystem_read` | yes | Read local files/dirs |
| `vault_search` | yes | Hybrid retrieval |
| `graph_query` | yes | Query graph nodes |
| `decision_lookup` | yes | List decision records |
| `ingest` | no | Ingest path into index |

### Task graph flow

```bash
sb tasks plan "Goal"
sb tasks approve <task_graph_id>
sb tasks run <task_graph_id>
sb tasks status <task_graph_id>
```

Shortcut commands:
- `sb plan`
- `sb approve`
- `sb run`
- `sb status`

### Add a custom capability

1. Register capability in `AdapterRegistry._register_defaults()`.
2. Add allowlist entry in `GuardrailPolicy.allowed_capabilities`.
3. If read-only, also add to `read_only_capabilities` when appropriate.
4. Wire capability in `OrchestratorRuntime._capability_dispatch()`.
5. Add tests for policy and execution path.

---

## 13. Kernel OS-Layer

The kernel (`brain/kernel/`) is the shared execution substrate used by chat, AgenticRuntime, and all domain agents.

### Core types

| Class | File | Purpose |
|-------|------|---------|
| `RunContext` | `kernel/run_context.py` | Per-request state: `run_id`, `trace_id`, `session_id`, `SafetyMode`, `RunBudget` |
| `RunBudget` | `kernel/run_context.py` | Bounded execution: `max_tool_calls`, `max_cost_usd_cents`; tracks `remaining_tool_calls()` |
| `SafetyMode` | `kernel/run_context.py` | `NORMAL` / `SAFE` / `STRICT` — gates what `ToolPolicy` allows |
| `ToolSpec` | `kernel/contracts.py` | Tool declaration: `name`, `description`, `parameters`, `safety_class`, `idempotent` |
| `ToolResult` | `kernel/contracts.py` | `ok`, `data`, `error`, `error_code` |
| `SafetyClass` | `kernel/contracts.py` | `READ_ONLY` < `IDEMPOTENT_WRITE` < `DESTRUCTIVE` |
| `ToolRegistry` | `kernel/tooling/registry.py` | Central tool catalog; `register()`, `lookup()`, `list_tools()` |
| `ToolExecutor` | `kernel/tooling/executor.py` | 6-step pipeline: lookup → policy → budget → call → retry → emit |
| `ToolPolicy` | `kernel/tooling/permissions.py` | `normal()` / `safe_mode()` / `strict_mode()` — evaluates `PolicyDecision` before every tool call |
| `MemoryBundle` | `kernel/memory.py` | `working` (in-process), `episodic` (SQLite), `durable` (SQLite long-term) |

### Creating a `RunContext`

```python
from brain.kernel.run_context import RunContext, RunBudget, SafetyMode

ctx = RunContext.create(
    agent_name="my_agent",
    intent="summarise vault",
    budget=RunBudget(max_tool_calls=10, max_cost_usd_cents=100),
    safety_mode=SafetyMode.SAFE,
)
```

### Registering and executing a tool

```python
from brain.kernel.contracts import ToolSpec, SafetyClass
from brain.kernel.tooling.registry import ToolRegistry
from brain.kernel.tooling.executor import ToolExecutor

registry = ToolRegistry()
registry.register(ToolSpec(
    name="vault_read",
    description="Read a vault file",
    parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    safety_class=SafetyClass.READ_ONLY,
    idempotent=True,
    fn=lambda args: {"content": open(args["path"]).read()},
))

executor = ToolExecutor(registry)
result = executor.execute(ctx, "vault_read", {"path": "vault/README.md"})
print(result.ok, result.data)
```

### MemoryBundle usage

```python
from brain.kernel.memory import MemoryBundle

mem = MemoryBundle()
mem.working.set("current_plan", "summarise open loops")
mem.episodic.store(key="run.summary", value={"done": True})
entry = mem.episodic.retrieve(key="run.summary")
```

### Kernel CLI

```bash
sb kernel info                         # capabilities + registered namespaces
sb kernel info --json
sb kernel namespaces                   # all registered decision namespaces
sb kernel tools                        # all tool specs
sb kernel tools --safety read_only     # filter by safety class
sb kernel tools --agent meeting_copilot --json
```

---

## 14. AgenticRuntime — Planner→Executor→Critic

`AgenticRuntime` (`brain/agent/agentic.py`) decomposes a natural-language goal into a
plan, executes tool steps against the kernel `ToolExecutor`, then critiques and repairs
the result — with bounded iteration.

### Lifecycle

```
goal
 │
 ├─ LLMPlanner (DEEP model) → Plan(steps, depends_on, success_criteria)
 │
 ├─ for iteration in range(1, max_iterations+1):
 │    _execute_plan  → list[StepArtifact]
 │    _AgenticCritic (FAST model) → Critique(passed, failures, repair_steps)
 │    if critique.passed: break
 │
 ├─ _synthesize → final_answer  (deterministic join, no LLM)
 └─ EpisodicMemory.store(key="agentic.<run_id>")
```

Repair is bounded: at iteration ≥ 2, `passed = True` regardless of failures (guarantees termination).

### Python API

```python
from brain.agent.agentic import AgenticRuntime
from brain.kernel.run_context import RunContext

ctx = RunContext.create(agent_name="agentic", intent=goal)

# Optional: enable dry-run (plan only, no tool calls)
ctx.metadata["dry_run"] = True

runtime = AgenticRuntime(tool_registry=registry)
record = runtime.run(goal, ctx)

print(record.plan.steps)       # list[PlanStep]
print(record.artifacts)        # list[StepArtifact]
print(record.critique.passed)  # bool
print(record.final_answer)     # str
print(record.iterations)       # int — actual loop count
```

### `AgenticRunRecord` fields

| Field | Type | Notes |
|-------|------|-------|
| `run_id` | `str` | auto `ag_<hex12>` |
| `goal` | `str` | original goal string |
| `plan` | `Plan` | generated plan with steps |
| `artifacts` | `list[StepArtifact]` | per-step outputs |
| `critique` | `Critique` | passed flag + failures + repair_steps |
| `final_answer` | `str` | deterministic synthesis |
| `episode_summary` | `str` | stored to EpisodicMemory |
| `total_tokens` | `int` | always 0 (not yet measured) |
| `wall_ms` | `int` | wall-clock time |
| `dry_run` | `bool` | whether dry_run was active |
| `iterations` | `int` | actual loop count reached |

### REPL commands

In `sb chat`:

| Command | Action |
|---------|--------|
| `/plan <goal>` | Run `LLMPlanner`, print plan table — no tool calls |
| `/run` | Execute last `/plan` via `AgenticRuntime` |
| `/why` | Show last `Critique`: passed/failed + repair steps |
| `/context` | Show `ContextPackCompiler` output + token counts |
| `/trace [run_id]` | Print OTEL correlation timeline |
| `/eval [suite]` | Run eval suite inline; show scorecard |

```text
> /plan Summarise all open loops in vault/ grouped by owner
> /run
> /why
> /trace
```

### PromptRegistryV2

Key prompts used by AgenticRuntime:

| ID | Role |
|----|------|
| `planner.llm.system` | System prompt for `LLMPlanner` DEEP call |
| `planner.llm.user` | User-side plan request template |
| `planner.llm.repair` | Repair prompt on JSON parse failure |
| `agentic.critic.system` | System prompt for `_AgenticCritic` FAST call |

Inspect / promote prompts:

```bash
sb prompts list --tag planner
sb prompts show planner.llm.system
sb prompts render planner.llm.user --vars '{"goal":"Find open loops","available_tool_ids_json":"[]"}'
sb prompts promote planner.llm.system --tag production
```

### OTEL spans emitted per `run()`

| Span | Key attributes |
|------|----------------|
| `agentic.run` | `goal`, `run_id`, `dry_run`, `iteration`, `wall_ms`, `passed` |
| `agentic.plan` | (inherits trace_id) |
| `agentic.execute.<N>` | (inherits trace_id) |
| `agentic.critique.<N>` | (inherits trace_id) |

```bash
sb traces correlation --session-id <id> --json
sb trace <run_id>
```

---

## 15. Domain Agents — Meeting and Marketing

### MeetingCopilotAgent (`brain/meeting/`)

v1.1 kernel-native agent with LLM tool-calling loop and deterministic fallback.

**Architecture:**
- LLM path: up to 8 tool-call turns + JSON synthesis turn (uses `MEETING_TOOL_SCHEMAS` for provider-safe schema)
- Fallback: sequential deterministic 5-tool regex/keyword pipeline (always runs if LLM unavailable)
- 5 READ_ONLY tools: `extract_action_items`, `extract_participants`, `identify_risks`, `extract_decisions`, `generate_followups`
- Decision records: `support.meeting.extract`, `support.meeting.followup`

**CLI:**

```bash
# Deterministic path (no API key needed)
sb meeting extract --text "Alice: fix auth by Friday. Bob: deploy Monday."

# LLM-directed path (better quality)
sb meeting extract --text "..." --provider anthropic

# From transcript file
sb meeting extract path/to/retro.txt --provider anthropic --json

# JSON output for scripting
sb meeting extract --text "..." --json | jq '.action_items[]'
```

**Retrieve decision records:**

```bash
sb decisions list --key support.meeting.extract
sb decisions list --key support.meeting.followup
```

**Python API:**

```python
from brain.meeting.agent import MeetingCopilotAgent

agent = MeetingCopilotAgent()          # lazy provider chain
result = agent.run(transcript_text)
print(result.action_items)
print(result.risks)
```

### MarketingAgent (`brain/marketing/`)

8 deterministic sub-agents in a fixed pipeline — no LLM calls, fully reproducible.

**Pipeline stages:**

| Stage | Sub-agent |
|-------|-----------|
| 1 | `BriefExtractor` |
| 2 | `AudiencePlanner` |
| 3 | `OfferEligibility` |
| 4 | `CreativeStudio` |
| 5 | `PolicyGuard` |
| 6 | `ExperimentDesigner` |
| 7 | `ExecutionPlanner` |
| 8 | `Evaluator` |

Each stage emits a `RuntimeDecisionRecord`; 6+ records per run stored to the decisions catalog.

**CLI:**

```bash
# Generate a campaign plan
sb marketer plan "Alert BOM-DEL searchers about 20% price drop. Push then email after 1h."

# Evaluate brief with simulated outcomes
sb marketer eval "Payment rescue for abandoned checkout." --simulate

# Run 3 canned demo campaigns
sb marketer demo

# JSON output / save to file
sb marketer plan "..." --json
sb marketer plan "..." --out /tmp/campaign.json
```

**Retrieve decision records:**

```bash
sb decisions list --key mkt.guardrail.evaluation
```

**Python API:**

```python
from brain.marketing.orchestrator import MarketingAgent

agent = MarketingAgent()
result = agent.run("Alert BOM-DEL searchers about 20% price drop.")
print(result.to_summary())
```

---

## 16. Permission Modes and Guardrails

Permission model spans both chat tools and orchestrator capabilities.

### Permission modes

| Mode | Behavior |
|---|---|
| `ask` | writes require confirmation |
| `plan` | writes blocked |
| `auto_edit` | local writes allowed without confirmation |
| `bypass` | bypasses policy checks |

Chat:

```bash
sb chat --permission-mode ask
```

Orchestrator:

```bash
sb run <task_graph_id> --permission-mode plan
```

### Policy rules

`PolicyRule` fields:
- `effect`: `deny|ask|allow`
- `capability_pattern`
- `args_pattern`

Evaluation order:
1. `deny`
2. allowlist + blocked terms
3. mode checks (`plan` blocks writes)
4. `ask` rules / default ask confirmation
5. `allow`

### Blocked terms

Default blocked terms in `GuardrailPolicy`:
- `delete`
- `exfiltrate`
- `drop table`
- `rm -rf`
- `api_key`
- `secret`

### Sensitive capabilities and consent

`ActionGateway` can enforce consent for sensitive capabilities (default: `ingest`, `shell_exec`, `file_write`) using `ConsentStore`.

### Inspect and validate policy from CLI

```bash
sb permissions
sb permissions --check ingest --args-json '{"path":"vault"}'
sb permissions --check ingest --args-json '{"path":"vault"}' --confirm-write --json
```

---

## 17. Research Workflows

Research workflows live under `brain/research/`.

### Daily brief (`sb research brief`)

Pipeline in `brain/research/brief.py`:
1. fetch sources (web/local)
2. normalize + deduplicate
3. cluster into 5 charter-ranked themes
4. generate 5 executive bullets
5. compute delta vs previous brief (if available)
6. save markdown artifact

Examples:

```bash
sb research brief --daily
sb research brief --sources "https://feed.example.com/rss,vault/00_inbox"
sb research brief --charter agents --charter privacy
sb research brief --json
```

### Paper-to-prototype (`sb research prototype`)

Pipeline in `brain/research/prototype.py`:
1. read source (URL/file)
2. extract core algorithm
3. analyze stack fit for SecondBrain modules
4. generate spike plan
5. save analysis
6. optional scaffold generation (`README.md`, `plan.md`, `main.py`, `test_spike.py`)

Examples:

```bash
sb research prototype https://example.com/paper --name my-spike
sb research prototype paper.md --scaffold
sb research prototype paper.md --json
```

### Research config

```yaml
research:
  sources: ["https://feeds.example.com/ai.rss", "vault/00_inbox"]
  charters: ["agents", "eval", "martech", "travel tech", "privacy"]
  max_items_per_run: 25
  enable_web: true
  briefs_dir: vault/05_playbooks/briefs
  prototypes_dir: vault/05_playbooks/prototypes
  spikes_dir: experiments/spikes
```

### Add a new workflow

1. Add/extend models in `brain/research/models.py`.
2. Implement builder in new module under `brain/research/`.
3. Add CLI command under `research_app` in `brain/cli/__init__.py`.
4. (Optional) add chat slash command in `brain/chat/repl.py`.
5. Add tests in `tests/test_research.py`.

---

## 18. End-to-End Walkthrough

Build a code-review-focused agent from scratch.

### Step 1: Define profile

`~/.config/secondbrain/config.yaml`:

```yaml
agents:
  profiles:
    code_reviewer:
      description: "Deep code review with git + tests"
      think_level: high
      web_mode: off
      top_k: 8
      max_steps: 12
      timeout_s: 180
      lane: default
      tool_sets: ["code", "git", "testing", "research"]
```

Verify:

```bash
sb agents list
sb tool-sets --json
```

### Step 2: Add skill aliases (no code changes)

Create `skills/code-review/skill.yaml`:

```yaml
name: code-review
description: Code review shortcuts
tools:
  - name: review_diff
    use: git_diff
  - name: run_suite
    use: run_tests
    defaults:
      timeout_s: 180
  - name: save_review
    use: generate_report
    defaults:
      output_path: 03_decisions/code_reviews/latest.md
```

Check loading:

```bash
sb skills list --path ./skills --json
sb tools --tool-set code --tool-set git --tool-set testing --tool-set research --skill-root ./skills --json
```

### Step 3: Start reviewer session

```bash
sb chat --agent-profile code_reviewer --skill-root ./skills --permission-mode ask
```

Suggested prompt:

```text
Review the current diff for correctness, security, and test gaps.
Use git_diff, analyze_code, run_tests, and generate_report.
```

### Step 4: (Optional) team workflow

```bash
sb chat --agent-profile code_reviewer --subagents --skill-root ./skills
```

In chat:

```text
/team Review this change set for security, performance, and maintainability
```

### Step 5: Operate safely

- Keep `--permission-mode ask` for review flows with write tools.
- Use `sb permissions` to validate policy behavior.
- Use `sb diff` before/after to inspect changes.

---

## 19. Testing

### Common testing patterns in this repo

- CLI behavior: `typer.testing.CliRunner` (`tests/test_tools_cli.py`, `tests/test_skills_cli.py`).
- Tool handler unit tests: direct function calls (`tests/test_tools_code.py`, `tests/test_tools_git.py`).
- Policy precedence and modes: `tests/test_policy_modes.py`, `tests/test_permissions_cli.py`.
- Provider parsing: `tests/test_providers_runtime.py`.
- Sub-agent lifecycle/concurrency: `tests/test_subagent_registry.py`, `tests/test_event_log_concurrency.py`.
- Research workflow shape/artifacts: `tests/test_research.py`.
- Kernel OS-layer: `tests/test_kernel_run_context.py`, `tests/test_kernel_contracts.py`, `tests/test_kernel_tooling.py`, `tests/test_kernel_memory.py` (100 tests total).
- Kernel CLI: `tests/test_kernel_cli.py` (13 tests; `sb kernel info/namespaces/tools`).
- MeetingCopilotAgent v1.1: `tests/test_meeting_copilot.py` (44 tests: LLM path, fallback, tool calls, decisions, memory).
- MarketingAgent: `tests/test_marketer_models.py` (23 unit) + `tests/test_marketer_e2e.py` (28 E2E) = 51 total.
- AgenticRuntime eval: `tests/evals/suite_agentic.py` (15 goal cases: dry-run, tool exec, depends_on ordering, critique pass/fail/repair, budget exhaustion, `LocalEchoProvider` fallback).

### Fixtures

From `tests/conftest.py`:
- `temp_dir`
- `test_vault`
- `test_state_dir`
- `test_env` (isolated `SB_VAULT_DIR` + `SB_STATE_DIR`)

### Run tests

```bash
# Full suite (excluding known-broken)
make test

# Kernel + meeting suites
make test-kernel
make test-meeting

# Marketing suite
make test-marketer

# AgenticRuntime eval suite
.venv/bin/python -m pytest tests/evals/suite_agentic.py -q

# Combined kernel + meeting + agentic
.venv/bin/python -m pytest tests/test_kernel_*.py tests/test_meeting_copilot.py tests/evals/suite_agentic.py -q

# Focused suites
.venv/bin/python -m pytest tests/test_tools_cli.py -v
.venv/bin/python -m pytest tests/test_policy_modes.py -v
.venv/bin/python -m pytest tests/test_research.py -v

# Environment + dependency checks
sb doctor
```

> **Note:** Tests run in parallel by default (pytest-xdist configured in `pyproject.toml`).

---

## 20. Reference

### Key file index

| Area | Files |
|---|---|
| Profile/config | `brain/config.py`, `brain/agent/prompts.py` |
| Chat runtime | `brain/agent/harness.py`, `brain/chat/repl.py`, `brain/chat/session_store.py` |
| Chat tools | `brain/agent/tools.py`, `brain/agent/toolsets/code.py`, `brain/agent/toolsets/git.py`, `brain/agent/toolsets/projects.py`, `brain/agent/toolsets/research.py`, `brain/agent/toolsets/testing.py`, `brain/agent/toolsets/workflow.py` |
| Skills | `brain/skills/discovery.py` |
| Sub-agents/lanes | `brain/agent/subagent.py`, `brain/agent/lanes.py` |
| Providers | `brain/providers/base.py`, `brain/providers/__init__.py`, `brain/providers/openai_responses.py`, `brain/providers/gemini_rest.py`, `brain/providers/anthropic_messages.py`, `brain/providers/model_catalog.py` |
| **ModelRouter** | **`brain/providers/router.py`** |
| Policies/guardrails | `brain/policies/engine.py`, `brain/policies/guardrails.py` |
| Orchestrator/capabilities | `brain/tasks/model.py`, `brain/tasks/planner.py`, `brain/orchestrator/runtime.py`, `brain/orchestrator/action_gateway.py`, `brain/adapters/registry.py` |
| **Kernel OS-layer** | **`brain/kernel/run_context.py`, `brain/kernel/contracts.py`, `brain/kernel/memory.py`, `brain/kernel/tooling/registry.py`, `brain/kernel/tooling/executor.py`, `brain/kernel/tooling/permissions.py`** |
| **AgenticRuntime** | **`brain/agent/agentic.py`, `brain/tasks/llm_planner.py`, `brain/tasks/model.py`, `brain/prompts/registry.py`, `brain/chat/commands/agentic_cmds.py`** |
| **MeetingCopilotAgent** | **`brain/meeting/agent.py`, `brain/meeting/tools.py`, `brain/meeting/prompts.py`** |
| **MarketingAgent** | **`brain/marketing/orchestrator.py`, `brain/marketing/models.py`** |
| **Gateway runtime** | **`brain/agent_runtime/runner.py`, `brain/agent_runtime/prompt.py`, `brain/agent_runtime/tools.py`, `brain/agent_runtime/policy.py`** |
| **Live audio capture** | **`brain/capture/audio.py`, `brain/capture/transcriber.py`, `brain/capture/session.py`, `brain/capture/vault_writer.py`** |
| Decision layer | `brain/decisions/spec.py`, `brain/decisions/resolver.py`, `brain/decisions/namespace.py`, `brain/decisions/records.py` |
| Observability/state | `brain/state/event_log.py`, `brain/obs/metrics.py`, `brain/obs/tracing.py`, `brain/obs/logging.py` |
| Research | `brain/research/brief.py`, `brain/research/prototype.py`, `brain/research/models.py`, `brain/research/sources.py` |
| Tests | `tests/test_agent_profiles.py`, `tests/test_tools_cli.py`, `tests/test_skills_runtime.py`, `tests/test_policy_modes.py`, `tests/test_research.py`, `tests/test_kernel_*.py`, `tests/test_meeting_copilot.py`, `tests/test_marketer_*.py`, `tests/evals/suite_agentic.py` |

### CLI quick reference

```bash
# Profiles and tools
sb agents list
sb tool-sets --json
sb tools --permission-mode ask --web auto --json

# Chat
sb chat --agent-profile researcher --think-level high --reflect-every 3
sb chat --failover --subagents --permission-mode ask
sb chat --tool-set code --tool-set git --skill-root ./skills

# Governance
sb permissions
sb permissions --check ingest --args-json '{"path":"vault"}'
sb context subsystems --json
sb context find "orchestrator runtime policy" --json
sb context suggest-agent "orchestrator runtime policy" --json
sb context drift --base-ref HEAD~1 --json
sb pack "Help me plan the next sprint" --json
sb pack "Help me plan the next sprint" --strict --json
sb export-pack "Help me plan the next sprint" --format json

# Task orchestration
sb tasks plan "Goal"
sb tasks plan "Goal" --strict
sb tasks approve <id>
sb tasks run <id>
sb tasks run <id> --strict
sb tasks status <id>

# Kernel
sb kernel info --json
sb kernel namespaces
sb kernel tools --safety read_only

# Meeting intelligence
sb meeting extract --text "..." --provider anthropic --json
sb meeting extract path/to/transcript.txt

# Marketing campaigns
sb marketer plan "Brief..." --json
sb marketer eval "Brief..." --simulate
sb marketer demo

# Agentic runtime (standalone)
sb agentic run "Goal..." --dry-run
sb trace <run_id>

# Decision records
sb decisions list --key support.meeting.extract
sb decisions list --key mkt.guardrail.evaluation

# Research
sb research brief --daily
sb research prototype <url-or-path> --scaffold

# Models and sessions
sb models --provider openai --json
sb sessions list --json
sb sessions show <session_id> --json
```

### Slash command quick reference (`sb chat`)

| Command | Purpose |
|---|---|
| `/plan <goal>` | Run `LLMPlanner`, print plan table (no tool calls — dry-run preview) |
| `/run` | Execute last `/plan` via `AgenticRuntime` |
| `/why` | Show last `Critique`: passed/failed + repair steps |
| `/context` | Show `ContextPackCompiler` output: injected packs + token counts |
| `/trace [run_id]` | Print OTEL correlation timeline for last (or given) run |
| `/eval [suite]` | Run eval suite inline; show scorecard |
| `/help [command]` | Show command list or detailed usage for one command |
| `/pack` | Show latest context pack JSON |
| `/open-loops` | Show open loops |
| `/agents` | List available profiles |
| `/agent <profile>` / `/profile <profile>` | Switch profile |
| `/provider [name] [model]` | Switch provider |
| `/models [provider]` | List provider models |
| `/model [--force] <name>` | Switch model |
| `/topk <n>` | Set retrieval depth |
| `/think <off|low|medium|high>` | Set thinking level |
| `/web on|off|auto` | Toggle web mode |
| `/mode <ask|plan|auto_edit|bypass>` | Set permission mode |
| `/permissions` | Show permission mode summary |
| `/tools` | Show current tool availability |
| `/memory <help\|list\|search\|show\|add\|edit\|merge\|delete\|pin\|unpin\|approve\|stats\|maintenance\|consolidate\|synthesize\|decay\|dedup\|working\|episodes\|events\|context\|export\|import>` | Governed memory operations directly in chat |
| `/team <task>` | Run multi-agent workflow |
| `/ingest <path>` | Ingest path |
| `/brief [sources...]` | Run daily brief |
| `/prototype <url-or-path> [slug]` | Run prototype workflow |
| `/build-adk <objective> [flags...]` | Generate ADK builder blueprint/scaffold |
| `/registry <list\|show\|set\|promote\|diff> ...` | Manage registry snapshots |
| `/release-flow <goal> [flags...]` | Plan/run release flow and evaluate release gate |
| `/registry-rollout <scope> --file <path> [flags...]` | Apply/promote registry rollout from chat |
| `/incident-flow <notes_or_path> [flags...]` | Triage incident notes into a task plan |
| `/failed-run-fix <task_graph_id> [flags...]` | Preview/apply resume strategy for failed runs |
| `/delegate-flow <goal> --to-agent <agent> [flags...]` | Configure A2A delegation metadata and optionally execute |
| `/weekly-ops-flow [flags...]` | Weekly operational health summary workflow |
| `/integrations [--type <type>] [--status <status>] [--limit <n>]` | List integration registry entries and due state |
| `/integration-sync <id_or_name> [--dry-run] [--force] [--yes]` | Trigger one integration sync from chat |
| `/integration-test [<id_or_name>\|--all] [--type <type>] [--status <status>] [--limit <n>] [--skip-sync] [--force]` | Run integration preflight checks + optional dry-run sync probe for one or many integrations |
| `/integration-sync-all [--due-only] [--dry-run] [--force] [--type <type>] [--limit <n>] [--yes]` | Trigger sync across active integrations from chat |
| `/automations <list|run|test|pause|resume|remove|cleanup|runs|failures|doctor|fix|fixes|health> ...` | Umbrella automation command surface in chat |
| `/automation-runs <integration_id_or_name> [--limit <n>]` | Show run history for one integration |
| `/automation-failures [--since <iso-ts>] [--type <type>] [--limit <n>]` | Show failed integration runs for triage |
| `/automation-pause [<integration_id_or_name>\|--all] [--type <type>] [--status <status>] [--dry-run] [--yes]` | Pause one or many automations from chat |
| `/automation-resume [<integration_id_or_name>\|--all] [--type <type>] [--status <status>] [--dry-run] [--yes]` | Resume one or many automations from chat |
| `/automation-remove <integration_id_or_name> [--delete-runs] [--dry-run] [--yes]` | Remove one automation registration from chat (or preview with `--dry-run`) |
| `/automation-remove --all [--type <type>] [--status <status>] [--delete-runs] [--dry-run] [--yes]` | Bulk remove matching automations from chat |
| `/automation-cleanup [--older-than-days <n>] [--orphan-runs-only] [--status <status>] [--integration <id>] [--limit <n>] [--dry-run] [--yes]` | Cleanup automation run history from chat |
| `/automation-doctor [--type <type>] [--limit <n>] [--max-stale-24h <n>] [--max-failing <n>]` | Diagnose automation health and suggest recovery commands |
| `/automation-fix [--type <type>] [--limit <n>] [--only <failing\|stale>] [--apply] [--write-sync] [--force] [--skip-tests] [--skip-runs] [--max-actions <n>] [--stop-on-error] [--retries <n>] [--yes]` | Preview/apply remediation actions for failing/stale automations |
| `/automation-fixes [--limit <n>] [--status <status>]` | Show automation remediation history and outcomes |
| `/automation-status [--type <type>] [--limit <n>] [--max-stale-24h <n>] [--max-failing <n>]` | Summarize integration automation freshness/failure health |
| `/status` | Session status |
| `/travel cognitive <query> [flags...]` | Multi-agent cognitive travel planner (Think→Plan→Act→Reflect with 13 sub-agents) |
| `/travel ask <query>` | Single-intent holistic travel planner |
| `/travel plan <dest> [--origin] [--dates] [--budget]` | Create goal + generate candidate plans |
| `/travel midway <origin> <dest>` | Road-trip midpoint hotel recommendations |
| `/sources` | Last-turn citations |
| `/diff` | Git diff |
| `/save` | Save transcript |
| `/exit` | Exit chat |
