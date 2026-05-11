"""Gateway preflight diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from brain.agent_runtime import PermissionPolicy
from brain.config import get_settings
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.gateway.config import GatewayConfig, default_gateway_config_path, load_gateway_config
from brain.gateway.inbound_dedupe import InboundDedupeStore
from brain.gateway.outbound_queue import OutboundDeliveryQueue
from brain.gateway.schedule import is_valid_heartbeat_schedule
from brain.state import Migrator, run_migrations
from brain.state.db import get_connection, get_write_queue

CheckLevel = Literal["ok", "warn", "error"]


@dataclass(frozen=True)
class GatewayDoctorCheck:
    level: CheckLevel
    message: str


@dataclass(frozen=True)
class GatewayDoctorReport:
    config_path: Path
    checks: list[GatewayDoctorCheck]
    outbound_counts: dict[str, int]
    inbound_counts: dict[str, int]
    error_event_counts: dict[str, int]
    approval_counts: dict[str, int]
    write_queue: dict[str, int]

    @property
    def ok(self) -> bool:
        return not any(check.level == "error" for check in self.checks)

    def level_counts(self) -> dict[str, int]:
        counts = {"ok": 0, "warn": 0, "error": 0}
        for check in self.checks:
            counts[check.level] = int(counts.get(check.level, 0)) + 1
        return counts

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "config_path": str(self.config_path),
            "checks": [{"level": check.level, "message": check.message} for check in self.checks],
            "level_counts": self.level_counts(),
            "outbound_counts": dict(self.outbound_counts),
            "inbound_counts": dict(self.inbound_counts),
            "error_event_counts": dict(self.error_event_counts),
            "approval_counts": dict(self.approval_counts),
            "write_queue": dict(self.write_queue),
        }


def run_gateway_doctor(config_path: Path | None = None) -> GatewayDoctorReport:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    runtime_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)
    resolved_config_path = (
        Path(config_path).expanduser() if config_path is not None else default_gateway_config_path()
    )
    checks: list[GatewayDoctorCheck] = []

    try:
        cfg = load_gateway_config(config_path)
    except Exception as exc:
        checks.append(
            GatewayDoctorCheck(level="error", message=f"Failed to load gateway config: {exc}")
        )
        return GatewayDoctorReport(
            config_path=resolved_config_path,
            checks=checks,
            outbound_counts={},
            inbound_counts={},
            error_event_counts={},
            approval_counts={},
            write_queue={},
        )

    checks.extend(_check_migrations(runtime_db_path))
    checks.extend(_check_gateway_config(cfg))
    outbound = OutboundDeliveryQueue(runtime_db_path).counts(
        stale_after_s=cfg.stale_outbound_recovery_s
    )
    inbound = InboundDedupeStore(runtime_db_path).counts()
    error_events = _error_event_counts(runtime_db_path)
    approvals = _approval_request_counts(runtime_db_path)
    write_queue = get_write_queue(runtime_db_path).snapshot()
    checks.extend(_check_db_integrity(runtime_db_path))
    failed = int(outbound.get("failed") or 0)
    pending = int(outbound.get("pending") or 0)
    sending = int(outbound.get("sending") or 0)
    stale_sending = int(outbound.get("stale_sending") or 0)
    oldest_pending_age_s = int(outbound.get("oldest_pending_age_s") or 0)
    if failed > 0:
        if failed >= 100:
            checks.append(
                GatewayDoctorCheck(
                    level="error",
                    message=(
                        f"Outbound queue has {failed} failed deliveries. "
                        "Inspect/requeue with `sb gateway outbound list --status failed` "
                        "and `sb gateway outbound retry --all-failed`."
                    ),
                )
            )
        else:
            checks.append(
                GatewayDoctorCheck(
                    level="warn",
                    message=(
                        f"Outbound queue has {failed} failed deliveries. "
                        "Inspect/requeue with `sb gateway outbound list --status failed` "
                        "and `sb gateway outbound retry --all-failed`."
                    ),
                )
            )
    else:
        checks.append(
            GatewayDoctorCheck(level="ok", message="Outbound queue has no failed deliveries.")
        )
    if pending > 200:
        checks.append(
            GatewayDoctorCheck(
                level="warn", message=f"Outbound queue has high backlog ({pending} pending)."
            )
        )
    else:
        checks.append(
            GatewayDoctorCheck(level="ok", message=f"Outbound queue pending backlog: {pending}.")
        )
    if sending > 0:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message=f"Outbound queue has {sending} rows in sending state (check for stale deliveries).",  # noqa: E501
            )
        )
    if stale_sending > 0:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message=(
                    f"Outbound queue has {stale_sending} stale sending rows. "
                    "Recovery will requeue them on startup and maintenance passes."
                ),
            )
        )
    if oldest_pending_age_s >= 300:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message=f"Outbound queue oldest pending age is {oldest_pending_age_s}s.",
            )
        )
    inbound_active = int(inbound.get("active") or 0)
    inbound_expired = int(inbound.get("expired") or 0)
    if inbound_expired > 0:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message=f"Inbound dedupe has {inbound_expired} expired rows pending cleanup.",
            )
        )
    else:
        checks.append(GatewayDoctorCheck(level="ok", message="Inbound dedupe has no expired rows."))
    if inbound_active > 10000:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message=f"Inbound dedupe cache is large ({inbound_active} active rows).",
            )
        )
    else:
        checks.append(
            GatewayDoctorCheck(level="ok", message=f"Inbound dedupe active rows: {inbound_active}.")
        )
    lock_retries = int(write_queue.get("lock_retries") or 0)
    queue_depth = int(write_queue.get("queue_depth") or 0)
    if lock_retries > 0 or queue_depth > 0:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message=(
                    f"SQLite write queue diagnostics: depth={queue_depth}, "
                    f"lock_retries={lock_retries}, avg_latency_ms={int(write_queue.get('avg_latency_ms') or 0)}."  # noqa: E501
                ),
            )
        )
    else:
        checks.append(
            GatewayDoctorCheck(
                level="ok", message="SQLite write queue shows no current contention."
            )
        )
    pending_approvals = int(approvals.get("pending") or 0)
    stale_pending_approvals = int(approvals.get("pending_older_24h") or 0)
    if pending_approvals <= 0:
        checks.append(GatewayDoctorCheck(level="ok", message="No pending approval requests."))
    elif stale_pending_approvals > 0:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message=(
                    f"Pending approval requests: {pending_approvals} "
                    f"({stale_pending_approvals} older than 24h). "
                    "Expire stale requests with `sb gateway approvals expire --max-age-hours 24`."
                ),
            )
        )
    elif pending_approvals >= 100:
        checks.append(
            GatewayDoctorCheck(
                level="error",
                message=(
                    f"Pending approval requests are high ({pending_approvals}). "
                    "Resolve or expire requests with `sb gateway approvals requests` and "
                    "`sb gateway approvals expire --max-age-hours 24`."
                ),
            )
        )
    else:
        checks.append(
            GatewayDoctorCheck(
                level="warn", message=f"Pending approval requests: {pending_approvals}."
            )
        )
    runtime_errors_recent = int(error_events.get("runtime_error_24h") or 0)
    heartbeat_errors_recent = int(error_events.get("heartbeat_error_24h") or 0)
    total_recent_errors = runtime_errors_recent + heartbeat_errors_recent
    if total_recent_errors <= 0:
        checks.append(
            GatewayDoctorCheck(
                level="ok", message="No runtime/heartbeat error events in the last 24h."
            )
        )
    elif total_recent_errors >= 20:
        checks.append(
            GatewayDoctorCheck(
                level="error",
                message=(
                    f"Runtime/heartbeat error events are high ({total_recent_errors} in last 24h). "
                    "Inspect recent failures with `sb gateway events errors --limit 100`."
                ),
            )
        )
    else:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message=(
                    f"Runtime/heartbeat error events detected ({total_recent_errors} in last 24h). "
                    "Inspect recent failures with `sb gateway events errors --limit 100`."
                ),
            )
        )

    return GatewayDoctorReport(
        config_path=resolved_config_path,
        checks=checks,
        outbound_counts=outbound,
        inbound_counts=inbound,
        error_event_counts=error_events,
        approval_counts=approvals,
        write_queue=write_queue,
    )


def _check_db_integrity(db_path: Path) -> list[GatewayDoctorCheck]:
    try:
        with get_connection(db_path, wal_mode=False) as conn:
            integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0] or "")
    except Exception as exc:
        return [GatewayDoctorCheck(level="error", message=f"SQLite integrity check failed: {exc}")]
    if integrity.lower() == "ok":
        return [GatewayDoctorCheck(level="ok", message="SQLite integrity check passed.")]
    return [
        GatewayDoctorCheck(level="error", message=f"SQLite integrity check failed: {integrity}")
    ]


def _check_migrations(db_path: Path) -> list[GatewayDoctorCheck]:
    status = Migrator(db_path, migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME)).status()
    pending = status.get("pending") or []
    if pending:
        return [
            GatewayDoctorCheck(
                level="warn", message=f"Pending DB migrations: {', '.join(map(str, pending))}"
            )
        ]
    return [GatewayDoctorCheck(level="ok", message="Database migrations are up to date.")]


def _check_gateway_config(cfg: GatewayConfig) -> list[GatewayDoctorCheck]:
    checks: list[GatewayDoctorCheck] = []
    workspace = cfg.workspace_root
    if workspace.exists() and workspace.is_dir():
        checks.append(GatewayDoctorCheck(level="ok", message=f"Workspace root exists: {workspace}"))
    else:
        checks.append(
            GatewayDoctorCheck(level="error", message=f"Workspace root is missing: {workspace}")
        )
    checks.extend(_check_execution_mode(cfg))
    checks.extend(_check_session_scope(cfg))
    checks.extend(_check_agents(cfg))
    checks.extend(_check_http(cfg))
    checks.extend(_check_heartbeats(cfg))
    return checks


def _check_execution_mode(cfg: GatewayConfig) -> list[GatewayDoctorCheck]:
    resolved = cfg.resolved_execution_mode()
    checks: list[GatewayDoctorCheck] = []
    if cfg.permission_mode and not cfg.approval_mode:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message=(
                    "Gateway config uses legacy permission_mode; prefer approval_mode "
                    "(read_only|safe|full) for explicit semantics."
                ),
            )
        )
    if resolved.approval_mode.value == "full":
        checks.append(
            GatewayDoctorCheck(
                level="error",
                message=(
                    "approval_mode=full allows non-dangerous commands to run without interactive approvals; "  # noqa: E501
                    "use only in trusted environments."
                ),
            )
        )
    elif resolved.approval_mode.value == "read_only":
        checks.append(
            GatewayDoctorCheck(
                level="ok",
                message="approval_mode=read_only blocks approval-gated command execution.",
            )
        )
    else:
        checks.append(
            GatewayDoctorCheck(
                level="ok",
                message="approval_mode=safe requires approvals for non-allowlisted commands.",
            )
        )
    return checks


def _check_session_scope(cfg: GatewayConfig) -> list[GatewayDoctorCheck]:
    if cfg.session_scope == "main_only":
        return [
            GatewayDoctorCheck(
                level="error",
                message=(
                    "session_scope=main_only merges all channel/peer traffic into one transcript per agent; "  # noqa: E501
                    "use only for trusted single-user deployments."
                ),
            )
        ]
    return [
        GatewayDoctorCheck(level="ok", message=f"Session scope configured: {cfg.session_scope}.")
    ]


def _check_agents(cfg: GatewayConfig) -> list[GatewayDoctorCheck]:
    checks: list[GatewayDoctorCheck] = []
    if not cfg.agents:
        checks.append(GatewayDoctorCheck(level="error", message="No agents configured."))
        return checks

    seen: set[str] = set()
    duplicate_ids: list[str] = []
    for agent in cfg.agents:
        if agent.id in seen:
            duplicate_ids.append(agent.id)
        seen.add(agent.id)
        if not agent.soul_path.exists():
            checks.append(
                GatewayDoctorCheck(level="error", message=f"Missing SOUL.md: {agent.soul_path}")
            )
        else:
            checks.append(
                GatewayDoctorCheck(level="ok", message=f"Agent soul file found: {agent.soul_path}")
            )

        if not agent.constitution_path.exists():
            checks.append(
                GatewayDoctorCheck(
                    level="error", message=f"Missing CONSTITUTION.md: {agent.constitution_path}"
                )
            )
        else:
            checks.append(
                GatewayDoctorCheck(
                    level="ok", message=f"Agent constitution file found: {agent.constitution_path}"
                )
            )

    if duplicate_ids:
        checks.append(
            GatewayDoctorCheck(
                level="error",
                message=f"Duplicate agent ids found: {', '.join(sorted(set(duplicate_ids)))}",
            )
        )
    else:
        checks.append(GatewayDoctorCheck(level="ok", message="Agent ids are unique."))
    return checks


def _check_http(cfg: GatewayConfig) -> list[GatewayDoctorCheck]:
    checks: list[GatewayDoctorCheck] = []
    http = cfg.channels.http
    if not http.enabled:
        checks.append(GatewayDoctorCheck(level="ok", message="HTTP channel is disabled."))
        return checks

    mode = str(http.auth_mode).strip().lower()
    host = str(http.host).strip()
    rate_limit = int(http.rate_limit_per_minute or 0)
    loopback_hosts = {"127.0.0.1", "localhost", "::1"}
    if mode == "none":
        if host in loopback_hosts:
            checks.append(
                GatewayDoctorCheck(
                    level="warn",
                    message="HTTP auth is disabled (loopback host). Consider token auth for local hardening.",  # noqa: E501
                )
            )
        else:
            checks.append(
                GatewayDoctorCheck(
                    level="error",
                    message=f"HTTP auth is disabled on non-loopback host ({host}).",
                )
            )
    elif mode == "token":
        if str(http.auth_token or "").strip():
            checks.append(GatewayDoctorCheck(level="ok", message="HTTP token auth is configured."))
        else:
            checks.append(
                GatewayDoctorCheck(
                    level="error", message="HTTP token auth enabled but token is empty."
                )
            )
    elif mode == "trusted_proxy":
        if not http.trusted_proxies:
            checks.append(
                GatewayDoctorCheck(
                    level="error", message="Trusted-proxy auth enabled but no proxies set."
                )
            )
        else:
            checks.append(
                GatewayDoctorCheck(level="ok", message="Trusted-proxy auth has proxy allowlist.")
            )
    else:
        checks.append(
            GatewayDoctorCheck(level="error", message=f"Unsupported HTTP auth mode: {mode}")
        )

    if rate_limit <= 0 and host not in loopback_hosts:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message="HTTP rate limiting is disabled on non-loopback host; set channels.http.rate_limit_per_minute.",  # noqa: E501
            )
        )
    elif rate_limit > 0:
        checks.append(
            GatewayDoctorCheck(
                level="ok", message=f"HTTP rate limiting configured: {rate_limit}/min."
            )
        )
    telegram = cfg.channels.telegram
    if telegram.enabled and telegram.token:
        allowed = [item for item in telegram.allowed_peer_ids if str(item).strip()]
        if allowed:
            checks.append(
                GatewayDoctorCheck(
                    level="ok", message=f"Telegram allowlist configured: {len(allowed)} peer(s)."
                )
            )
        elif telegram.unsafe_allow_all_peers:
            checks.append(
                GatewayDoctorCheck(
                    level="warn",
                    message="Telegram allowlist is disabled via unsafe_allow_all_peers.",
                )
            )
        else:
            checks.append(
                GatewayDoctorCheck(
                    level="error",
                    message="Telegram is enabled without allowed_peer_ids or unsafe_allow_all_peers.",  # noqa: E501
                )
            )
    return checks


def _check_heartbeats(cfg: GatewayConfig) -> list[GatewayDoctorCheck]:
    checks: list[GatewayDoctorCheck] = []
    if not cfg.heartbeats:
        checks.append(GatewayDoctorCheck(level="ok", message="No heartbeats configured."))
        return checks

    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler  # noqa: F401
    except Exception:
        checks.append(
            GatewayDoctorCheck(
                level="warn",
                message="APScheduler is not installed; heartbeat schedules will not run.",
            )
        )

    valid_agents = {agent.id for agent in cfg.agents}
    for heartbeat in cfg.heartbeats:
        if heartbeat.agent_id not in valid_agents:
            checks.append(
                GatewayDoctorCheck(
                    level="error",
                    message=f"Heartbeat '{heartbeat.id}' references unknown agent '{heartbeat.agent_id}'.",  # noqa: E501
                )
            )
        else:
            checks.append(
                GatewayDoctorCheck(
                    level="ok",
                    message=f"Heartbeat '{heartbeat.id}' agent target is valid ({heartbeat.agent_id}).",  # noqa: E501
                )
            )
        if is_valid_heartbeat_schedule(heartbeat.schedule):
            checks.append(
                GatewayDoctorCheck(
                    level="ok",
                    message=f"Heartbeat '{heartbeat.id}' schedule is valid ({heartbeat.schedule}).",
                )
            )
        else:
            checks.append(
                GatewayDoctorCheck(
                    level="error",
                    message=f"Heartbeat '{heartbeat.id}' schedule is invalid ({heartbeat.schedule}).",  # noqa: E501
                )
            )
    return checks


def _error_event_counts(db_path: Path) -> dict[str, int]:
    from brain.state.db import get_connection

    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT type, COUNT(*) AS n
            FROM session_events
            WHERE type IN ('runtime_error', 'heartbeat_error')
            GROUP BY type
            """
        ).fetchall()
        recent_rows = conn.execute(
            """
            SELECT type, COUNT(*) AS n
            FROM session_events
            WHERE type IN ('runtime_error', 'heartbeat_error')
              AND ts >= ?
            GROUP BY type
            """,
            (cutoff,),
        ).fetchall()
    counts = {"runtime_error": 0, "heartbeat_error": 0}
    for row in rows:
        event_type = str(row[0] or "")
        if event_type in counts:
            counts[event_type] = int(row[1] or 0)
    for key in ("runtime_error", "heartbeat_error"):
        counts[f"{key}_24h"] = 0
    for row in recent_rows:
        event_type = str(row[0] or "")
        key = f"{event_type}_24h"
        if key in counts:
            counts[key] = int(row[1] or 0)
    return counts


def _approval_request_counts(db_path: Path) -> dict[str, int]:
    counts = PermissionPolicy(db_path).pending_request_counts(stale_after_hours=24.0)
    return {
        "pending": int(counts.get("pending") or 0),
        "pending_older_24h": int(counts.get("pending_stale") or 0),
    }
