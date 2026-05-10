# brain/agent_sdk

Wraps `claude_agent_sdk.query()` with SecondBrain context injection, MCP auto-wiring, cost tracking, and a sync interface.

## Purpose

Run Claude Code agent tasks programmatically — with your vault as live context — without managing the `claude_agent_sdk` directly.

## Usage

```python
from brain.agent_sdk import SecondBrainRunner, readonly_config, research_config, coding_config

# Default: research mode
runner = SecondBrainRunner()
result = runner.run_sync("Summarise open loops in platform namespace")
print(result.text)
print(f"${result.cost_usd:.4f} | session={result.session_id}")

# Resume a previous session
result2 = runner.run_sync("Now find the relevant decisions", resume=result.session_id)

# Read-only vault search (no Bash, no writes)
runner = SecondBrainRunner(options=readonly_config())
result = runner.run_sync("What do my notes say about auth?")
```

### Hooks, subagents, fork, interactive (opt-in)

```python
from brain.agent_sdk import (
    SecondBrainRunner, research_config,
    load_claude_md_agents, default_hook_matchers,
)
from claude_agent_sdk.types import HookMatcher

async def my_post_hook(input_data, tool_use_id, ctx):
    # ... custom audit logic
    return {}

runner = SecondBrainRunner(
    options=research_config(interactive=True, with_subagents=True),
    enable_default_hooks=True,                                   # built-in hooks
    extra_hooks={"PostToolUse": [HookMatcher(matcher="Bash", hooks=[my_post_hook])]},
    agents=load_claude_md_agents(),                              # .claude/agents/*.md
)

# Fork a session: explore an alternate branch with full prior context
forked = runner.run_sync("try a different angle", resume=sid, fork_session=True)
```

## CLI

```bash
sb sdk run "<prompt>" [--mode readonly|research|coding] [--resume <id>] [--json] \
              [--fork] [--interactive] [--with-agents] [--no-default-hooks]
sb sdk fork <session-id> "<prompt>" [--mode ...] [--json]
sb sdk configs
```

| Flag | Effect |
|---|---|
| `--fork` | Branch from `--resume` instead of continuing — explore alternates |
| `--interactive` | Adds `AskUserQuestion` so the agent can ask mid-run |
| `--with-agents` | Loads `.claude/agents/*.md` and adds the `Agent` tool |
| `--no-default-hooks` | Disable built-in event-log / vault-audit / content-safety hooks |

## Presets

| Config | Tools | Use for |
|---|---|---|
| `readonly_config()` | Read, Glob, Grep, WebSearch, WebFetch | Safe vault research — no writes |
| `research_config()` | + Bash (sb commands) | Multi-step research with vault + web |
| `coding_config()` | Read, Write, Edit, Bash, Glob, Grep, WebSearch, WebFetch | Code generation and refactoring |

Each preset accepts `interactive=True` (adds `AskUserQuestion`) and `with_subagents=True` (adds `Agent`). All presets auto-connect the `secondbrain` MCP server from `.claude/settings.json` and prepend the first 3000 chars of `CLAUDE.md` as system context.

## Built-in hooks (`enable_default_hooks=True`)

| Event | Matcher | Behavior |
|---|---|---|
| `PostToolUse` | (any) | Appends `sdk_tool_call` events to EventLog |
| `PreToolUse` | `Edit\|Write` | Logs `sdk_vault_write` for paths under `vault/` |
| `UserPromptSubmit` | (any) | Scans prompt via `brain.security.content_safety`; blocks on hit |

Override individually via `extra_hooks=` (concatenated per event) or replace by passing `enable_default_hooks=False`.

## What it adds over raw claude_agent_sdk

- **CLAUDE.md injection** — every run starts with full SecondBrain context
- **MCP auto-wiring** — reads server config from `.claude/settings.json`; no manual setup
- **Cost tracking** — logs `sdk_run` events (tokens, cost, duration) to EventLog
- **Sync wrapper** — `run_sync()` handles asyncio correctly in any call context
- **Structured result** — `SecondBrainRunResult` with `.text`, `.cost_usd`, `.session_id`, `.ok`
- **Built-in hooks** — event-log, vault-audit, content-safety as in-process callbacks
- **Programmatic subagents** — `load_claude_md_agents()` registers `.claude/agents/` at runtime
- **Session forking** — explore alternate branches via `fork_session=True`

## Smoke test

```bash
# Verify imports and configs load
.venv/bin/python -c "
from brain.agent_sdk import SecondBrainRunner, readonly_config, load_claude_md_agents, default_hook_matchers
r = readonly_config(interactive=True, with_subagents=True)
print('mcp_servers:', list(r.mcp_servers.keys()))
print('tools:', r.allowed_tools)
print('agents:', sorted(load_claude_md_agents().keys()))
print('hooks:', sorted(default_hook_matchers().keys()))
"
```

## Files

| File | Purpose |
|---|---|
| `__init__.py` | Public exports |
| `runner.py` | `SecondBrainRunner` + `SecondBrainRunResult` |
| `configs.py` | `readonly_config`, `research_config`, `coding_config` |
| `hooks.py` | Built-in hook factories + `merge_hooks` |
| `agents.py` | `load_claude_md_agents()` for `.claude/agents/*.md` |
