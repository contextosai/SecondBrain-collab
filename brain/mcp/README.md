# `brain/mcp`

This package is SecondBrain's first-class MCP integration layer.

It now contains both:

- a spec-aligned MCP protocol core for the `2025-11-25` MCP release
- SecondBrain's governed capability plane layered on top of that protocol
- a local stdio server entrypoint for Claude Code and other MCP clients:
  `python -m brain.mcp.server` (internal governance server)
  `python -m brain.mcp.cc_server` (Claude Code integration server — 8 vault tools)
- Claude Code hook scripts in `brain/mcp/hooks/`

See [docs/integrations/claude-code.md](../../docs/integrations/claude-code.md) for the full Claude Code integration guide.

An MCP server is a provider of:

- tools
- resources
- prompts

`brain/mcp` is responsible for:

- implementing MCP message/session/lifecycle helpers used by transports and serve
- loading approved MCP server config from the normal SecondBrain settings
- connecting over local `stdio` or remote HTTP-based MCP transports
- discovering tools/resources/prompts
- normalizing upstream MCP metadata into stable internal contracts
- enforcing trust, policy, approval, and governance before execution
- tracing discovery, exposure, approval, execution, compilation, and evals
- compiling trusted MCP resources into local context/memory
- scoring capability/server quality from real usage
- exposing explainable MCP intelligence to the CLI and agent runtime

## Main Modules

Core contracts and orchestration:

- `models.py`: canonical MCP data models used across discovery, policy,
  execution, scoring, evals, and CLI output
- `service.py`: high-level facade used by CLI and agent integrations
- `errors.py`: structured MCP error types
- `server.py`: first-class SecondBrain MCP stdio server exposing local tools
  such as `sb_ask`, `sb_pack`, `sb_recall`, and `sb_meeting_extract`

Registry and transport:

- `protocol.py`: canonical MCP version/session/header helpers for the live
  spec, shared by `brain/mcp`, transports, and the serve runtime
- `registry.py`: approved server registry loaded from config
- `client.py`: transport/session abstraction over MCP servers
- `auth.py`: auth/header/token readiness helpers
- `cache.py`: lightweight in-process discovery/runtime caches
- `health.py`: health checks, cooldown state, and runtime server status

Discovery and execution:

- `discovery.py`: capability discovery and normalization
- `adapter.py`: upstream MCP object -> SecondBrain capability mapping
- `policy.py`: allow/deny/confirm policy decisions
- `executor.py`: governed execution wrapper for tools/resources/prompts
- `traces.py`: MCP-specific event emission and payload redaction helpers

Approval, trust, and governance:

- `approvals.py`: chat/runtime approval flow management
- `approval_memory.py`: durable remembered approval storage
- `governance.py`: operator pin/ban/quarantine overrides

Context and memory integration:

- `context.py`: resource payload normalization and ingest helpers
- `context_compiler.py`: resource -> durable context artifact compilation
- `provenance.py`: provenance metadata for compiled MCP resources

Exposure, scoring, and intelligence:

- `profiles.py`: heuristic profile hints for MCP exposure
- `router.py`: intent-aware and score-aware capability narrowing
- `stats.py`: trace-derived usage aggregation
- `scoring.py`: capability quality and server reputation scoring
- `feedback.py`: task outcome feedback tied to MCP usage
- `evals.py`: deterministic MCP effectiveness eval runner
- `reports.py`: materialized MCP intelligence snapshots

## Runtime Boundaries

`brain/mcp` is the governed backend and protocol core. It should remain the
place where MCP transport, lifecycle handling, discovery, policy, approval
memory, governance, and scoring live.

It should not directly own:

- chat prompt assembly
- generic tool registry construction
- UI rendering beyond small approval/log formatting helpers
- server-specific product workflows

Those responsibilities live elsewhere:

- `brain/agent/toolsets/mcp.py`: agent-facing MCP bridge tools and cached
  first-class MCP aliases
- `brain/agent/tools.py`: overall chat tool registry and permission gating
- `brain/chat/`: REPL/runtime experience
- `brain/cli/mcp.py`: operator/debug CLI
- `brain/adapters/mcp/`: lower-level MCP transport/client details built on the
  shared protocol core

## Agent Binding

The agent runtime uses `brain/mcp` in two ways:

- generic bridge tools:
  - `mcp_list_capabilities`
  - `mcp_list_tools`
  - `mcp_call_tool`
  - `mcp_read_resource`
  - `mcp_get_prompt`
  - `mcp_compile_resource`
- cached first-class aliases like `mcp_<server>_<tool>` for selected
  high-value read-only MCP tools

## Local Stdio Server

Claude Code can attach directly to SecondBrain with:

```json
{
  "mcpServers": {
    "secondbrain": {
      "command": "/opt/SecondBrain/.venv/bin/python",
      "args": ["-m", "brain.mcp.server"]
    }
  }
}
```

The server currently exposes:

- `sb_ask(question, top_k?, provider?, model?)`
- `sb_ingest(path?, text?, recursive?, force?)`
- `sb_pack(intent, top_k?, persist?)`
- `sb_open_loops(limit?)`
- `sb_decision_extract(content)`
- `sb_grounded_answer(question, corpus_id?, top_k?, max_steps?, provider?, model?)`
- `sb_recall(topic, top_k?)`
- `sb_meeting_extract(text, title?, participants?, date_hint?)`

Smoke test:

```bash
printf '{"jsonrpc":"2.0","id":"tools-1","method":"tools/list","params":{}}\n' \
  | /opt/SecondBrain/.venv/bin/python -m brain.mcp.server
```

Those aliases are intentionally conservative:

- they are built only from cached discovery results
- they do not trigger remote discovery during tool-registry startup
- only read-only tools are eligible
- a tool must be pinned or already score well from prior usage
- execution still routes through `MCPService`

## Design Rules

When extending this package:

1. Keep policy fail-closed.
2. Prefer stable internal contracts over exposing raw upstream MCP objects.
3. Keep transport details out of planner/tool-registry code.
4. Redact secrets and unsafe payloads in traces and reports.
5. Reuse existing SecondBrain event, ingest, and state patterns.
6. Avoid vendor-specific logic in the core MCP orchestration path.

## Related Docs

- [MCP Guide](../../docs/components/mcp/overview.md)
- [Agent Package README](../agent/README.md)
- [Agent Toolsets README](../agent/toolsets/README.md)
