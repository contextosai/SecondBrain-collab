# Usability Test Plan

## 1) Objective
Validate that users can run, trust, and debug SecondBrain workflows in the macOS app with full CLI parity coverage.

## 2) Participants
- 6-8 participants:
  - 4 existing CLI users
  - 2-4 new users with terminal familiarity

## 3) Method
- Moderated sessions (45-60 min each).
- Think-aloud protocol.
- Capture task completion, error points, and confidence ratings.

## 4) Core Scenarios and Acceptance Criteria
## Scenario A: First-run onboarding
Task:
1. Select workspace.
2. Connect/start daemon.
3. Complete checklist (ingest, search, chat).

Acceptance criteria:
- 90% complete without facilitator intervention.
- Median completion <= 8 minutes.

## Scenario B: Run side-effect command with approval
Task:
1. Open command palette.
2. Execute a side-effecting command.
3. Resolve approval request.
4. Inspect run trace and artifact diff.

Acceptance criteria:
- 90% correctly identify side effect before approval.
- 90% can locate approval inbox within 10 seconds.
- 80% can find trace details without guidance.

## Scenario C: Search to chat with pack handoff
Task:
1. Run unified search.
2. Open and inspect result.
3. Start chat with selected results.
4. Save as context pack.

Acceptance criteria:
- 85% complete end-to-end without dead-end navigation.
- 90% understand that pack captures reusable context.

## Scenario D: Full parity execution
Task:
1. Find a less common command.
2. Run in structured mode.
3. Re-run in raw mode.

Acceptance criteria:
- 100% of tested commands discoverable from palette.
- 90% can run command in <= 3 interactions from palette.

## Scenario E: Automation preset setup
Task:
1. Save command as preset.
2. Schedule automation.
3. Verify it appears in Automations list.

Acceptance criteria:
- 80% complete scheduling flow without CLI fallback.

## 5) Metrics
- Task success rate.
- Time on task.
- Misclicks/navigation reversals.
- Self-reported confidence before approving side effects.
- Per-screen SUS-style usability score.

## 6) Failure Taxonomy
- Discoverability failure (can’t find function).
- Comprehension failure (misunderstood impact).
- Recovery failure (cannot recover from error/offline state).
- Parity failure (CLI command unavailable or unclear in UI).

## 7) Exit Criteria for Release Candidate
- No critical parity failures.
- Approval comprehension >= 90%.
- Top 3 navigation pain points addressed and retested.
