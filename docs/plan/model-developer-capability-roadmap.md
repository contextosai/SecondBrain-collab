# Model Developer Capability Roadmap

Status: active
Date: 2026-04-28
Component scope: `brain/runtime/`, `brain/db/`, `brain/cli/`, `brain/context/`, `brain/background_sessions/`, `brain/policies/`, `brain/providers/`, `brain/quality/`, `brain/memory/`, `brain/serve/`, `serve-ui/`

## Current Baseline

The first implementation slice has landed as a CLI and JSON contract layer. It
adds audit-oriented runtime contracts, database tables, CLI surfaces, generated
CLI schema updates, and tests while preserving local/offline defaults.

The second implementation slice is in progress. Serve API facades now expose
the main CLI-first contracts, and the browser UI has a diagnostics page that
aggregates context health, providers, routing, policy simulation, approvals,
memory review, and replay evidence.

## Goals

- expose model runtime behavior in a form operators can inspect and trust
- make context provenance, provider routing, policy simulation, approvals,
  replay evidence, and memory promotion review first-class audit concepts
- keep CLI and `--json` outputs as the stable public contract before adding
  richer UI surfaces
- keep durable memory conservative: proposals enter review, not automatic writes

## Delivered In CLI/JSON Slice

- [x] Shared runtime contracts:
  `RuntimeEventRecord`, `ContextProvenanceRecord`, `ProviderCapability`,
  `PolicySimulationResult`, `ApprovalLedgerRecord`, and `ReplayEvidenceLink`.
- [x] Audit schema migrations:
  `runtime_event_records`, `context_provenance_records`,
  `provider_route_decisions`, `policy_simulation_runs`,
  `approval_decision_ledger`, and `quality_replay_evidence_links`.
- [x] Topology ownership updates for all new runtime/work tables.
- [x] `sb context compile --json` includes `provenance_records`.
- [x] `sb context doctor --json` reports file hash freshness, vector coverage,
  promoted artifact checks, memory index health, and context budget settings.
- [x] `sb sessions show --json` includes normalized `runtime_events`,
  checkpoints, artifacts, approval waits, and `resume_hints`.
- [x] `sb sessions branch ... --from-checkpoint ... --goal ... --json`.
- [x] `sb sessions recover ... --action resume|expire|cancel --json`.
- [x] Shared chat stream event constants are derived from runtime contracts.
- [x] `sb policy simulate --json` for command/tool/action dry-runs.
- [x] `sb approvals ledger --json` for cross-surface approval audit records.
- [x] `sb providers matrix --json` and `sb providers routes --json`.
- [x] `sb quality replay-create --quality-run-id|--trace-id|--session-id --json`.
- [x] `sb memory review-list/show --json` include provenance, confidence,
  contradiction flags, and evidence refs.
- [x] `sb memory review-summary --json` unifies pending proposals, promoted
  evidence, and applied memory IDs.
- [x] `brain/ui_schema/cli_schema.json` regenerated with the new commands.

## TODO: Serve API Facades

- [x] Add typed route payloads for the first CLI-first JSON contracts:
  context doctor, session runtime events/recovery, policy simulation, approval
  ledger, provider matrix/routes, replay evidence, and memory review summary.
- [x] Add route-level tests for the new payloads under `tests/infra/test_*serve*.py`.
- [x] Keep route payloads additive and compatible with the CLI schema contracts.
- [ ] Decide which audit tables should be actively written by runtime producers
  versus projected from existing stores on read.
- [ ] Add a dedicated context compile/provenance serve facade after the context
  page is ready to consume per-compile provenance records.

Verification:

```bash
pytest -q tests/infra/test_*serve*.py -k "context or session or policy or approval or provider or quality or memory"
```

## TODO: Serve UI Operator Surfaces

- [ ] Context: show provenance records beside compiled context, with freshness,
  promotion state, citation anchor, and source hash status.
- [x] Context: add a compact doctor panel with file, vector, promoted artifact,
  memory index, and budget warnings.
- [ ] Operations/Sessions: render normalized runtime events as a timeline and
  expose branch/recover actions from resume hints.
- [x] Approvals: add an audit ledger view that separates pending action from
  historical approval decisions.
- [x] Providers: add matrix and route diagnostics, including actual model,
  fallback count, failures, setup requirements, and estimated cost.
- [ ] Quality: add replay-create actions from quality run, trace, and session
  detail views.
- [x] Quality: show replay evidence links.
- [x] Memory: add review summary, evidence refs, contradiction flags, and
  confidence indicators to pending review flows.
- [x] Keep raw JSON behind collapsed diagnostics panels, not the default view.
- [ ] Move diagnostics drilldowns into the relevant Context, Sessions,
  Approvals, Providers, Quality, and Memory pages after the aggregate page is
  validated.

Verification:

```bash
npm run test
npm run build
pytest -q tests/infra/test_*serve*.py
```

## TODO: Contract Drift And Evidence Hardening

- [ ] If a new stream event type is added, update
  `brain/serve/chat_runtime.py`, `serve-ui/src/lib/chat.ts`, and
  `serve-ui/src/pages/ChatPage.tsx` in the same diff.
- [ ] Add contract tests that compare backend stream event types with frontend
  handled event types.
- [ ] Backfill or project `runtime_event_records` from existing session and
  observation stores where needed.
- [ ] Persist provider route decisions and approval ledger rows directly when
  runtime producers make those decisions.
- [ ] Add replay evidence promotion states to quality views once replay cases
  are promoted or rejected.

Verification:

```bash
pytest -q tests/infra/test_background_sessions.py tests/chat -k "session or event or approval"
npm run test
```

## Non-Goals

- Live provider, web, MCP, or external integration calls by default.
- Automatic durable memory writes from model suggestions.
- Replacing existing command behavior or removing compact human output.
- Making the browser UI the source of truth before CLI JSON contracts stabilize.

## Done Means

- CLI JSON contracts remain stable and additive.
- Serve routes expose the same payload shapes without duplicating business logic.
- Serve UI gives operators provenance, policy, provider, approval, replay, and
  memory-review visibility without opening raw database tables.
- Tests cover CLI schema drift, route payloads, stream event drift, and UI
  rendering for the new diagnostics.
