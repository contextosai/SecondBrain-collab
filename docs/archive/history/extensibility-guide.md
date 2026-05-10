# Extensibility Guide

This guide shows how to add:

- new **agent profiles**
- new **chat tools**
- new **orchestrator capabilities**
- new **LLM providers**

It is written for the current code layout in `/opt/SecondBrain/brain`.

For a full contributor checklist with prompt-store templates, see [add-new-agent-guide.md](add-new-agent-guide.md).

## 1) Add a New Agent Profile

Agent profiles control defaults for thinking, retrieval depth, timeouts, and lane routing.

Where:

- `brain/config.py` (`AgentSettings`, `AgentProfileSettings`)
- `brain/cli/__init__.py` (`--agent-profile`)
- `brain/agent/tools.py` (`spawn_subagent`, `run_agent_team`)

Steps:

1. Add a new profile entry in `AgentSettings.profiles` in `brain/config.py`.
2. Set:
   - `think_level`
   - `web_mode`
   - `top_k`
   - `max_steps`
   - `timeout_s`
   - `lane`
3. Verify with:
   - `scripts/sb agents list`
   - `scripts/sb chat --agent-profile <name>`

Example config (`~/.config/secondbrain/config.yaml`):

```yaml
imports:
  - config.d/agents.yaml

agents:
  default_profile: default
  profiles:
    strategist:
      description: "Long-horizon planning"
      think_level: high
      web_mode: auto
      top_k: 10
      max_steps: 12
      timeout_s: 240
      lane: research

# Model alias registry — use resolve_model("alias") in code
models:
  aliases:
    default:    claude-sonnet-4-6
    fast:       claude-haiku-4-5-20251001
    powerful:   claude-opus-4-6
    embed:      BAAI/bge-small-en-v1.5
    embed-mini: all-MiniLM-L6-v2
```

You can keep large sections in `~/.config/secondbrain/config.d/*.yaml`; they are
auto-loaded and merged after the root config file.

Use `brain.config.resolve_model(alias)` anywhere you need to map a short
alias to a full model ID. Unrecognised aliases pass through unchanged, so
it is safe to use wherever a model string is expected.

## 2) Add a New Chat Tool

Chat tools are declared in `AgentToolRegistry`.

Where:

- `brain/agent/tools.py`
- `brain/agent/harness.py` (tool loop + logging)
- `brain/ingest/service.py` (shared ingest pipeline used by write tools)

Steps:

1. Add a `ToolSpec` in `_register_tools()` with:
   - `name`
   - `description`
   - JSON schema `parameters`
   - handler `fn`
2. Implement handler method:
   - input: `dict[str, Any]`
   - output: `dict[str, Any]` (return `"error"` for failures)
3. If it writes state, prefer delegating to a shared service (for ingest writes use `IngestService` + `IngestOptions`).
4. If it should be hidden when web is off, follow the `web_search` pattern in `available_tool_schemas`.
5. Add tests in `tests/test_chat_smoke.py` or a focused file.
6. Add or verify capability metadata in `contracts/registry/indriya_capabilities.yaml` so `sb tools --json` exposes the tool's normalized capability class, risk level, transport, and locality.

For graph-backed local identity or ownership tools, prefer adding them as a modular tool set under `brain/agent/toolsets/` and keep the canonical SQLite-backed service outside the agent layer. The `people` tool set is the current pattern: the runtime-facing tools live in `brain/agent/toolsets/people.py`, while canonical identity and linkage state lives in `brain/graph/people.py`.

Minimal pattern:

```python
self.tools["my_tool"] = ToolSpec(
    name="my_tool",
    description="Do X.",
    parameters={
        "type": "object",
        "properties": {"input": {"type": "string"}},
        "required": ["input"],
    },
    fn=self._my_tool,
)
```

Capability metadata is merged at runtime by `brain/agent/capability_registry.py`. Prefer the declarative registry for new tools unless the tool needs dynamic metadata (for example, MCP aliases or skill aliases).

## 2b) Add Runtime Skill-Tool Aliases (No Code Changes)

Skill packs can map alias tools to existing registry tools at runtime.

Where:

- `brain/skills/discovery.py` (parsing `skill.yaml`)
- `brain/agent/tools.py` (`AgentToolRegistry` dynamic registration)
- `brain/cli/__init__.py` (`sb chat --skill-root`, `sb tools --skill-root`)

Example `skills/runtime-demo/skill.yaml`:

```yaml
name: runtime-demo
description: Project-scoped tool aliases
tools:
  - name: profile_snapshot
    use: list_agent_profiles
  - name: quick_ingest
    use: ingest_path
    defaults:
      path: vault/
```

Then run:

```bash
scripts/sb tools --skill-root ./skills --json
scripts/sb chat --skill-root ./skills
```

Notes:
- Aliases are registered as `skill_<skill>_<tool>` names.
- `defaults` pre-fill target tool arguments.
- Write aliases inherit write gating (`ask` confirmation, `plan` block).

## 2c) Add a Workflow Skill Document

Workflow skill markdown files in `brain/skills/workflow/` provide documentation
and LLM-readable context for built-in CLI workflows. They are **not** code —
they describe contracts, inputs, and guardrails so agents can reason about the
available workflows.

Where:

- `brain/skills/workflow/*.md` — one file per workflow
- `brain/skills/discovery.py` — `load_workflow_skills()` loader
- `brain/skills/__init__.py` — exported symbol

File format (YAML frontmatter + markdown sections):

```markdown
---
name: my-workflow
description: One-line description shown in skill listing.
---

## Overview
...

## Inputs
- Required arg (required)
- Optional flag (optional)

## Execution Contract
1. Step one
2. Step two

## Guardrails
- Read-only by default
- Confirmation required for writes
```

To add a new workflow skill:

1. Create `brain/skills/workflow/<name>.md` with the format above.
2. Verify discovery:

```bash
.venv/bin/python -c "
from brain.skills.discovery import load_workflow_skills
skills = load_workflow_skills()
print([s.name for s in skills])
"
```

Existing workflow skills: `ingest`, `ask`, `pack`, `open-loops`,
`extract-decisions`, `travel-research`.

## 3) Add a New Orchestrator Capability

Capabilities are governed actions for task graphs (separate from chat tools).

Where:

- `brain/adapters/registry.py` (capability registration + execution)
- `brain/policies/guardrails.py` (allowlist)
- `brain/orchestrator/action_gateway.py` (enforcement + logging)
- `brain/tasks/planner.py` (task step `tool_requirements`)
- `brain/orchestrator/runtime.py` (capability dispatch map)

Steps:

1. Add a capability in `AdapterRegistry._register_defaults()` with:
   - unique name
   - `read_only` flag
   - description
   - handler
2. Implement handler in `AdapterRegistry`.
3. Add capability name to `GuardrailPolicy.allowed_capabilities`.
4. If task graphs should use it, add it to `TaskPlanner` step requirements and to `OrchestratorRuntime._capability_dispatch(...)`.
5. For write actions, verify behavior with `sb tasks run ... --yes` and without `--yes` (should block).
6. Use `sb tasks classify` (or `sb classify`) to inspect deterministic intent/template/risk signals before planning; `TaskPlanner` uses that template id to shape step titles/descriptions while keeping governed capability routing.
6a. Use `sb tasks plan --delegate-step <step_id>` to route selected planned steps through `a2a_delegate`. Add `--a2a-to-agent`, `--a2a-via local|adk`, `--a2a-agent-card`, and `--a2a-payload-json` to persist runtime delegation metadata directly at plan time.
7. Runtime task execution enforces compiled tool-surface manifests by default (`sb tasks run --compiled-controls`). Policy bundles can be scoped with `policy_dsl_v2.scope.risk_tiers` and `policy_dsl_v2.scope.intents` so only matching task risk/intent profiles activate. Use `--enforce-template-gates` on run/resume to enforce template-required approval gates even when no explicit bundle supplies them.
8. Use `sb tasks resume` to continue blocked/failed runs without re-executing completed steps; use `--from-step <step_id>` for targeted tail reruns or `--force-step <step_id>` for a single-step retry (mutually exclusive). Add `--dry-run` to preview execution without side effects.
9. Use `sb tasks status --json` to inspect lifecycle plus classifier metadata (`intent`, `template_id`, confidence, risk signals).
10. Use `sb tasks explain` (or `sb explain`) to inspect per-step runnable/blocked reasons (dependencies, policy decisions, approval gates, compiled tool-surface checks, and resolved `a2a_delegate` routing when applicable). Add `--next-only` to focus on the current runnable frontier. Use `--enforce-template-gates` to mirror template-gate runtime enforcement in explain output.
10a. Use `sb tasks status --json` to inspect lifecycle plus resolved `a2a_delegate` route snapshots on delegated steps.
11. Use `sb tasks policy` (or `sb policy`) to preview active policy bundles for a task graph after risk/intent scope filtering, including any missing template-required approval gates.
12. Use `sb tasks templates` (or `sb templates`) to inspect intent-task template catalog entries and risk-tier constraint hints.

## 3b) Runtime Contracts and Schemas

SecondBrain ships ContextOS-aligned contract files under:

- `contracts/contextos/context-pack.v1.schema.json`
- `contracts/contextos/compiler.v1.spec.json`
- `contracts/contextos/tool-manager.v1.schema.json`
- `contracts/contextos/orchestrator.v1.schema.json`
- `contracts/contextos/observability.v1.schema.json`

Typed envelope models are in:

- `brain/contracts/envelopes.py`

Use these envelopes for runtime boundaries (compiler output, tool manager calls, orchestrator responses) to keep payloads stable and machine-validated across modules.

`sb pack --compiled` uses `brain/context_packs/compiler.py` to emit the `CompilerOutputEnvelope` shape (compiled prompt, policy/tool/evidence manifests, runtime controls, and budget report).

## 3c) A2A Relay (Local + ADK)

SecondBrain uses a local SQLite-backed A2A queue by default:

- `sb a2a publish/consume/ack/nack/status/dlq/replay-dlq`
- `sb a2a card-upsert/cards`

You can optionally relay published messages to a remote ADK A2A agent without changing local queue semantics:

- `sb a2a publish ... --via-adk --agent-card <url>`

Notes:
- The local queue remains the source of truth.
- ADK relay is best-effort and reported in `adk_dispatch`.
- ADK relay requires `GOOGLE_API_KEY`, `google-genai`, and ADK A2A support (`google-adk[a2a]`).
- Use `sb a2a replay-dlq` to requeue failed messages (`--to-agent` override, `--delete` to clear replayed DLQ rows, `--dry-run` to preview without enqueue/delete, `--from-agent` / `--task` for targeted replay, and `--moved-since` / `--moved-before` for replay windows).
- Runtime `a2a_delegate` steps can be configured via task-graph metadata:

```json
{
  "a2a_delegate": {
    "to_agent": "researcher",
    "via": "adk",
    "agent_card": "https://example.com/.well-known/agent-card.json",
    "model": "gemini-2.0-flash",
    "payload": {"priority": "high"},
    "by_step": {
      "s1": {"via": "local"},
      "s3": {"via": "adk", "agent_card": "https://example.com/agent-card.json"}
    }
  }
}
```

## 4) Add a New LLM Provider

Where:

- `brain/providers/base.py` (`LLMProvider`, `ProviderResult`, `ToolCall`)
- `brain/providers/__init__.py` (`register_provider`, `make_provider`, failover chain)
- `brain/cli/__init__.py` (provider preflight checks)

Steps:

1. Implement a provider class that subclasses `LLMProvider`.
2. Return:
   - `ProviderResult(text=...)` for normal responses
   - `ProviderResult(tool_calls=[...])` for tool invocation steps
3. Register it with `register_provider("<name>", factory)` in `brain/providers/__init__.py`.
4. Add docs for env vars and model overrides.
5. Add smoke tests with a scripted provider pattern (`tests/test_chat_smoke.py`).

Minimal registration pattern:

```python
from .base import LLMProvider
from .my_provider import MyProvider

def _register_builtin_providers() -> None:
    if _PROVIDER_FACTORIES:
        return
    register_provider("my_provider", lambda model: MyProvider(model=model or "my-default-model"))
```

## 5) Add a New Sub-Agent Role in Team Workflows

Where:

- `brain/agent/tools.py` (`run_agent_team`)

Steps:

1. Add/adjust profile in config (`agents.profiles`).
2. Extend `team_spec` and role prompt logic in `run_agent_team`.
3. Ensure fallback behavior still works when specialized profiles are missing.
4. Add test coverage in `tests/test_agent_profiles.py`.

## 6) Required Safety + Reliability Checklist

Before merging changes:

1. `scripts/sb doctor` shows dependency and provider readiness.
2. Tool/capability outputs use structured dicts with explicit `"error"` on failure.
3. Write actions are either:
   - opt-in (explicit command), or
   - gated through `ActionGateway` confirmation.
4. Add/adjust tests.
5. Run:

```bash
.venv/bin/python -m pytest -q
```

## 7) Recommended Development Flow

```bash
# 1) implement feature
# 2) run targeted tests
.venv/bin/python -m pytest tests/test_chat_smoke.py -q

# 3) run broader checks
scripts/sb doctor
.venv/bin/python -m pytest -q
```

## 8) Add a New Research Workflow

The `brain/research/` module provides extensible research workflows.

Gemini-backed web search and ADK-dependent flows should reuse the shared setup guidance from the CLI readiness layer. In practice that means missing-key/runtime errors should point users to `scripts/sb-secrets set GOOGLE_API_KEY "..."` instead of inventing new setup wording in each tool path.

Where:

- `brain/research/models.py` — typed data models
- `brain/research/sources.py` — source fetching and normalization
- `brain/research/brief.py` — daily brief builder
- `brain/research/prototype.py` — paper-to-prototype builder
- `brain/config.py` — `ResearchSettings`
- `brain/cli/__init__.py` — CLI commands under `sb research`

To add a new workflow:

1. Define typed models in `brain/research/models.py`
2. Create a builder class (see `BriefBuilder` or `PrototypeBuilder` as templates)
3. Add a CLI command under `research_app` in `brain/cli/__init__.py`
4. Add tests in `tests/test_research.py`
5. Log events via `event_log.log_action(action_type="research_<name>", ...)`

Example: adding a "trend tracker" workflow:

```python
# brain/research/trends.py
class TrendTracker:
    def __init__(self, provider, event_log):
        ...
    def track(self, sources, timeframe) -> TrendReport:
        ...
```

```python
# brain/cli/__init__.py
@research_app.command("trends")
def research_trends(...):
    ...
```

## Related Files

- `brain/config.py`
- `brain/cli/__init__.py`
- `brain/agent/tools.py`
- `brain/agent/harness.py`
- `brain/agent/subagent.py`
- `brain/ingest/service.py`
- `brain/adapters/registry.py`
- `brain/orchestrator/action_gateway.py`
- `brain/orchestrator/runtime.py`
- `brain/tasks/planner.py`
- `brain/policies/guardrails.py`
- `brain/providers/base.py`
- `brain/providers/__init__.py`
- `brain/research/models.py`
- `brain/research/brief.py`
- `brain/research/prototype.py`
- `brain/research/sources.py`
