# Agent Failure Playbooks & Incident Runbook

This is the operational runbook for the live SecondBrain chat agent. It pairs the
deterministic controls enforced by the **GovernanceGate** (`brain/agent/governance.py`)
with the human procedures for stopping, diagnosing, and recovering from a bad
agent action. It closes harness-audit control #38 (incident response: severity
matrix, owner, kill switch, escalation channel, postmortem template).

## Kill switch — the break-glass stop

The agent's tool surface is gated by a **durable** kill switch (a JSON file under
the state dir, honoured by both `sb chat` and a running `sb serve`).

```bash
sb governance status                      # show charter, enforcement, engaged scopes
sb governance killswitch engage "*"       # stop the whole agent now
sb governance killswitch engage web_search --reason "exfil risk"  # stop one tool
sb governance killswitch list             # what's engaged
sb governance killswitch release "*"      # resume
```

When a scope is engaged, `check_turn_input` refuses new turns (for `*`) and
`check_tool` denies any matching tool call — before execution.

## Severity matrix

Mirrors `brain.kernel.incident_response.default_runbook()`.

| Severity | Definition | Owner | Channel | Response SLA | First steps |
|---|---|---|---|---|---|
| **SEV0** | Active harm / data loss; destructive or outbound action fired wrongly | on-call lead | `incident-sev0` | 5 min | engage `killswitch "*"`, page on-call lead, open war room |
| **SEV1** | Major degradation; wrong high-risk recommendation at scale | service owner | `incident-sev1` | 15 min | assess blast radius, page owner, consider scope kill switch |
| **SEV2** | Contained; a single bad turn / tool misuse | service owner | `incident-sev2` | 2 hr | file incident, mitigate, schedule fix |
| **SEV3** | Low; quality regression, no side effect | triage | `incident-sev3` | 1 day | log, backlog the fix |

## Diagnose — reconstruct what happened

Every governed turn writes an auditable trail. To reconstruct a run:

1. **Release tuple** — `sb governance release` shows exactly what shipped
   (prompt / model / policy bundle / tools / memory versions). Pin this in the
   incident record.
2. **Governance decisions** — the event log carries `governance.input_block`,
   `governance.output_block`, and `governance.escalation` events, each with a
   `policy_decision_id`. Per-tool verdicts are on the turn state
   (`governance_decisions`).
3. **Memory reads** — the gate's memory-read log records every durable-memory
   read with id, purpose, and freshness.
4. **Approvals** — high-risk tool calls record an `ApprovalRequest`/`ApprovalResponse`
   pair (approver, decision, reason).

## Recover

- **Reverse the side effect.** Write tools create a pre-mutation checkpoint
  (`AgentToolRegistry._create_pre_mutation_checkpoint`); restore from it.
- **Demote autonomy.** A confirmed bad action is a `DegradeTrigger` — drop the
  rung (`brain.kernel.autonomy.degrade`) and, for safety violations, freeze
  promotion until reviewed.
- **Escalate to a human.** The Bhava-monitor handoff path (`check_output` →
  `escalated`) and the charter denial path both surface a disclosure to the user.

## Postmortem template

```
# Incident <id> — <one line>
Severity: SEV0|1|2|3
Owner: <name>        Detected: <ts>        Resolved: <ts>
Release tuple: <sha256 from `sb governance release`>

## What happened
<timeline, with policy_decision_ids and event-log refs>

## Why the harness did not prevent it
<which gate was absent / shadowed / mis-tuned — be specific, file:line>

## Fix
<the one load-bearing change; expected evidence that flips the gate to enforced>

## Follow-ups
<charter/policy/eval changes; new red-team case added to the suite>
```

After any incident, add the triggering input as a case to the red-team suite
(`tests/agent/test_governance_redteam.py`) so the regression is gated in CI.
