# Runtime Context Compilation

Runtime context is now compiled from promoted knowledge first and raw evidence second.

## Priority

The runtime compilation stack prefers:

1. promoted facts
2. promoted workflows
3. promoted decisions
4. structured open loops
5. bounded raw evidence

This happens in two places today:

- `ContextPackService` for `sb pack`, `sb export-pack`, local `sb ask` fallback, chat/tooling, and serve API paths
- `brain.context_packs.builder.ContextPackBuilder` only as a compatibility adapter for callers that still need the legacy `ContextPack` shape

## Query Planning

The refined compiler uses deterministic intents:

- `factual_lookup`
- `decision_recall`
- `workflow_help`
- `troubleshooting`
- `repo_navigation`
- `status_followup`
- `synthesis`

Each intent has a retrieval order. For example:

- `workflow_help`: workflows -> facts -> decisions -> raw evidence
- `status_followup`: open_loops -> decisions -> facts -> raw evidence

## Output Shapes

There are two runtime-facing shapes today:

- `ContextPackV2` from `ContextPackService`
- legacy `ContextPack` projected via `legacy_context_pack_from_v2(...)`, labeled with `schema_version: "context_pack.v1_compat"`

The supported package-level API is `ContextPackService`. The builder module remains available only for legacy callers that still require the old dataclass shape.
