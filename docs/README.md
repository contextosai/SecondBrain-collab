# Docs Index

Use this as the human-facing docs entrypoint.

When docs and code disagree, trust:

1. `sb --help` and subcommand help
2. current code under `brain/`
3. current tests under `tests/`
4. the active docs linked here

## Getting Started

- [getting-started/index.md](getting-started/index.md)
- [getting-started/provider-keys.md](getting-started/provider-keys.md)

New users should start with the repo-local quickstart in
[getting-started/index.md](getting-started/index.md), then run the
[personal knowledge demo](demos/personal-knowledge.md). That path stays
offline-safe until the user intentionally enables provider-backed synthesis.

## Concepts

- [explanations/how-context-works.md](explanations/how-context-works.md)
- [guides/ingest-and-context.md](guides/ingest-and-context.md)
- [guides/memory.md](guides/memory.md)

## User Guides

- [user-guides/memory-layer-integrations.md](user-guides/memory-layer-integrations.md)
- [user-guides/knowledge-assimilation.md](user-guides/knowledge-assimilation.md)
- [user-guides/cognitive-briefs.md](user-guides/cognitive-briefs.md)

## Architecture

- [architecture/runtime-map.md](architecture/runtime-map.md)
- [architecture/runtime-overview.md](architecture/runtime-overview.md)
- [architecture/adapters-and-tools.md](architecture/adapters-and-tools.md)
- [architecture/observability.md](architecture/observability.md)
- [components/architecture.md](components/architecture.md)
- [visual/secondbrain-architecture.md](visual/secondbrain-architecture.md)

## Improvement Plans

Active forward-looking plans live under `docs/plan/`. Each plan is scoped to a
component boundary and includes source packages, phases, verification, and done
criteria. Start with
[agent-runtime-improvement-plan.md](plan/agent-runtime-improvement-plan.md).
Use the [improvement plan lifecycle](contributor/plan-lifecycle.md) when
starting, completing, superseding, or archiving plans. Completed historical plans
should not stay in `docs/plan/`.

## Integrations

- [guides/plugins.md](guides/plugins.md) — plugin manifests and Teams capability wiring
- [guides/integrations.md](guides/integrations.md) — optional integration operator guide
- [integrations/claude-code.md](integrations/claude-code.md) — MCP server, skills, agents, hooks, routines, inbound channels

## Demos

- [demos/personal-knowledge.md](demos/personal-knowledge.md)
- [demos/developer-workflow.md](demos/developer-workflow.md)

## Builders

- [builders/add-a-tool.md](builders/add-a-tool.md)
- [builders/evals.md](builders/evals.md)
- [builders/workforce-specs.md](builders/workforce-specs.md)
- [reference/patterns/index.md](reference/patterns/index.md)

## Release

- [roadmap/v0.3.md](roadmap/v0.3.md)
- [releases/v0.3.0-draft.md](releases/v0.3.0-draft.md)

## Contributor

- [contributor/quickstart.md](contributor/quickstart.md)
- [contributor/agent-operability.md](contributor/agent-operability.md)
- `CONTRIBUTING.md`
- `SECURITY.md`
- `CHANGELOG.md`

## Historical Material

Historical notes remain under `docs/archive/`. They are useful background, but not the source of truth for current behavior.
