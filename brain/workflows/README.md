# `brain/workflows`

This package is the workflow subsystem for SecondBrain.

It owns:

- declarative workflow specs loaded from committed and overlay paths
- workflow execution, auditing, validation, and artifact output
- workflow registry state in SQLite
- scheduled task helpers used by workflow-facing command surfaces
- bounded command execution helpers reused by workflow-adjacent tooling

There is no separate legacy `brain/workflow` package anymore. Workflow-related runtime code now lives here.

## Scope

Use this package when you need to:

- define a reusable YAML/JSON workflow under `ops/workflows/`
- list, lint, enable, disable, or run workflow specs
- inspect persisted workflow runs and per-step events
- schedule tasks from workflow-facing CLI/tool surfaces
- use the shared bounded shell executor for workflow/tool runtime helpers

Do not put unrelated domain logic here. Domain-specific orchestration should stay in its domain package and call into this package only for generic workflow concerns.

## Module Map

- `__init__.py`: high-level exports for the workflow registry/runner/spec surface
- `spec.py`: schema, parsing, validation, and schema export helpers
- `registry.py`: file discovery, overlay precedence, workflow state sync, enable/disable support
- `runner.py`: step execution, tool policy enforcement, validation, auditing, artifact writing
- `migrations.py`: workflow payload compatibility upgrades/downgrades
- `scheduler.py`: scheduled task helper for relative due-date parsing and due-task listing
- `executor.py`: bounded shell execution helper with a deny-list and output caps

## Ownership Boundary

The package is plural because it manages many workflow definitions and runs, not just one execution helper.

`brain/workflows/` is the canonical home for:

- workflow definitions
- workflow schema/version compatibility
- workflow registry state
- workflow execution state
- shared workflow-adjacent scheduling/execution helpers

The main CLI surface is [brain/cli/workflow.py](/opt/SecondBrain/brain/cli/workflow.py).

## Discovery And Configuration

`WorkflowRegistry` reads workflow files from two settings-backed path lists:

- committed workflow paths: `settings.workflow_paths`
- overlay workflow paths: `settings.workflow_overlay_paths`

Default values are defined in [brain/config.py](/opt/SecondBrain/brain/config.py):

- committed: `ops/workflows`
- overlay: `~/.secondbrain/workflows`

Overlay precedence is by workflow `id`: if both committed and overlay paths define the same `id`, the later-loaded overlay spec wins.

The registry supports:

- YAML and JSON files
- enable/disable state via the `workflows` SQLite table
- path-level caching keyed by mtime
- linting individual files without running them

## Workflow Spec Model

Workflow specs are parsed into `WorkflowSpec` from [spec.py](/opt/SecondBrain/brain/workflows/spec.py).

Core top-level fields:

- `id`: unique workflow identifier, must match `[a-zA-Z0-9_.-]+`
- `version`: semver such as `1.0.0`
- `title`
- `description`
- `tags`
- `owner`
- `inputs`
- `steps`
- `validations`
- `outputs`
- `tool_policy`
- `compat`
- `examples`
- `spec_version`

Integrity constraints enforced by the parser:

- at least one step is required
- step ids must be unique
- workflow id format is validated
- `version` must be semver
- `spec_version` must match `major.minor`

## Inputs

Input definitions support these types:

- `string`
- `int`
- `float`
- `bool`
- `enum`
- `json`
- `date`
- `datetime`

Inputs can declare:

- `required`
- `default`
- `description`
- `validation.regex`
- `validation.min`
- `validation.max`
- `validation.enums`

At runtime, provided values are normalized and coerced before execution begins.

## Step Types

Supported `StepSpec.type` values in the current runner:

- `ask_user`
- `retrieve_context`
- `inspect_runtime`
- `run_query`
- `call_tool`
- `synthesize`
- `verify`
- `save_memory`
- `write_artifact`

What each step does:

- `ask_user`: records a clarification need as an assumption and returns an assumed question payload
- `retrieve_context`: queries the context pyramid via `ContextRetriever`
- `inspect_runtime`: calls a runtime inspection tool, defaulting to `inspect_data`
- `run_query`: executes SQL through `ExecutionGuard` against the configured SQLite path
- `call_tool`: calls an allowed tool through the shared tool runtime
- `synthesize`: renders a templated text payload
- `verify`: runs built-in heuristic checks and fails the step if checks do not pass
- `save_memory`: stores correction-style memory content via the guard
- `write_artifact`: writes workflow output under `out/workflows/<run_id>/`

Step templates support string interpolation from workflow inputs and prior step outputs.

## Retry, Validation, And Output Model

Per-step retry policy:

- `max_retries`
- `backoff`
- `conditions`

Workflow-level validation supports:

- validation types: `schema`, `heuristic`, `rubric`, `custom_python`
- fail actions: `auto_fix`, `ask_user`, `abort`
- severities: `info`, `warn`, `error`

Current runner behavior:

- `abort` fails the workflow
- `ask_user` records a clarification assumption and continues
- `auto_fix` records that auto-fix is unavailable and continues

Declared outputs support:

- `markdown`
- `json`
- `csv`
- `artifact`

Declared outputs are descriptive metadata. Concrete file creation happens through `write_artifact` steps.

## Tool Policy

Each workflow can define a `tool_policy` with:

- `allowlist_tools`
- `allow_file_roots`
- `redact_patterns`
- `max_runtime_seconds`
- `max_tool_calls`

The runner enforces this policy during execution:

- disallowed tools are rejected
- file/path arguments are checked against allowed roots
- runtime is bounded
- tool-call count is bounded
- payloads and tool arguments are redacted before persistence/logging when patterns are configured

## Execution Lifecycle

At a high level:

1. `WorkflowRegistry` discovers files from committed and overlay paths.
2. `load_workflow_file()` parses YAML/JSON into `WorkflowSpec`.
3. `WorkflowRunner.run()` normalizes inputs and allocates a `run_id`.
4. The runner inserts a row into `workflow_runs` and emits `workflow.run.start`.
5. Each step is rendered, executed, retried if needed, and appended to `workflow_run_events`.
6. Workflow-level validations are evaluated.
7. Artifact paths, assumptions, tool calls, and step outputs are assembled into the final summary.
8. The runner marks the run complete/failed and emits `workflow.run.end`.

The runner also creates a kernel `RunContext` budget so workflow execution stays governed consistently with the broader runtime.

## Persistence Model

Workflow-related persistence is created by [brain/db/migrations/027_workflows_context_evals.sql](/opt/SecondBrain/brain/db/migrations/027_workflows_context_evals.sql).

Main tables:

- `workflows`: registry snapshot of discovered workflow specs plus enabled state
- `workflow_runs`: one row per workflow execution
- `workflow_run_events`: append-only event stream for workflow and step events

Important `workflow_runs` fields:

- `run_id`
- `workflow_id`
- `workflow_version`
- `inputs_json`
- `status`
- `started_at`
- `finished_at`
- `trace_id`

`workflow_run_events` stores:

- `run_id`
- timestamp
- event type
- JSON payload

The registry keeps `workflows` synchronized with the parsed source payload and source path, while enable/disable state is also stored there.

## File And Artifact Layout

Workflow specs typically live in:

- committed specs: `/opt/SecondBrain/ops/workflows/`
- overlay specs: `~/.secondbrain/workflows/`

Workflow artifacts are written under:

- `/opt/SecondBrain/out/workflows/<run_id>/`

Examples currently committed in this repo:

- [ops/workflows/weekly_report.yaml](/opt/SecondBrain/ops/workflows/weekly_report.yaml)
- [ops/workflows/data_debug.yaml](/opt/SecondBrain/ops/workflows/data_debug.yaml)

## CLI Surface

The primary operator-facing commands are:

- `sb workflow list`
- `sb workflow show <workflow_id>`
- `sb workflow lint`
- `sb workflow run <workflow_id> --input key=value`
- `sb workflow enable <workflow_id>`
- `sb workflow disable <workflow_id>`
- `sb workflow schedule <title>`
- `sb workflow tasks`

Behavior split:

- `list/show/lint/run/enable/disable` operate on declarative workflow specs
- `schedule/tasks` operate on scheduled task records, but are grouped here because they are part of the workflow operator surface

The chat/runtime surfaces also route into this subsystem:

- REPL natural-language `use workflow <id>` dispatch
- data-agent workflow routing via `WorkflowRegistry` and `WorkflowRunner`

## Example Spec

This is the shape used by the committed `weekly_report` workflow:

```yaml
id: weekly_report
version: 1.0.0
title: Weekly Report
inputs:
  - name: report_focus
    type: string
    required: false
    default: workflow
steps:
  - id: gather_context
    type: retrieve_context
    template:
      query: "{report_focus} weekly summary"
      top_k: 8
  - id: query_events
    type: run_query
    template:
      sql: |
        SELECT event_type, COUNT(*) AS event_count
        FROM events
        WHERE ts >= datetime('now', '-7 day')
        GROUP BY event_type
        ORDER BY event_count DESC
        LIMIT 20;
  - id: summarize
    type: synthesize
    template: |
      Weekly summary for {report_focus}
      {query_events.rows_markdown}
  - id: save_report
    type: write_artifact
    template:
      path: "weekly_report_{run_date}.md"
      content_from_step: summarize
tool_policy:
  allowlist_tools: [local_search, inspect_data, preview_file, validate_join_keys]
  allow_file_roots: [".", "out"]
  max_runtime_seconds: 90
  max_tool_calls: 8
```

See the full file at [ops/workflows/weekly_report.yaml](/opt/SecondBrain/ops/workflows/weekly_report.yaml).

## Compatibility And Migration Notes

Compatibility helpers live in [migrations.py](/opt/SecondBrain/brain/workflows/migrations.py).

Currently supported compatibility aliases include:

- `policy` -> `tool_policy`
- `output` -> `outputs`
- early `validate` payloads -> `validations` for older draft specs

This compatibility is for workflow payload shape only. The old singular Python package `brain/workflow` has been removed.

## Related Paths

- package guide: [brain/workflows/README.md](/opt/SecondBrain/brain/workflows/README.md)
- package index: [docs/README.md](/opt/SecondBrain/docs/README.md)
- repo overview: [brain/README.md](/opt/SecondBrain/brain/README.md)
- workflow CLI: [brain/cli/workflow.py](/opt/SecondBrain/brain/cli/workflow.py)
- workflow schema code: [brain/workflows/spec.py](/opt/SecondBrain/brain/workflows/spec.py)
- workflow registry: [brain/workflows/registry.py](/opt/SecondBrain/brain/workflows/registry.py)
- workflow runner: [brain/workflows/runner.py](/opt/SecondBrain/brain/workflows/runner.py)
- task scheduler helper: [brain/workflows/scheduler.py](/opt/SecondBrain/brain/workflows/scheduler.py)
- bounded executor helper: [brain/workflows/executor.py](/opt/SecondBrain/brain/workflows/executor.py)
