# SecondBrain Key Use-Cases

Use this document as a prioritization map. For runnable end-to-end flows, use
`docs/use-case-playbooks.md`.

## Recommended first 6 (in order)

| Priority | Use-case | Why first | Automation potential |
|---|---|---|---|
| 1 | Inbox auto-ingestion and grounded Q&A | Fastest value with almost no setup | High |
| 2 | GitHub context ingestion (poll/webhook/backfill) | Adds engineering execution memory | High |
| 3 | MCP-fed ingestion (Jira/incident/support style feeds) | Makes external systems pluggable | High |
| 4 | Incident triage to task graph | Reduces MTTR and manual coordination | Medium |
| 5 | Meeting notes to decisions and actions | Preserves decision quality and accountability | Medium |
| 6 | Weekly ops cockpit | Single pane of health for release risk | Medium |

## Playbook index

| Playbook | Primary commands | Success output |
|---|---|---|
| Inbox to searchable knowledge | `sb integrations add-inbox`, `sb integrations run-due`, `sb ask` | New inbox docs show up in answers with citations |
| GitHub timeline ingestion | `sb integrations add-github`, `sb integrations sync`, `sb integrations github-backfill` | Markdown artifacts under `vault/02_sources/github/...` |
| MCP connector ingestion | `sb integrations add-mcp`, `sb integrations sync` | Markdown artifacts under `vault/02_sources/mcp/...` |
| Incident response runbook | `/incident-flow`, `/failed-run-fix` | Task graph with actionable steps and recovery plan |
| Meeting-to-decisions pipeline | `sb decisions meeting`, `/meeting-flow` | Decision records and follow-ups persisted |
| Weekly ops review | `/weekly-ops-flow`, `/automation-status`, `sb traces gate` | Weekly summary + release gate recommendation |

Detailed walkthroughs: `docs/use-case-playbooks.md`.

## Additional high-value use-cases

### Governed registry rollouts

```bash
sb registry list --scope task_templates
sb registry show task_templates --snapshot active --json   # falls back to layered virtual active if DB is empty
sb registry set task_templates --file ./payload.yaml --snapshot canary
sb registry diff task_templates --from active --to canary
sb registry promote task_templates canary --to active
```

### Multi-agent delegation via A2A

```bash
sb tasks plan "Investigate flaky CI tests" --delegate-step s2 --a2a-to-agent researcher
sb a2a status
sb a2a dlq --limit 20
```

### Research and prototype acceleration

```bash
sb research brief --daily
sb research prototype https://example.com/paper --scaffold
```

### ADK builder scaffold generation

```bash
sb agents build-adk "Design a multi-agent builder for release + incident operations."
```

### Session continuity and auditability

```bash
sb chat --session sprint-ops-2026w07
sb sessions show sprint-ops-2026w07 --json
sb traces list --limit 20
```
