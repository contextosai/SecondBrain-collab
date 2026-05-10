# SecondBrain Use-Case Playbooks

Operator-grade, copy-paste playbooks for the highest-value SecondBrain workflows.

## Prerequisites

1. Initialize environment and database.

```bash
uv sync
sb doctor
```

2. Seed demo inputs (optional but recommended).

```bash
scripts/sb-use-cases-setup
```

## Playbook 1: Inbox -> Searchable Knowledge in 5 Minutes

Goal: auto-ingest notes dropped into inbox and answer grounded questions.

1. Register inbox integration.

```bash
sb integrations add-inbox inbox_default --path 01_inbox --interval-seconds 300
```

2. Run due sync once.

```bash
sb integrations run-due
```

3. Ask a grounded question.

```bash
sb ask "What are the rollout blockers mentioned in recent inbox notes?"
```

4. Validate.
- `sb integrations runs inbox_default --limit 1` shows `completed` or `dry_run`.
- Answer includes citations to files under `vault/01_inbox/`.

## Playbook 2: GitHub Timeline Ingestion (Local feed + backfill)

Goal: keep issue/PR history searchable for engineering decisions.

1. Add GitHub integration using sample feed.

```bash
sb integrations add-github github_platform \
  --repo acme/platform \
  --events-file 01_inbox/github_events.jsonl
```

2. Sync into normalized artifacts.

```bash
sb integrations sync github_platform
```

3. Optional API backfill (if `GITHUB_TOKEN` is configured).

```bash
sb integrations github-backfill github_platform --kind both --state all --limit 100
```

4. Validate.
- Files exist under `vault/02_sources/github/acme_platform/`.
- `sb ask "What changed in platform auth PRs?"` cites those artifacts.

## Playbook 3: MCP Adapter Ingestion (Pluggable external systems)

Goal: ingest data from MCP servers/tools (Jira, support, incident, CRM-style feeds).

1. Add MCP integration.

```bash
sb integrations add-mcp mcp_incidents \
  --server ops_mcp \
  --tool list_incidents \
  --args-json '{"state":"open","limit":50}' \
  --record-path records \
  --id-field id \
  --title-field title \
  --body-field body \
  --updated-at-field updated_at \
  --url-field url \
  --cursor-arg since \
  --cursor-field next_cursor
```

2. Sync.

```bash
sb integrations sync mcp_incidents
```

3. Validate.
- Files exist under `vault/02_sources/mcp/ops_mcp_list_incidents/`.
- `sb integrations show mcp_incidents --json` contains `config.cursor_value`.
- Next sync reuses cursor for incremental pulls.

## Playbook 4: Incident Note -> Executable Response Plan

Goal: convert incident text into actionable plan and runbook.

1. Run chat and triage incident.

```bash
sb chat --agent-profile workflow --think-level medium
```

2. In chat:

```text
/incident-flow examples/use-cases/incidents/auth-timeout-2026-02-12.md --run --approve-plan --yes
```

3. If blocked/failed, run recovery helper:

```text
/failed-run-fix <task_graph_id>
```

4. Validate.
- Incident triage table is produced.
- Task graph ID is created and can be inspected with `sb tasks status <task_graph_id>`.

## Playbook 5: Meeting Notes -> Decisions + Follow-ups

Goal: enforce decision capture and ownership from team meetings.

1. Run extraction from CLI.

```bash
sb decisions meeting examples/use-cases/meeting/team-sync-2026-02-10.md \
  --meeting-title "Weekly Product+Platform Sync" \
  --meeting-date 2026-02-10
```

2. Optional guided chat flow.

```bash
sb chat --agent-profile workflow
```

```text
/meeting-flow review examples/use-cases/meeting/team-sync-2026-02-10.md --meeting-title "Weekly Product+Platform Sync" --meeting-date 2026-02-10 --yes
```

3. Validate.
- Decision records are created under your configured decision output paths.
- Follow-up tasks include owner and due-date semantics.

## Playbook 6: Weekly Ops Cockpit

Goal: get weekly operational status across integrations, traces, and release risk.

1. Integration and automation health.

```bash
sb integrations health --max-stale-24h 2 --max-failing 0
```

2. Release gate signal.

```bash
sb traces gate --limit 50
```

3. Chat summary flow.

```bash
sb chat --agent-profile workflow
```

```text
/weekly-ops-flow --trace-limit 50
/automation-status --max-stale-24h 2 --max-failing 0
```

4. Validate.
- Weekly summary includes gate recommendation and key drifts.
- Threshold breaches are explicit for stale/failing integrations.

## Recommended automation sequence

1. Automate Playbook 1 + 2 first (`run-due`, `watch`, or `daemon`).
2. Add Playbook 3 for MCP-backed systems with cursor checkpoints.
3. Schedule Playbook 6 weekly and route results to owners.
