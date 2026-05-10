# Kernel Tools Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/kernel/`, `brain/kernel/tooling/`, `brain/kernel/tools/`, `brain/agent/toolsets/`

## Current Baseline

The kernel provides shared execution primitives: `RunContext`, budgets, memory
bundles, hook registries, tool registries, permissions, and tool execution.
Agent toolsets expose user-facing capabilities such as code, git, browser,
projects, research, testing, workflow, and integration-backed tools.

The next improvement should make kernel tool contracts and agent tool contracts
easier to compare and safer to extend.

## Goals

- keep side-effect classification consistent across kernel and agent tools
- make tool schemas, budgets, deadlines, and outcomes explicit
- improve test fixtures for tool execution without live services
- reduce duplicate capability definitions between tool catalog, toolsets, MCP,
  and provider-facing schemas

## Phase 1 - Tool Contract Matrix

- Inventory every built-in kernel tool and agent toolset tool.
- Record name, owner, schema source, side-effect class, idempotency, resource
  keys, timeout behavior, and approval behavior.
- Use the matrix to find duplicate or ambiguous tools.

Verification:

- `pytest -q tests/tools tests/agent`
- `sb tools --help`

## Phase 2 - Outcome Normalization

- Ensure all tool execution paths can be represented as `ToolExecutionResult`,
  `ToolFailure`, `ToolTimeout`, `ToolDenied`, or `ToolArtifactReference`.
- Add adapters where older tool paths still return unstructured dict failures.
- Keep model-facing messages compact and artifact-backed for oversized output.

Verification:

- `pytest -q tests/agent tests/tools -k "outcome or tool"`

## Phase 3 - Deadline And Budget Tests

- Add focused tests for per-tool deadline propagation, cooperative cancellation,
  late-write suppression, and budget exhaustion.
- Include at least one synthetic slow tool and one write-capable tool.

Verification:

- `pytest -q tests/agent -k "budget or timeout or late"`

## Phase 4 - Tool Schema Export

- Provide a stable export for tool schemas that can be consumed by docs, MCP
  governance, UI inspection, and tests.
- Ensure descriptions are concise and classify side effects.

Verification:

- `pytest -q tests/tools`
- `make docs`

## Non-Goals

- Rewriting all tools as MCP servers
- Removing existing agent toolsets
- Allowing destructive tools without explicit policy gates

## Done Means

- built-in tools have an owner and side-effect class
- outcomes are typed across execution paths
- budget/deadline behavior is tested
- tool schemas are inspectable without running a full chat turn
