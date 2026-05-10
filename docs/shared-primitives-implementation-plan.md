# Shared Primitives Implementation Plan

This document is based on the current `/opt/SecondBrain` repository as inspected on 2026-04-07. It is a planning document only. It does not propose a parallel architecture where the repo already has an equivalent control plane, storage pattern, or CLI surface.

## Scope

This plan covers four shared primitives:

1. Task sandbox / worktree manager
2. AGENTS / skills registry
3. Eval + artifact judge framework
4. Adapter layer for GitHub, ChatGPT app / MCP, and artifact tools

The recommendations below explicitly reuse:

- existing Typer CLI groups in `brain/cli`
- `work.db` and `knowledge.db` storage boundaries in `brain/db/topology.py`
- existing migrations and `run_migrations(...)`
- `RegistrySnapshotStore` and `brain/registry/layers.py`
- `brain/autotune` worktree and judge foundations
- `brain/mcp` discovery, policy, approval, execution, eval, and tracing
- `brain/runtime/contracts.py` and existing artifact/result shapes

## 1. Repo Map Of Relevant Current Modules

### Shared runtime, state, and CLI foundations

- `brain/cli/__init__.py`
  Main Typer router. Existing groups already include `tasks`, `agents`, `skills`, `eval`, `mcp`, `integrations`, `claude`, and `codex`.
- `brain/cli/_factory.py`
  Central service construction pattern for CLI commands.
- `brain/config.py`
- `brain/config_types_core.py`
- `brain/config_types_runtime.py`
  Existing settings structure, including paths, sandbox settings, skill settings, MCP server settings, and execution toggles.
- `brain/db/topology.py`
  Canonical DB split. `work.db` already owns `agent_tasks`, `task_graphs`, `task_steps`, `plan_artifacts`, `eval_runs`, `eval_cases`, and `eval_failures`. `knowledge.db` already owns `registry_snapshots`.
- `brain/state/db.py`
  Shared SQLite connection and write-queue pattern.
- `brain/db/migrator.py`
  Existing migration mechanism.
- `brain/state/registry_store.py`
  Existing read/write/promotion API over `registry_snapshots`.
- `brain/registry/layers.py`
  Existing repo/vault/snapshot overlay merge helpers.

### Primitive 1: task sandbox / worktree manager

- `brain/tasks/planner.py`
  Persists `task_graphs`, `task_steps`, and `plan_artifacts` in `work.db`.
- `brain/cli/tasks.py`
  Existing task surface where workspace/worktree commands should live.
- `brain/workflows/executor.py`
  Existing `SandboxedExecutor` for bounded shell execution.
- `brain/sandbox/models.py`
- `brain/sandbox/router.py`
- `brain/sandbox/docker_sandbox.py`
- `brain/sandbox/e2b_sandbox.py`
  Existing code-sandbox backends, currently execution-oriented rather than task-lifecycle-oriented.
- `brain/autotune/gitops.py`
  Existing git worktree/temp-copy management with `GitOps` and `WorkspaceHandle`.
- `brain/autotune/worktrees.py`
  Existing lease/orchestration wrapper with `WorktreeManager` and `ManagedWorkspace`.
- `brain/autotune/store.py`
  Existing persistence of worktree leases and run metadata.
- `brain/db/migrations/032_autotune_phase2.sql`
  Existing autotune worktree lease schema.

### Primitive 2: AGENTS / skills registry

- `brain/agent/instructions.py`
  Existing layered `AGENTS.md` loading from repo root through cwd ancestry, plus constitution append.
- `brain/skills/models.py`
- `brain/skills/loader.py`
- `brain/skills/discovery.py`
- `brain/skills/registry.py`
- `brain/skills/router.py`
- `brain/skills/runtime.py`
- `brain/skills/validator.py`
  Existing skill parsing, scanning, routing, persistence, and runtime loading.
- `brain/cli/skills.py`
  Existing operator surface for skills.
- `brain/agent_builder/registry.py`
  Existing SQLite-backed agent manifest registry.
- `brain/cli/agents.py`
  Existing agent registry/list/build commands.
- `brain/db/migrations/025_agent_registry.sql`
- `brain/db/migrations/026_skill_registry.sql`
  Existing storage for agent manifests and skill metadata.
- `contracts/registry/agent_profiles.yaml`
- `templates/agent/agent_spec.yaml`
- `templates/agent/agent_profile.yaml`
  Existing committed agent defaults/templates.

### Primitive 3: eval + artifact judge framework

- `brain/eval/runner.py`
  Legacy simple regression runner.
- `brain/eval/prompt_runtime.py`
  Existing prompt invocation runtime with async judge scheduling and `eval.*` event logging.
- `brain/eval/llm_eval.py`
- `brain/eval/release_gates.py`
- `brain/eval/scorecard.py`
- `brain/evals/runner.py`
  Existing durable golden eval harness that persists to `eval_runs`, `eval_cases`, and `eval_failures`.
- `brain/autotune/judge.py`
- `brain/autotune/ensemble.py`
- `brain/autotune/schemas.py`
  Existing structured judge policy and ensemble logic.
- `brain/improvement/service.py`
- `brain/improvement/models.py`
  Existing conversation improvement judge outputs.
- `brain/grounded/evals/*`
  Existing grounded eval suite.
- `brain/runtime/contracts.py`
  Existing `ToolResult.artifacts` runtime contract.
- `brain/ingest/artifact_store.py`
  Existing artifact persistence/promotion path.
- `contracts/runtime/raw_artifact.schema.json`
- `contracts/runtime/observability.v1.schema.json`
  Existing artifact and observability contract surface.

### Primitive 4: adapter layer

- `brain/mcp/models.py`
- `brain/mcp/registry.py`
- `brain/mcp/service.py`
- `brain/mcp/adapter.py`
- `brain/mcp/policy.py`
- `brain/mcp/executor.py`
- `brain/mcp/client.py`
- `brain/cli/mcp.py`
  Existing governed external capability control plane. This is already the strongest shared adapter surface in the repo.
- `brain/db/migrations/028_mcp_intelligence.sql`
  Existing MCP approvals, governance overrides, and MCP eval tables.
- `brain/agent/toolsets/mcp.py`
  Existing agent-facing MCP bridge.
- `brain/connectors/github.py`
- `brain/cli/connectors.py`
  Existing GitHub sync connector surface.
- `brain/agent/toolsets/connectors_ext.py`
  Existing GitHub issue/PR and other connector tools using saved auth profiles.
- `brain/superpowers/codex_bridge.py`
- `brain/superpowers/claude_bridge.py`
- `brain/cli/superpowers_cmd.py`
  Existing external coding-assistant bridge pattern.
- `brain/adapters/contracts.py`
- `brain/adapters/registry.py`
  Existing lightweight adapter registry, but much less complete than `brain/mcp`.
- `contracts/registry/indriya_capabilities.yaml`
  Existing capability classification registry that can be reused for shared adapter metadata.

## 2. What Already Exists Vs What Is Missing

### 2.1 Task sandbox / worktree manager

Already exists:

- local/docker/e2b code execution in `brain/sandbox/*`
- bounded shell execution in `brain/workflows/executor.py`
- git worktree and temp-copy lifecycle in `brain/autotune/gitops.py`
- lease management and cleanup in `brain/autotune/worktrees.py`
- durable task and plan records in `work.db`
- `RunContext.workspace` field in `brain/runtime/contracts.py`

Missing for a shared primitive:

- a task-facing workspace manager that is not autotune-specific
- a durable workspace record linked to `task_graph_id`, `agent_task_id`, and policy/permission context
- a single runtime contract that combines worktree path, execution sandbox mode, artifact root, and cleanup state
- CLI support for preparing, inspecting, and cleaning task workspaces
- trace events for workspace lifecycle outside autotune

### 2.2 AGENTS / skills registry

Already exists:

- layered `AGENTS.md` resolution in `brain/agent/instructions.py`
- agent manifest registry in `brain/agent_builder/registry.py`
- skill discovery, parsing, validation, and SQLite persistence in `brain/skills/*`
- snapshot storage in `knowledge.db.registry_snapshots`
- overlay merge helpers in `brain/registry/layers.py`

Missing for a shared primitive:

- a single registry view that combines layered AGENTS instructions, registered agents, and discovered skills
- snapshot/export/import flow for that combined registry
- fingerprinting and drift detection for AGENTS layers and skill inventory
- CLI inspection for effective AGENTS layers and combined registry state
- a stable contract for registry snapshots promoted through `RegistrySnapshotStore`

### 2.3 Eval + artifact judge framework

Already exists:

- `work.db` tables for eval runs/cases/failures
- golden eval harness in `brain/evals/runner.py`
- prompt-level async judges in `brain/eval/prompt_runtime.py`
- autotune ensemble judge logic in `brain/autotune/ensemble.py`
- artifact fields in `ToolResult`
- artifact persistence and promotion foundations in `brain/ingest/artifact_store.py`
- MCP-specific eval persistence in `brain/db/migrations/028_mcp_intelligence.sql`

Missing for a shared primitive:

- a normalized artifact descriptor shared across tool outputs, eval runners, and judges
- a common judge interface that can score prompt outputs, workspace artifacts, and adapter-produced artifacts
- reuse of `eval_runs` for artifact judgments beyond goldens
- artifact-judge CLI operations under the existing `sb eval` surface
- a single summary contract that combines deterministic metrics, judge outputs, and artifact references

### 2.4 Adapter layer

Already exists:

- a mature MCP registry, policy, approvals, evals, and tracing stack in `brain/mcp/*`
- GitHub connector sync in `brain/connectors/github.py`
- GitHub auth-profile tools in `brain/agent/toolsets/connectors_ext.py`
- external coding bridge pattern in `brain/superpowers/*`
- generic `ToolResult.artifacts`
- capability classification defaults in `contracts/registry/indriya_capabilities.yaml`

Missing for a shared primitive:

- a normalized adapter manifest spanning MCP servers, GitHub connector-backed operations, bridge-backed tools, and artifact-producing local tools
- unified adapter discovery/listing outside MCP-only scope
- shared policy metadata for non-MCP adapters
- a consistent way to route GitHub and bridge tools through the same adapter exposure/judging path as MCP
- a shared CLI inspection surface for the broader adapter inventory

## 3. Recommended Module And File Layout

### 3.1 Task sandbox / worktree manager

Recommended location:

- shared task-facing orchestration should live in `brain/tasks/`
- low-level git/worktree logic should continue to reuse `brain/autotune/gitops.py`
- code sandbox backends should remain in `brain/sandbox/`

Recommended files:

- Extend `brain/tasks/planner.py`
  Add workspace metadata hooks into plan artifact metadata when a plan requires isolated execution.
- Extend `brain/cli/tasks.py`
  Add task workspace commands and reuse `_factory` settings/event-log construction.
- Extend `brain/runtime/contracts.py`
  Add a task-workspace descriptor that can travel with runtime/tool execution.
- New `brain/tasks/workspace_models.py`
  Shared models such as `TaskWorkspaceSpec`, `TaskWorkspaceRecord`, `TaskWorkspaceLease`, `TaskWorkspaceCleanupResult`.
- New `brain/tasks/workspaces.py`
  Task-facing workspace manager facade that wraps `brain/autotune/gitops.py` and `brain/workflows/executor.py`.
- New `brain/tasks/workspace_store.py`
  `work.db` persistence for non-autotune task workspaces.

Design note:

- Do not move or rename `brain/autotune/gitops.py` or `brain/autotune/worktrees.py` in phase 1.
- Reuse them as implementation dependencies first.
- Only extract lower-level shared helpers later if both autotune and tasks need the same code path.

### 3.2 AGENTS / skills registry

Recommended location:

- keep AGENTS loading in `brain/agent/`
- keep skill loading in `brain/skills/`
- put the shared registry composition and snapshot logic in `brain/registry/`

Recommended files:

- Extend `brain/agent/instructions.py`
  Add stable fingerprints and richer layer metadata.
- Extend `brain/skills/registry.py`
  Support structured export for snapshotting, not just SQLite metadata rows.
- Extend `brain/cli/agents.py`
  Add effective-instructions inspection and combined registry snapshot commands.
- Extend `brain/cli/skills.py`
  Add registry refresh/export commands.
- Extend `brain/registry/__init__.py`
- New `brain/registry/models.py`
  Combined registry models for instructions, skills, agents, and bindings.
- New `brain/registry/agents_skills.py`
  Composition service that loads AGENTS layers, agent manifests, skill manifests, and snapshot overlays.
- New `brain/registry/validators.py`
  Cross-registry validation: missing skills, stale paths, duplicate slugs, incompatible bindings.

Design note:

- Do not create a second agent registry beside `brain/agent_builder/registry.py`.
- The shared registry should compose existing agent and skill registries and persist combined snapshots in `knowledge.db.registry_snapshots`.

### 3.3 Eval + artifact judge framework

Recommended location:

- shared judge framework should live in `brain/eval/`
- result-based eval harness remains in `brain/evals/`
- autotune-specific policies remain in `brain/autotune/`

Recommended files:

- Extend `brain/eval/__init__.py`
  Export shared artifact-judge interfaces.
- Extend `brain/cli/eval_cmds.py`
  Add artifact-judge subcommands under the existing `sb eval` group.
- Extend `brain/runtime/contracts.py`
  Strengthen artifact descriptors returned by tools.
- Extend `brain/evals/runner.py`
  Reuse shared run/case persistence helpers instead of remaining standalone.
- Extend `brain/eval/prompt_runtime.py`
  Adapt prompt-judge output to the shared judge result model.
- New `brain/eval/models.py`
  Shared models such as `ArtifactRef`, `JudgeSpec`, `JudgeOutcome`, `ArtifactEvaluationCase`, `ArtifactEvalRunSummary`.
- New `brain/eval/artifacts.py`
  Artifact normalization and loading helpers over file paths and `ToolResult.artifacts`.
- New `brain/eval/judges.py`
  Shared judge runner interface with deterministic and LLM-backed judge adapters.
- New `brain/eval/store.py`
  Shared persistence wrappers around `eval_runs`, `eval_cases`, and `eval_failures`.

Design note:

- Do not replace autotune’s judge implementation.
- Add an adapter layer so `brain/autotune/ensemble.py` can emit the new shared `JudgeOutcome` shape while keeping its current decision policy.

### 3.4 Adapter layer

Recommended location:

- canonical shared adapter control plane should be centered on `brain/mcp/`
- GitHub and bridge adapters should be normalized into a shared manifest layer under `brain/adapters/`
- agent-facing tool exposure should keep routing through existing toolsets

Recommended files:

- Extend `brain/mcp/models.py`
  Reuse existing safety/auth/cost/capability shapes where possible.
- Extend `brain/mcp/service.py`
  Accept non-MCP adapter manifests for exposure, tracing, and eval routing.
- Extend `brain/cli/mcp.py`
  Add adapter listing/reporting commands or a thin “all adapters” view if kept under `mcp`.
- Extend `brain/connectors/github.py`
  Expose manifest metadata for GitHub-backed adapter capabilities.
- Extend `brain/agent/toolsets/connectors_ext.py`
  Attach normalized adapter metadata to GitHub tools.
- Extend `brain/agent/toolsets/sandbox.py`
  Emit normalized artifact refs.
- Extend `brain/adapters/contracts.py`
- Extend `brain/adapters/registry.py`
  Promote them from legacy/simple registry to the thin normalization layer over MCP, connectors, and local artifact tools.
- New `brain/adapters/models.py`
  Shared adapter manifest models such as `AdapterManifest`, `AdapterCapability`, `AdapterArtifactPolicy`.
- New `brain/adapters/manifest_loader.py`
  Compose manifests from MCP server definitions, connector tool definitions, bridges, and artifact tools.
- New `brain/adapters/service.py`
  Read-only inventory/exposure service that feeds CLI and eval/judge flows.

Design note:

- Do not duplicate discovery/execution/approval logic already in `brain/mcp/*`.
- `brain/adapters/*` should normalize inventory and metadata; `brain/mcp/*` should remain the execution/governance engine for MCP transports.

## 4. Contracts And Models To Add

### Python models

Add the following model families:

- Task workspace models
  - `TaskWorkspaceSpec`
  - `TaskWorkspaceRecord`
  - `TaskWorkspaceLease`
  - `TaskWorkspaceExecutionPolicy`
- Registry composition models
  - `InstructionLayerRecord`
  - `InstructionRegistryEntry`
  - `SkillRegistryEntry`
  - `AgentRegistryEntry`
  - `AgentSkillBinding`
  - `AgentsSkillsRegistrySnapshot`
- Eval and artifact judge models
  - `ArtifactRef`
  - `ArtifactEvaluationCase`
  - `JudgeSpec`
  - `JudgeOutcome`
  - `JudgeSummary`
  - `ArtifactEvalRunSummary`
- Adapter models
  - `AdapterManifest`
  - `AdapterCapability`
  - `AdapterExposure`
  - `AdapterArtifactPolicy`

### JSON schema / contract additions

Prefer adding only the contracts needed for durable snapshots and cross-module exchange:

- New `contracts/runtime/agent_skills_registry.schema.json`
  Schema for payloads stored in `registry_snapshots` for the combined AGENTS/skills/agents registry view.
- New `contracts/runtime/artifact_evaluation.schema.json`
  Schema for durable artifact-judge summaries and judge details.
- New `contracts/runtime/adapter_manifest.schema.json`
  Schema for normalized adapter manifests if they are persisted or exported.

Use existing `contracts/runtime/raw_artifact.schema.json` as the base reference rather than inventing a second raw artifact format.

### Registry defaults

If committed defaults are required, extend existing registry defaults rather than creating a second registry tree:

- Extend `contracts/registry/indriya_capabilities.yaml`
  Classify new normalized adapter capabilities.
- Add `contracts/registry/adapter_profiles.yaml`
  Only if the implementation needs committed adapter defaults independent of settings-driven MCP config.

## 5. CLI Commands To Add

Add commands under existing groups first.

### Under `sb tasks`

- `sb tasks workspace prepare <task_graph_id>`
  Create or acquire an isolated workspace/worktree for a planned task.
- `sb tasks workspace show <task_graph_id>`
  Show current workspace metadata, path, lease state, and cleanup status.
- `sb tasks workspace cleanup <task_graph_id>`
  Release workspace and optionally remove the worktree.
- `sb tasks workspace list`
  Operator/debug listing across active task workspaces.

### Under `sb agents`

- `sb agents instructions`
  Print effective layered `AGENTS.md` resolution and source paths.
- `sb agents registry-snapshot`
  Export the combined agent/instruction/skill view to JSON and optionally persist via `RegistrySnapshotStore`.

### Under `sb skills`

- `sb skills registry-refresh`
  Refresh skill discovery and persist the current manifest set.
- `sb skills registry-export`
  Emit the skill portion of the combined registry snapshot.

### Under `sb eval`

- `sb eval artifact-run`
  Run shared artifact evaluation on one or more artifact paths or a task/workspace output.
- `sb eval artifact-report`
  Show the latest artifact-eval summary from `work.db`.
- `sb eval judge-list`
  List available shared judges, including deterministic and LLM-backed ones.

### Adapter inspection

Preferred initial placement:

- `sb mcp adapters`
  Unified inventory view including MCP servers plus normalized non-MCP adapters.
- `sb mcp adapters --json`
  Machine-readable manifest export.

Avoid adding a brand new top-level `sb adapters` group in phase 1 unless the command set grows beyond inspection/reporting.

## 6. Storage, Tracing, And Policy Integration

### Storage

Use existing DB boundaries:

- `work.db`
  - task workspace records
  - shared artifact-eval runs/cases/failures
  - adapter-produced artifact references when tied to task/eval execution
- `knowledge.db`
  - combined AGENTS/skills/agents registry snapshots through `registry_snapshots`
- keep existing `autotune_*` and `mcp_*` tables as-is

Recommended new migration areas:

- new `brain/db/migrations/work/<next>_task_workspaces.sql`
  Add `task_workspaces` and `task_workspace_events`
- new `brain/db/migrations/work/<next>_artifact_eval_extensions.sql`
  Add artifact-specific columns or a companion table if `eval_cases` detail is insufficient
- no new migration should duplicate `registry_snapshots`; reuse `knowledge.db`

### Tracing

Reuse the existing event log pattern used by prompt judges and MCP.

Add new event families:

- `task.workspace.prepared`
- `task.workspace.reused`
- `task.workspace.cleaned`
- `registry.agents_skills.snapshot_built`
- `registry.agents_skills.validation_failed`
- `eval.artifact.started`
- `eval.artifact.completed`
- `eval.artifact.judge_completed`
- `adapter.inventory.computed`
- `adapter.capability.exposed`

Trace payloads should include:

- `task_graph_id`, `agent_task_id`, `workspace_id`, `trace_id`
- adapter or capability identifiers
- artifact refs, not raw large payloads
- policy and permission mode summaries

### Policy integration

Reuse existing policy controls rather than inventing a second approval system:

- `plan_artifacts.permission_mode`
  Gate whether task workspaces may be materialized or execute writes
- `RunContext.permission_mode` and `RunContext.workspace`
  Carry workspace and approval context through tool execution
- `brain/mcp/policy.py` and MCP approval memory
  Remain the policy engine for MCP-backed adapters
- existing task template constraints in `brain/tasks/catalog.py`
  Should drive whether a planned task requests isolated workspace execution

For non-MCP adapters, normalize policy metadata onto the adapter manifest so the existing exposure and evaluation surfaces can treat them consistently.

## 7. Migration And Compatibility Notes

- Do not rename or repurpose `autotune_worktree_leases` in phase 1.
  Create a task-specific workspace table and reuse autotune code, not autotune’s table name.
- Do not replace `brain/agent_builder/registry.py`.
  The new shared registry composes agent manifests from it.
- Do not replace `brain/skills/registry.py`.
  Extend it to export structured data.
- Do not split eval persistence away from `eval_runs`, `eval_cases`, and `eval_failures`.
  Extend those tables only if the shared artifact-judge needs more detail.
- Do not create a second external capability governance stack beside `brain/mcp/*`.
  Shared adapter normalization should feed into the existing MCP governance concepts where applicable.
- Preserve existing CLI behavior.
  New commands should be additive and should not change current defaults for `sb tasks`, `sb agents`, `sb skills`, `sb eval`, or `sb mcp`.

## 8. Risks And Repo Assumptions

### Risks

- `brain/autotune/gitops.py` is already doing shared-quality worktree management, but it is packaged under an autotune namespace. A careless extraction could break autotune flows.
- `brain/adapters/*` and `brain/mcp/*` overlap conceptually. The implementation needs a clear boundary or the repo will end up with two competing adapter registries.
- `brain/eval/*`, `brain/evals/*`, autotune judges, grounded evals, and improvement judges already form multiple evaluation sub-systems. The shared judge framework must consolidate interfaces, not rewrite all of them at once.
- AGENTS instructions are file-layered and path-sensitive. Snapshotting them needs clear provenance and fingerprinting or drift/debugging will be poor.
- GitHub support currently exists in both connector-sync and auth-profile tool forms. The adapter plan must keep both use cases distinct: ingest/sync vs live tool action.

### Assumptions

- `work.db` remains the correct home for task, workspace, and eval execution records.
- `knowledge.db.registry_snapshots` remains the correct home for composed registry snapshots.
- existing `EventLog`-style tracing is the preferred audit path for new shared primitives.
- the repo wants additive shared primitives, not a large-scale package move.

## 9. Phased Execution Plan

### Phase 1: shared task workspace foundation

Goals:

- implement task-facing workspace models and store
- build `brain/tasks/workspaces.py` as a facade over existing `brain/autotune/gitops.py`
- add `sb tasks workspace *` commands
- emit workspace lifecycle trace events

Exit criteria:

- a planned task can create, show, and cleanup an isolated workspace
- workspace records persist in `work.db`
- no autotune behavior regresses

### Phase 2: AGENTS / skills composed registry

Goals:

- add shared registry composition in `brain/registry/agents_skills.py`
- fingerprint AGENTS layers and skill manifests
- add CLI inspection/export commands
- persist combined snapshots to `knowledge.db.registry_snapshots`

Exit criteria:

- operators can inspect effective AGENTS layers
- operators can export a combined registry snapshot
- snapshot payload validates against a contract

### Phase 3: adapter normalization layer

Goals:

- add normalized adapter manifest models
- compose manifests from MCP config, GitHub connector/tool metadata, and artifact-producing local tools
- expose unified adapter inventory in CLI
- attach policy and artifact metadata consistently

Exit criteria:

- one inventory command can show MCP and non-MCP adapters in a single normalized shape
- GitHub and local artifact tools have manifest metadata compatible with shared evaluation

### Phase 4: shared eval + artifact judge framework

Goals:

- add artifact refs and judge outcome models
- add shared persistence wrappers over `eval_runs`, `eval_cases`, `eval_failures`
- adapt prompt judges and artifact evals into the shared model
- add `sb eval artifact-*` commands

Exit criteria:

- artifact evaluations persist through existing eval tables
- prompt judges and artifact judges can be reported in a consistent shape
- adapter and task-produced artifacts can be judged without bespoke per-subsystem storage

## File-By-File Proposed Change List

### Existing files to extend

- `brain/cli/__init__.py`
  Wire any new command registrations if needed.
- `brain/cli/tasks.py`
  Add workspace lifecycle commands.
- `brain/cli/agents.py`
  Add effective-instructions and registry snapshot commands.
- `brain/cli/skills.py`
  Add registry refresh/export commands.
- `brain/cli/eval_cmds.py`
  Add artifact-eval commands.
- `brain/cli/mcp.py`
  Add unified adapter inventory/report view.
- `brain/tasks/planner.py`
  Annotate plan artifacts with workspace intent/requirements.
- `brain/runtime/contracts.py`
  Add normalized workspace and artifact-ref contracts.
- `brain/agent/instructions.py`
  Add fingerprints and richer metadata for layered AGENTS inspection.
- `brain/skills/registry.py`
  Add structured export/snapshot support.
- `brain/agent_builder/registry.py`
  Add export helpers if the composed registry needs them.
- `brain/eval/__init__.py`
  Export new shared models/services.
- `brain/eval/prompt_runtime.py`
  Emit shared judge outcomes.
- `brain/evals/runner.py`
  Reuse shared eval store helpers.
- `brain/mcp/models.py`
  Reuse or extend canonical safety/auth/cost metadata for normalized adapters.
- `brain/mcp/service.py`
  Accept normalized adapter inventory for exposure/eval/reporting.
- `brain/connectors/github.py`
  Add manifest metadata for GitHub adapter capabilities.
- `brain/agent/toolsets/connectors_ext.py`
  Tag GitHub tools with normalized adapter metadata.
- `brain/agent/toolsets/sandbox.py`
  Emit richer artifact refs.
- `brain/adapters/contracts.py`
- `brain/adapters/registry.py`
  Convert from a narrow registry into a normalization layer.
- `brain/registry/__init__.py`
  Export new registry composition helpers.
- `brain/db/topology.py`
  Only if new tables or domains need to be registered explicitly.
- `contracts/registry/indriya_capabilities.yaml`
  Extend capability classification for normalized adapters.
- `docs/reference/cli.md`
  Document new commands.
- `README.md`
  Update command family summary only after implementation lands.

### New files to create

- `brain/tasks/workspace_models.py`
- `brain/tasks/workspaces.py`
- `brain/tasks/workspace_store.py`
- `brain/registry/models.py`
- `brain/registry/agents_skills.py`
- `brain/registry/validators.py`
- `brain/eval/models.py`
- `brain/eval/artifacts.py`
- `brain/eval/judges.py`
- `brain/eval/store.py`
- `brain/adapters/models.py`
- `brain/adapters/manifest_loader.py`
- `brain/adapters/service.py`
- `contracts/runtime/agent_skills_registry.schema.json`
- `contracts/runtime/artifact_evaluation.schema.json`
- `contracts/runtime/adapter_manifest.schema.json`
- `brain/db/migrations/work/<next>_task_workspaces.sql`
- `brain/db/migrations/work/<next>_artifact_eval_extensions.sql`
- `docs/guides/task-workspaces.md`
- `docs/guides/registry-and-skills.md`
- `docs/guides/artifact-evals.md`

## Recommended Order Of Implementation

1. Task workspace foundation in `brain/tasks/`
2. AGENTS / skills composed registry in `brain/registry/`
3. Adapter normalization in `brain/adapters/` with `brain/mcp/` integration
4. Shared artifact-judge framework in `brain/eval/`
5. CLI/docs polish and snapshot/export ergonomics

Reasoning:

- workspaces are the execution substrate for task-produced artifacts
- registry composition is low-risk and unblocks adapter/eval routing metadata
- adapter normalization should happen before shared artifact judging so evals target a stable manifest shape
- shared judges should land after artifact refs and adapter metadata are consistent

## Test Strategy

### Unit tests

- `tests/tasks/test_task_workspaces.py`
  Workspace creation, reuse, cleanup, policy gating, and path validation.
- `tests/registry/test_agents_skills_registry.py`
  Layered AGENTS resolution, skill discovery merge, snapshot export, drift detection.
- `tests/adapters/test_adapter_manifests.py`
  MCP, GitHub, bridge, and artifact-tool manifest normalization.
- `tests/eval/test_artifact_judges.py`
  Artifact ref normalization, judge execution, persistence, and summary aggregation.

### Integration tests

- extend `tests/autotune/*`
  Verify task workspace layer does not break autotune worktree behavior.
- extend `tests/mcp/test_mcp_phase2.py`
  Verify normalized adapter inventory interoperates with existing MCP exposure and tracing.
- extend `tests/e2e/test_goldens.py`
  Verify shared eval store changes remain compatible with current golden harness.
- add `tests/cli/test_shared_primitives_cli.py`
  Exercise `sb tasks workspace`, `sb agents instructions`, `sb skills registry-refresh`, and `sb eval artifact-run`.

### Schema / persistence tests

- validate new `contracts/runtime/*.schema.json` contracts
- add migration tests that assert new `work.db` tables coexist with existing eval/task tables
- add snapshot round-trip tests through `RegistrySnapshotStore`

### Trace/policy tests

- assert new event types are emitted with `trace_id`, workspace IDs, and artifact refs
- verify write-capable workspace actions remain gated by existing permission modes

## Examples And Docs To Add

- `docs/guides/task-workspaces.md`
  Explain how a task gets an isolated workspace, how cleanup works, and how it relates to permission mode.
- `docs/guides/registry-and-skills.md`
  Explain layered AGENTS resolution, skill discovery, and snapshot promotion.
- `docs/guides/artifact-evals.md`
  Explain artifact refs, judge types, and `sb eval artifact-*` usage.
- `docs/reference/cli.md`
  Add the new commands under `tasks`, `agents`, `skills`, `eval`, and `mcp`.
- optional example fixtures under `tests/fixtures/`
  - sample AGENTS layers
  - sample skill packs
  - sample artifact outputs for judge tests

## Summary Recommendation

The repo already contains most of the primitives in partial form. The right implementation path is composition and extraction, not reinvention:

- build the shared task workspace manager in `brain/tasks/` on top of existing autotune git/worktree code
- compose AGENTS, skills, and agent manifests through `brain/registry/` and persist snapshots in `knowledge.db`
- treat `brain/mcp/` as the canonical external capability governance plane and normalize non-MCP adapters around it
- unify artifact judging in `brain/eval/` while reusing `work.db` eval tables and existing prompt/autotune judge patterns

That approach stays aligned with current modules, storage, tracing, and CLI patterns already present in the repo.
