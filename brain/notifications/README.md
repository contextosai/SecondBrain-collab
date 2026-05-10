# brain/notifications — Typed Notification Inbox

First-party SB notification center. Distinct from `brain.inbox_state`
(which is the Gmail/Calendar mailbox surface) — this package holds
typed, severity-graded operator notifications from inside SB:
background-session completions, autopilot run outcomes, orphan-sweeper
alerts, `@agent`-directed messages.

Pattern lifted from the managed-agents umbrella doc: polymorphic
`recipient_type` (`user` or `agent`) so the same store serves both
"tell me when my scheduled job finishes" and "tell the travel agent a
follow-on ticket was filed for them."

---

## Quick start

```bash
sb notifications list                   # Default: unarchived across all recipients
sb notifications list --unread --json   # Just unread, JSON out
sb notifications list --severity action_required
sb notifications list --agent travel-agent
sb notifications show <id>              # Full body
sb notifications read <id> [<id> ...]   # Mark read (or --all)
sb notifications archive <id>           # Hide from default list
sb notifications clear --archived-only  # Delete archived
sb notifications emit "session.completed" -s "Daily triage done"
```

Programmatic:

```python
from brain.notifications import notify_user, notify_agent

notify_user(
    "session.completed",
    subject="Daily triage done",
    body="Reaped 3 stale inbox items.",
    severity="info",
    subject_type="background_session",
    subject_id="bg_abcdef",
)

notify_agent(
    "travel-agent",
    "trip.followup",
    subject="Flight leg changed — re-plan?",
    severity="attention",
    subject_type="issue",
    subject_id="iss_1234",
)
```

---

## Model

| Field | Notes |
|-------|-------|
| `notification_id` | Auto-generated `n_...` slug |
| `recipient_type` | `user` \| `agent` |
| `recipient_id` | Empty for default user, agent slug for agent recipients |
| `type` | Short dotted event name — `session.completed`, `autopilot.failed`, `decision.emitted` |
| `severity` | `info` \| `attention` \| `action_required` |
| `subject` / `body` | Short headline + optional markdown detail |
| `subject_type` / `subject_id` | Back-ref to the object the notification is about |
| `read` / `archived` | Boolean flags + their timestamps |
| `metadata` | Free-form JSON dict |

State is persisted in `<state_dir>/notifications.db` — deliberately its
own SQLite file, not part of the main runtime topology, so the feature
ships without touching any other schema stream.

---

## Standard event types

Conventions, not enforced — but keep them stable so downstream automation
can filter reliably:

| Event | Emitted by | Severity |
|-------|-----------|----------|
| `session.completed` | `BackgroundSession` finish | info |
| `session.failed` | `BackgroundSession` terminal failure | attention |
| `session.swept` | Daemon sweeper reaping an orphan | attention |
| `autopilot.run_completed` | A scheduled autopilot finishing | info |
| `autopilot.run_failed` | Scheduled autopilot terminal failure | attention |
| `decision.emitted` | Agent-emitted `RuntimeDecisionRecord` | info |
| `approval.required` | Gateway flagged an approval | action_required |

---

## Integration with the daemon

`SweeperWorker(notify=True)` emits `session.swept` on each reaped row so
crashed/stuck background sessions surface in the inbox. Other workers
can emit by calling `notify_user(...)` directly — no coupling required.

---

## Testing

`tests/infra/test_managed_agents_addons_part2.py` covers CRUD, filters,
counts, emit helpers, and the `sb notifications` CLI.
