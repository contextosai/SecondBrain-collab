# `brain/agent/toolsets`

This package contains the concrete modular tool-set implementations used by
`AgentToolRegistry`.

Top-level `brain/agent/` remains the shared runtime/framework package.
`brain/agent/toolsets/` is specifically for optional tool families such as:

- `code`
- `git`
- `projects`
- `research`
- `testing`
- `workflow`
- `browser`
- `http`
- `mcp`
- `sandbox`
- `connectors`
- `analytics`
- `eval`
- `extract`
- `travel`

## What Lives Here

Each module in this package should contain the concrete registration and
execution logic for one tool family.

Typical module shape:

- `register_<name>_tools(registry)`
- one or more private execution helpers
- small translation helpers where a tool family needs request/response shaping

`brain/agent/tools.py` remains the orchestration layer that decides:

- which tool sets are enabled
- when each tool set is registered
- how permission gating is applied
- how tool results are normalized for the runtime

This package should not become a second registry layer.

## Current Modules

- `code.py`: local file/code inspection, indexed codebase search/context, LSP lookups, and edits
- `git.py`: repo inspection and commit helpers
- `projects.py`: simple project/task state helpers
- `research.py`: summarization/comparison/report helpers
- `testing.py`: test execution helpers
- `workflow.py`: shell/http/scheduling helpers
- `browser.py`: local Playwright or MCP-backed browser flows with domain checks,
  screenshots, accessibility artifacts, action logs, and risky-action confirmation
- `http.py`: saved-profile REST/OpenAPI execution
- `mcp.py`: governed MCP bridge tools and cached alias synthesis
- `sandbox.py`: code execution with artifact capture
- `connectors_ext.py`: SaaS/workplace connectors
- `analytics.py`: DuckDB-backed data analysis
- `eval_ext.py`: regression/eval helpers
- `extract_ext.py`: document and table extraction
- `travel.py`: domain-specific travel tools
- `support.py`: shared auth/OpenAPI/tooling helpers used by multiple sets

## Conventions

- one module per tool set
- expose `register_<name>_tools(registry)`
- keep shared helper code in `support.py`
- keep `brain/agent/tools.py` as the registry/orchestration layer, not as the
  place for concrete tool implementations
- keep tool descriptions concise and planner-facing
- do not bypass runtime permission checks with ad hoc side channels
- add focused tests for every new tool set under `tests/`

## MCP Note

- `toolsets/mcp.py` registers both the generic MCP bridge tools and the cache-backed first-class alias tools
- alias names use the form `mcp_<server>_<tool>`
- aliases are only created for read-only MCP tools that are pinned or already scoring strongly
- alias execution still delegates to the governed `brain/mcp/` service layer

That split is intentional:

- `brain/mcp/` owns registry, discovery, transport, policy, approval, scoring,
  governance, and tracing
- `brain/agent/toolsets/mcp.py` only exposes that governed MCP surface to the
  planner/runtime

## Adding A New Tool Set

1. Create `brain/agent/toolsets/<name>.py`.
2. Implement `register_<name>_tools(registry)`.
3. Add the set name to `AgentToolRegistry.AVAILABLE_TOOL_SETS`.
4. Wire registration in `brain/agent/tools.py`.
5. Add tests covering registration, permission behavior, and representative execution.
6. Update user-facing docs if the tool set changes CLI or chat behavior.
