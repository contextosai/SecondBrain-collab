# Use-Case Example Assets

This directory contains synthetic, local-first fixtures for exercising
SecondBrain across multiple work dimensions: personal knowledge, release ops,
engineering context, incidents, meetings, support, marketing, analytics, and
governance.

The fixtures are intentionally small enough to inspect by hand, but connected
enough to test retrieval, context packing, decision extraction, integration
sync, and approval-aware workflows.

## Quick Setup

Seed the fixtures into a local vault:

```bash
scripts/sb-use-cases-setup
```

Then run a citation-first retrieval loop:

```bash
sb ingest vault/
sb context index
sb ask "What release, customer, and support risks need attention?" --no-synthesize
sb pack "Prepare an operator brief for the auth rollout" --md
```

Pass a vault path if you are using a repo-local or temporary workspace:

```bash
scripts/sb-use-cases-setup "$SB_VAULT_DIR"
```

## Use-Case Matrix

The machine-readable version lives in
[`use_case_matrix.json`](use_case_matrix.json). The table below is the human
index.

| Use case | Primary user | Data shape | Surface | Side-effect level |
| --- | --- | --- | --- | --- |
| Inbox to searchable knowledge | Individual operator, release manager | Markdown notes | `sb ingest`, `sb ask`, `sb pack` | Writes vault/index state |
| GitHub timeline ingestion | Platform engineer | JSONL issue/PR events | `sb integrations add-github`, `sync` | Writes normalized source artifacts |
| MCP incident ingestion | SRE, ops engineer | JSON tool payload | `sb integrations add-mcp`, `sync` | Writes normalized source artifacts |
| Incident response plan | Incident commander | Markdown incident note | `/incident-flow`, `/failed-run-fix` | Approval-gated task execution |
| Meeting decisions and actions | Product or team lead | Meeting transcript/note | `sb decisions meeting`, `/meeting-flow` | Writes decision/action records |
| Support escalation synthesis | Support lead, product lead | JSONL tickets | `sb ingest`, `sb ask`, `sb pack` | Read-mostly, index writes |
| Marketing campaign planning | Marketer, growth operator | Markdown campaign brief | `sb marketer plan`, `sb ask` | Optional provider synthesis |
| Personal operator review | Individual operator | Markdown review note | `sb today`, `sb ask`, memory/context | Read-mostly, optional memory writes |
| Product metrics analysis | PM, data analyst | CSV metrics | `sb data-agent ask`, context pack | Read-only analysis |
| Governance and approvals | Operator, security reviewer | Markdown policy notes | `sb ask`, `sb pack`, approval modes | Read-only until approved |

## Scenario Tracks

### Release And Incident Timeline

- 2026-02-10: a team planning meeting sets auth release constraints.
- 2026-02-11: GitHub activity shows auth-related issue and PR churn.
- 2026-02-12: canary rollout triggers an auth timeout incident.
- Inbox, MCP payloads, support tickets, and metrics capture follow-up context.

### Customer And Product Feedback

- Support escalations show enterprise login failures after the auth rollout.
- Product usage metrics show conversion and ticket pressure by segment.
- The marketing brief turns product telemetry into a governed campaign plan.

### Personal And Governance Context

- The focus review captures individual commitments and blocked attention.
- The approval policy note gives retrieval and context-pack examples safety
  constraints to reason over before tool execution.

## Fixture Map

- `inbox/rollout-checklist.md`: release gate blockers and owner actions.
- `meeting/team-sync-2026-02-10.md`: decisions, risks, actions, and open
  questions from a product/platform sync.
- `incidents/auth-timeout-2026-02-12.md`: incident context for triage and task
  planning.
- `github/github_events.jsonl`: repo-aligned default GitHub event feed name
  (`01_inbox/github_events.jsonl` after setup).
- `github/platform_events.jsonl`: legacy compatibility sample retained for
  older local scripts and config.
- `mcp/incidents_payload.json`: sample MCP tool response shape with cursor data.
- `support/customer-escalations.jsonl`: synthetic support tickets tied to auth
  rollout risk.
- `marketing/reactivation-brief.md`: governed campaign-planning prompt material.
- `personal/focus-review.md`: personal daily review and open-loop fixture.
- `research/runtime-eval-notes.md`: research/eval notes for grounded synthesis.
- `analytics/product-usage.csv`: structured metrics for analytical questions.
- `governance/approval-policy-review.md`: safety and approval-mode material.

## Focused Prompts

Use these after seeding and ingesting the fixtures:

```bash
sb ask "Which auth rollout blockers are still unresolved?" --no-synthesize
sb ask "Which customer escalations should change the release decision?" --no-synthesize
sb ask "What did the team decide about rollback evidence?" --no-synthesize
sb pack "Prepare a cross-functional auth rollout brief" --md
```

Provider-backed or domain-specific follow-ups:

```bash
sb decisions meeting examples/use-cases/meeting/team-sync-2026-02-10.md \
  --meeting-title "Weekly Product+Platform Sync" \
  --meeting-date 2026-02-10

sb data-agent ask "Compare auth timeout rate, ticket count, and conversion by segment."
sb marketer plan "Create a careful reactivation campaign from examples/use-cases/marketing/reactivation-brief.md"
```

Chat workflow examples:

```text
/incident-flow examples/use-cases/incidents/auth-timeout-2026-02-12.md --run --approve-plan --yes
/meeting-flow review examples/use-cases/meeting/team-sync-2026-02-10.md --meeting-title "Weekly Product+Platform Sync" --meeting-date 2026-02-10 --yes
/weekly-ops-flow --trace-limit 50
/automation-status --max-stale-24h 2 --max-failing 0
```

## Maintenance Notes

If you add, remove, or rename a fixture, update all of these in the same diff:

- `examples/use-cases/use_case_matrix.json`
- `examples/use-cases/README.md`
- `scripts/sb-use-cases-setup`
