# Reactivation Campaign Brief

Date: 2026-02-13
Owner: @growth
Related release: 2026.02.12-rc1

## Objective

Win back dormant admins who previously abandoned onboarding during auth setup,
without sending broad campaign traffic while the auth rollout is paused.

## Audience

- Segment A: admins who started SSO setup in the last 60 days but did not finish.
- Segment B: teams with audit-export interest and no active incident ticket.
- Exclude: accounts with open P1/P2 support tickets, active incident mentions, or
  enterprise CSM hold flags.

## Evidence

- Support tickets show enterprise anxiety around login reliability.
- Product usage metrics show enterprise conversion fell while auth timeout rate
  increased.
- The release checklist requires rollback ownership before external messaging.

## Guardrails

- Do not promise full GA until canary stability is confirmed for one business day.
- Prefer helpful setup guidance over urgency-based copy.
- Route enterprise accounts through CSM review before sending.

## Draft Ask

Create a campaign plan with segments, exclusion rules, approval gates, and a
measurement plan. Include one conservative email concept and one in-app message.
