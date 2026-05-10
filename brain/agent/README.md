# `brain/agent`

This package is the shared agent framework for SecondBrain's chat-first agent runtime.

It is not a folder of domain-specific agents. It contains the reusable runtime pieces that power:

- `sb chat`
- in-chat tool calling
- thinking and reflection controls
- subagent spawning
- modular tool-set registration
- the planner/executor/critic style `AgenticRuntime`

## What Lives Here

Core runtime modules:

- `harness.py`: main chat turn loop, tool-calling orchestration, write confirmations, event logging
- `tools.py`: `AgentToolRegistry`, core tool registration, modular tool-set wiring, permission-aware tool exposure
- `prompts.py`: prompt assembly for chat agents, instruction layering, system prompt composition
- `thinking.py`: reasoning-depth controls and reflection behavior
- `subagent.py`: bounded subagent execution and lifecycle management
- `delegation.py`: parent/child prompt contracts for bounded delegated work
- `subagent_orchestrator.py`: director utilities for spawning and synthesizing child runs
- `lanes.py`: lane/thread-pool isolation for concurrent agent work
- `callbacks.py`: terminal/logging callbacks and runtime hooks
- `execution_guard.py`: governed SQL/data execution used by agent tools
- `tool_catalog.py`: canonical tool audit surface and registry checks
- `toolsets/support.py`: shared auth/OpenAPI helpers for external tool families

Higher-level agentic modules:

- `agentic.py`: bounded planner -> executor -> critic runtime
- `adk_builder.py`: ADK-oriented builder/scaffolding helpers

Modular tool sets now live under `toolsets/`:

- `toolsets/code.py` — local file/code inspection, edits, and codebase-index helpers
- `toolsets/git.py`
- `toolsets/projects.py`
- `toolsets/research.py`
- `toolsets/testing.py`
- `toolsets/workflow.py`
- `toolsets/travel.py`
- `toolsets/browser.py`
- `toolsets/http.py`
- `toolsets/mcp.py`
- `toolsets/sandbox.py`
- `toolsets/connectors_ext.py`
- `toolsets/analytics.py`
- `toolsets/eval_ext.py`
- `toolsets/extract_ext.py`

## What Does Not Belong Here

Avoid putting these directly in `brain/agent/`:

- domain-specific product agents such as meeting, marketing, or travel workflows
- long-lived integration sync services
- UI-only chat concerns that belong under `brain/chat/`
- builder/registry manifests that belong under `brain/agent_builder/`
- gateway-native execution policy code that belongs under `brain/agent_runtime/`

Rule of thumb:

- put shared chat-agent runtime infrastructure in `brain/agent/`
- put concrete product/domain agents in their own domain packages
- put manifest-driven agent construction in `brain/agent_builder/`
- put gateway/runtime-contract execution in `brain/agent_runtime/`

## Relationships

- `brain/chat/` consumes this package for the interactive REPL experience
- `brain/cli/chat.py` wires `AgentHarness`, `AgentToolRegistry`, prompt building, and lanes together
- `brain/agent_builder/` is for discoverable manifest-driven agents and scaffolds
- `brain/agent_runtime/` is the newer gateway-oriented runtime surface with policy/tool context abstractions

## Common Extension Points

Add a new modular tool set:

1. Create `tools_<name>.py`
2. Place it under `toolsets/<name>.py`
3. Export `register_<name>_tools(registry)`
4. Add the set name to `AgentToolRegistry.AVAILABLE_TOOL_SETS`
5. Import/register it in `tools.py`
6. Add focused tests under `tests/`

## MCP Tool Binding

The MCP integration is bound into the agent runtime in two layers:

- generic bridge tools such as `mcp_list_capabilities`, `mcp_call_tool`, and `mcp_compile_resource`
- cached first-class aliases such as `mcp_<server>_<tool>` for selected read-only MCP tools

Those aliases are intentionally conservative:

- they are synthesized only from cached MCP discovery results
- they do not trigger remote discovery during registry startup
- only read-only tools are eligible
- a tool must be operator-pinned or already score well from prior usage
- execution still routes through `brain/mcp/` so policy, approval, tracing, scoring, and governance remain centralized

Adjust agent prompting behavior:

1. Update `prompts.py`
2. If needed, update instruction layering in `instructions.py`
3. Verify `sb chat prompt ...` output and chat smoke behavior

Add or change subagent behavior:

1. Update `delegation.py`, `subagent.py`, `subagent_orchestrator.py`, and `lanes.py` as needed
2. Confirm lane isolation, ownership boundaries, timeout handling, and event logging remain intact

## Why The Package Is Singular

`brain/agent/` is singular because it represents the runtime framework for agent behavior, not a catalog of concrete agents. If the repo later grows a shared home for concrete packaged agents, that can be introduced separately as `brain/agents/` without moving this framework package.
