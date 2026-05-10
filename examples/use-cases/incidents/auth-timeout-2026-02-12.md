# Incident: Auth Timeout Spike

Date: 2026-02-12
Severity: SEV-2
Service: auth-api

## Situation

- API auth timeout errors increased from 0.4% to 7.9% after release `2026.02.12-rc1`.
- Customer reports indicate intermittent login failures in `us-east` and `eu-west`.
- Release gate SLO breached for p95 auth latency (+58% over baseline).

## Known context

- Rollout started at 13:05 UTC.
- Cache invalidation job ran at 13:11 UTC.
- DB connection saturation observed at 13:14 UTC.
- Canary shard had retry multiplier set to `3` (baseline is `1`).

## Required actions

- Action: @oncall roll back release due: 2026-02-12T13:35:00Z
- Action: @platform verify migration `auth_session_idx_v3` lock contention due: 2026-02-12T13:45:00Z
- Action: @sre publish status update every 15m in `#incident-auth` due: 2026-02-12T13:40:00Z
- Action: @db validate connection pool limits for canary shard due: 2026-02-12T14:00:00Z

## Evidence links

- Dashboard: https://grafana.example/auth-timeouts
- Runbook: https://ops.example/runbooks/auth-timeout
- Incident channel: https://chat.example/incidents/auth-timeout-2026-02-12

## Open questions

- Did migration `auth_session_idx_v3` complete before traffic shift?
- Are retry settings amplifying DB load under partial cache misses?
