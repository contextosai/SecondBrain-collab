# Integrations MCP A2A Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/integrations/`, `brain/connectors/`, `brain/mcp/`, `brain/adapters/mcp/`, `brain/a2a/`, `brain/channels/`

## Current Baseline

SecondBrain has optional integrations for local and external services, a governed
MCP capability plane, A2A-shaped message/runtime support, and gateway/channel
adapters. The important architectural principle is that integrations add
capabilities without replacing SecondBrain's memory, policy, approval, tracing,
and context layers.

## Goals

- make capability registration and side-effect classification explicit
- keep external integrations offline-safe by default in tests
- improve MCP and A2A operator diagnostics
- standardize failure, retry, and approval behavior across adapters

## Phase 1 - Capability Registry Review

- Inventory every integration, MCP server/tool, A2A action, and channel adapter.
- Record whether each capability is read-only, local-write, network, external
  write, or destructive.
- Store the inventory in docs and, where useful, machine-readable fixtures.

Verification:

- `pytest -q tests -k "mcp or integration or a2a"`
- `sb mcp --help`
- `sb integrations --help`

## Phase 2 - Adapter Failure Contract

- Define a common structured failure shape for unavailable credentials, missing
  local apps, network failures, rate limits, approval denials, and partial syncs.
- Make adapters return structured failures instead of raw exceptions where
  possible.
- Ensure serve/UI pages can render these failures without stack traces.

Verification:

- `pytest -q tests -k "adapter or integration or connector"`
- `npm run test` in `serve-ui/`

## Phase 3 - MCP Governance Coverage

- Add tests that prove MCP tool calls pass through approval and policy paths
  before side effects.
- Add an operator guide for diagnosing MCP server registration, eval results,
  approval memory, and governance overrides.

Verification:

- `pytest -q tests -k "mcp and approval"`
- `make docs`

## Phase 4 - A2A And Channel Observability

- Improve inspection commands for inbound dedupe, task event journal, dead-letter
  queues, outbound queue state, and agent cards.
- Add UI summaries for stuck or failed channel/A2A work.

Verification:

- `pytest -q tests -k "a2a or gateway"`
- `sb a2a --help`
- `sb gateway --help`

## Non-Goals

- Requiring live n8n, Dify, Gmail, Slack, Telegram, or MCP servers in default
  tests
- Replacing existing gateway/channel routing
- Adding new heavyweight integration dependencies

## Done Means

- capability side effects are classified
- adapter failures are structured and renderable
- MCP side effects are governed
- A2A/channel queues are inspectable
