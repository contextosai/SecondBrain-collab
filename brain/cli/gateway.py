"""Gateway CLI commands."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import typer
import yaml

from brain.agent_runtime import PermissionPolicy
from brain.config import get_settings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.gateway import GatewayRuntime, default_gateway_config_path
from brain.gateway.config import load_gateway_config
from brain.gateway.doctor import run_gateway_doctor
from brain.gateway.outbound_queue import OutboundDeliveryQueue
from brain.gateway.routing import IdentityRouter
from brain.security import redact_payload
from brain.state import run_migrations
from brain.state.db import get_connection

_TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates" / "agent"
_INCIDENT_EXPORT_EVENT_TYPES = (
    "runtime_error",
    "heartbeat_error",
    "approval_request",
    "approval_grant",
    "approval_deny",
    "runtime_diagnostics",
    "system_summary",
)
_EXPORT_TYPE_PROFILES: dict[str, tuple[str, ...]] = {
    "incident": _INCIDENT_EXPORT_EVENT_TYPES,
    "runtime": ("runtime_error", "heartbeat_error", "runtime_diagnostics"),
    "approvals": ("approval_request", "approval_grant", "approval_deny"),
    "compaction": ("system_summary", "runtime_diagnostics"),
}


def register(app: typer.Typer) -> None:
    approvals_app = typer.Typer(help="Approval lifecycle operations.")
    identity_app = typer.Typer(help="Identity linking operations.")
    outbound_app = typer.Typer(help="Outbound queue dead-letter operations.")
    events_app = typer.Typer(help="Session event inspection operations.")
    app.add_typer(approvals_app, name="approvals")
    app.add_typer(identity_app, name="identity")
    app.add_typer(outbound_app, name="outbound")
    app.add_typer(events_app, name="events")

    @app.command("run")
    def run_gateway(
        config: Path | None = typer.Option(
            None,
            "--config",
            help="Path to gateway YAML/JSON config (default: ~/.secondbrain/gateway.yaml).",
        ),
    ) -> None:
        """Run gateway service with configured channels."""
        runtime = GatewayRuntime(config_path=config)
        asyncio.run(runtime.run())

    @app.command("init")
    def init_gateway(
        config: Path | None = typer.Option(
            None,
            "--config",
            help="Path to write gateway config (default: ~/.secondbrain/gateway.yaml).",
        ),
        force: bool = typer.Option(False, "--force", help="Overwrite existing files."),
    ) -> None:
        """Scaffold gateway config, agents, constitution, and heartbeat stubs."""
        config_path = Path(config or default_gateway_config_path()).expanduser()
        root = config_path.parent
        agents_root = root / "agents"
        main_dir = agents_root / "main"
        researcher_dir = agents_root / "researcher"
        heartbeats_path = root / "heartbeats.yaml"

        root.mkdir(parents=True, exist_ok=True)
        main_dir.mkdir(parents=True, exist_ok=True)
        researcher_dir.mkdir(parents=True, exist_ok=True)

        _write_if_allowed(
            agents_root / "CONSTITUTION.md",
            _read_template("CONSTITUTION.md"),
            force=force,
        )
        _write_if_allowed(
            main_dir / "SOUL.md",
            _read_template("SOUL.md"),
            force=force,
        )
        _write_if_allowed(
            researcher_dir / "SOUL.md",
            _read_template("SOUL_researcher.md"),
            force=force,
        )

        if force or not config_path.exists():
            payload = {
                "session_scope": "per_peer",
                "approval_mode": "safe",
                "workspace_root": str(Path.cwd()),
                "channels": {
                    "http": {
                        "enabled": True,
                        "host": "127.0.0.1",
                        "port": 8787,
                        "rate_limit_per_minute": 240,
                    }
                },
                "agents": [
                    {
                        "id": "main",
                        "name": "Main Agent",
                        "soul_path": str(main_dir / "SOUL.md"),
                        "constitution_path": str(agents_root / "CONSTITUTION.md"),
                        "provider": "local",
                        "model": "local-echo",
                        "tools_allowlist": ["read_file", "write_file", "run_command", "web_search"],
                        "routing_prefixes": [],
                        "evidence_mode": False,
                    },
                    {
                        "id": "researcher",
                        "name": "Researcher",
                        "soul_path": str(researcher_dir / "SOUL.md"),
                        "constitution_path": str(agents_root / "CONSTITUTION.md"),
                        "provider": "local",
                        "model": "local-echo",
                        "tools_allowlist": ["read_file", "web_search"],
                        "routing_prefixes": ["/research", "/cite"],
                        "evidence_mode": True,
                    },
                ],
                "heartbeats": [
                    {
                        "id": "daily_checkin",
                        "schedule": "cron:0 9 * * 1-5",
                        "agent_id": "main",
                        "prompt": "Summarize priorities and pending approvals for today.",
                        "target_channels": [],
                        "target_peer_ids": [],
                        "person_id": "default",
                        "session_isolation": True,
                    }
                ],
            }
            config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

        if force or not heartbeats_path.exists():
            heartbeats_path.write_text(
                yaml.safe_dump(
                    {
                        "heartbeats": [
                            {
                                "id": "daily_checkin",
                                "schedule": "cron:0 9 * * 1-5",
                                "agent_id": "main",
                                "prompt": "Summarize priorities and pending approvals for today.",
                            }
                        ]
                    },
                    sort_keys=False,
                ),
                encoding="utf-8",
            )

        typer.echo(f"Gateway scaffold created at: {config_path}")

    @app.command("doctor")
    def doctor_gateway(
        config: Path | None = typer.Option(
            None,
            "--config",
            help="Path to gateway YAML/JSON config (default: ~/.secondbrain/gateway.yaml).",
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """Run gateway preflight diagnostics."""
        report = run_gateway_doctor(config_path=config)
        if as_json:
            typer.echo(json.dumps(report.to_dict(), ensure_ascii=True, sort_keys=True))
            if not report.ok:
                raise typer.Exit(code=1)
            return
        level_prefix = {"ok": "OK", "warn": "WARN", "error": "ERROR"}
        for check in report.checks:
            typer.echo(f"[{level_prefix.get(check.level, check.level.upper())}] {check.message}")
        if report.outbound_counts:
            details = ", ".join(
                f"{key}={value}" for key, value in sorted(report.outbound_counts.items())
            )
            typer.echo(f"Outbound queue counts: {details}")
        if report.inbound_counts:
            details = ", ".join(
                f"{key}={value}" for key, value in sorted(report.inbound_counts.items())
            )
            typer.echo(f"Inbound dedupe counts: {details}")
        if report.error_event_counts:
            details = ", ".join(
                f"{key}={value}" for key, value in sorted(report.error_event_counts.items())
            )
            typer.echo(f"Error event counts: {details}")
        if report.approval_counts:
            details = ", ".join(
                f"{key}={value}" for key, value in sorted(report.approval_counts.items())
            )
            typer.echo(f"Approval request counts: {details}")
        if report.write_queue:
            details = ", ".join(
                f"{key}={value}" for key, value in sorted(report.write_queue.items())
            )
            typer.echo(f"Write queue: {details}")
        if not report.ok:
            raise typer.Exit(code=1)

    @app.command("config-summary")
    def config_summary_gateway(
        config: Path | None = typer.Option(
            None,
            "--config",
            help="Path to gateway YAML/JSON config (default: ~/.secondbrain/gateway.yaml).",
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """Print effective gateway auth, approval, and unsafe settings."""
        cfg = load_gateway_config(config)
        resolved = cfg.resolved_execution_mode()
        telegram_allowed = [
            str(item).strip()
            for item in cfg.channels.telegram.allowed_peer_ids
            if str(item).strip()
        ]
        payload = {
            "http_auth_mode": cfg.channels.http.auth_mode,
            "approval_mode": resolved.approval_mode.value,
            "permission_mode": resolved.permission_mode.value,
            "session_scope": cfg.session_scope,
            "stale_outbound_recovery_s": cfg.stale_outbound_recovery_s,
            "inbound_dedupe_ttl_s": cfg.channels.http.inbound_dedupe_ttl_s,
            "inbound_dedupe_max_rows": cfg.channels.http.inbound_dedupe_max_rows,
            "http_rate_limit_per_minute": cfg.channels.http.rate_limit_per_minute,
            "telegram_enabled": bool(cfg.channels.telegram.enabled and cfg.channels.telegram.token),
            "telegram_allowlist_size": len(telegram_allowed),
            "telegram_unsafe_allow_all_peers": bool(cfg.channels.telegram.unsafe_allow_all_peers),
        }
        if as_json:
            typer.echo(json.dumps(payload, ensure_ascii=True, sort_keys=True))
            return
        for key, value in payload.items():
            typer.echo(f"{key}: {value}")

    @approvals_app.command("requests")
    def list_approval_requests(
        status: str = typer.Option(
            "", "--status", help="Filter by status (pending/approved/denied/expired)."
        ),
        limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Maximum rows to return."),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """List approval requests."""
        policy = _policy()
        rows = policy.list_requests(status=status or None, limit=limit)
        if as_json:
            typer.echo(json.dumps(rows, ensure_ascii=True, sort_keys=True))
            return
        if not rows:
            typer.echo("No approval requests found.")
            return
        for row in rows:
            typer.echo(
                f"{row['request_id']} status={row['status']} tool={row['tool_name']} "
                f"agent={row['agent_id']} created_at={row['created_at']}"
            )

    @approvals_app.command("rules")
    def list_approval_rules(
        scope: str = typer.Option(
            "", "--scope", help="Optional scope filter (agent/person/global)."
        ),
        scope_id: str = typer.Option("", "--scope-id", help="Optional scope id filter."),
        limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Maximum rows to return."),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """List active approval rules."""
        policy = _policy()
        rows = policy.list_approval_rules(
            scope=scope or None, scope_id=scope_id or None, limit=limit
        )
        if as_json:
            typer.echo(json.dumps(rows, ensure_ascii=True, sort_keys=True))
            return
        if not rows:
            typer.echo("No approval rules found.")
            return
        for row in rows:
            typer.echo(
                f"{row['rule_id']} decision={row['decision']} scope={row['scope']} "
                f"scope_id={row['scope_id'] or '-'} pattern={row['command_pattern']}"
            )

    @approvals_app.command("revoke")
    def revoke_approval_rule(
        rule_id: int = typer.Argument(..., help="Rule id from `sb gateway approvals rules`."),
    ) -> None:
        """Revoke an approval rule."""
        policy = _policy()
        ok, message = policy.revoke_approval_rule(rule_id)
        typer.echo(message)
        if not ok:
            raise typer.Exit(code=1)

    @approvals_app.command("expire")
    def expire_pending_approvals(
        max_age_hours: float = typer.Option(
            24.0, "--max-age-hours", min=0.0, help="Expire pending requests older than this."
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """Expire stale pending approval requests."""
        policy = _policy()
        expired = policy.expire_pending_requests(max_age_hours=max_age_hours)
        if as_json:
            typer.echo(
                json.dumps(
                    {"expired": expired, "max_age_hours": max_age_hours},
                    ensure_ascii=True,
                    sort_keys=True,
                )
            )
            return
        typer.echo(f"Expired pending approval requests: {expired}")

    @identity_app.command("list")
    def list_identities(
        config: Path | None = typer.Option(
            None,
            "--config",
            help="Path to gateway YAML/JSON config (default: ~/.secondbrain/gateway.yaml).",
        ),
        person_id: str = typer.Option("", "--person-id", help="Optional person id filter."),
        channel: str = typer.Option("", "--channel", help="Optional channel filter."),
        limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Maximum rows to return."),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """List identity mappings."""
        router = _router(config)
        rows = router.list_identities(
            person_id=person_id or None, channel=channel or None, limit=limit
        )
        if as_json:
            typer.echo(json.dumps(rows, ensure_ascii=True, sort_keys=True))
            return
        if not rows:
            typer.echo("No identities found.")
            return
        for row in rows:
            typer.echo(
                f"person_id={row['person_id']} channel={row['channel']} "
                f"peer={row['external_peer_id']} verified={row['verified']}"
            )

    @identity_app.command("link")
    def link_identity(
        person_id: str = typer.Argument(..., help="Internal person id."),
        channel: str = typer.Option(..., "--channel", help="Channel name."),
        peer_id: str = typer.Option(..., "--peer-id", help="External peer id on the channel."),
        config: Path | None = typer.Option(
            None,
            "--config",
            help="Path to gateway YAML/JSON config (default: ~/.secondbrain/gateway.yaml).",
        ),
        verified: bool = typer.Option(
            True, "--verified/--unverified", help="Mark mapping as verified."
        ),
    ) -> None:
        """Create or update an identity mapping."""
        router = _router(config)
        router.link_identity(
            person_id=person_id, channel=channel, external_peer_id=peer_id, verified=verified
        )
        typer.echo(f"Linked identity: person_id={person_id} channel={channel} peer_id={peer_id}")

    @identity_app.command("unlink")
    def unlink_identity(
        channel: str = typer.Option(..., "--channel", help="Channel name."),
        peer_id: str = typer.Option(..., "--peer-id", help="External peer id on the channel."),
        config: Path | None = typer.Option(
            None,
            "--config",
            help="Path to gateway YAML/JSON config (default: ~/.secondbrain/gateway.yaml).",
        ),
    ) -> None:
        """Remove an identity mapping."""
        router = _router(config)
        removed = router.unlink_identity(channel=channel, external_peer_id=peer_id)
        if not removed:
            typer.echo(f"Identity mapping not found: channel={channel} peer_id={peer_id}")
            raise typer.Exit(code=1)
        typer.echo(f"Unlinked identity: channel={channel} peer_id={peer_id}")

    @outbound_app.command("list")
    def list_outbound_deliveries(
        status: str = typer.Option(
            "failed",
            "--status",
            help="Filter by status (pending/sending/failed/delivered). Empty string lists all.",
        ),
        limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Maximum rows to return."),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """List outbound deliveries."""
        queue = _outbound_queue()
        normalized_status = status.strip().lower()
        rows = queue.list_deliveries(status=normalized_status or None, limit=limit)
        payload = [queue.row_payload(row) for row in rows]
        if as_json:
            typer.echo(json.dumps(payload, ensure_ascii=True, sort_keys=True))
            return
        if not payload:
            typer.echo("No outbound deliveries found.")
            return
        for row in payload:
            typer.echo(
                f"{row['queue_id']} status={row['status']} attempts={row['attempts']} "
                f"channel={row['channel']} peer={row['peer_id']} session={row['session_id']}"
            )

    @outbound_app.command("retry")
    def retry_outbound_failed(
        queue_id: list[str] = typer.Option(
            [], "--queue-id", help="Specific failed queue id to requeue (repeatable)."
        ),
        all_failed: bool = typer.Option(
            False, "--all-failed", help="Requeue all failed deliveries."
        ),
        reset_attempts: bool = typer.Option(
            True, "--reset-attempts/--keep-attempts", help="Reset attempts to 0 when requeued."
        ),
        immediate: bool = typer.Option(
            True, "--immediate/--with-backoff", help="Retry immediately or with base backoff."
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """Requeue failed outbound deliveries."""
        cleaned_ids = [item.strip() for item in queue_id if item.strip()]
        if not all_failed and not cleaned_ids:
            typer.echo("Specify at least one --queue-id or pass --all-failed.")
            raise typer.Exit(code=1)
        if all_failed and cleaned_ids:
            typer.echo("Use either --all-failed or --queue-id, not both.")
            raise typer.Exit(code=1)
        queue = _outbound_queue()
        requeued = queue.requeue_failed(
            queue_ids=None if all_failed else cleaned_ids,
            reset_attempts=reset_attempts,
            immediate=immediate,
        )
        result = {
            "requeued": requeued,
            "all_failed": bool(all_failed),
            "queue_ids": cleaned_ids,
            "reset_attempts": bool(reset_attempts),
            "immediate": bool(immediate),
        }
        if as_json:
            typer.echo(json.dumps(result, ensure_ascii=True, sort_keys=True))
            return
        typer.echo(f"Requeued failed outbound deliveries: {requeued}")

    @outbound_app.command("purge")
    def purge_outbound_terminal(
        status: str = typer.Option(
            "delivered", "--status", help="Terminal status to purge: delivered or failed."
        ),
        older_than_hours: float = typer.Option(
            168.0,
            "--older-than-hours",
            min=0.0,
            help="Delete rows older than this age in hours.",
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """Delete old terminal outbound rows."""
        normalized_status = status.strip().lower()
        if normalized_status not in {"delivered", "failed"}:
            typer.echo("status must be 'delivered' or 'failed'.")
            raise typer.Exit(code=1)
        queue = _outbound_queue()
        removed = queue.purge_terminal(
            status=normalized_status, older_than_s=int(max(1.0, older_than_hours * 3600.0))
        )
        payload = {
            "status": normalized_status,
            "older_than_hours": float(older_than_hours),
            "removed": int(removed),
        }
        if as_json:
            typer.echo(json.dumps(payload, ensure_ascii=True, sort_keys=True))
            return
        typer.echo(f"Purged outbound rows: {removed} (status={normalized_status})")

    @events_app.command("errors")
    def list_error_events(
        limit: int = typer.Option(100, "--limit", min=1, max=2000, help="Maximum rows to return."),
        event_type: str = typer.Option(
            "all",
            "--type",
            help="Filter by event type: all, runtime_error, heartbeat_error.",
        ),
        session_id: str = typer.Option("", "--session-id", help="Optional session id filter."),
        since_hours: float = typer.Option(
            0.0,
            "--since-hours",
            min=0.0,
            help="Optional lookback window in hours (0 disables).",
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """List recent runtime/heartbeat error events."""
        normalized_type = event_type.strip().lower()
        if normalized_type not in {"all", "runtime_error", "heartbeat_error"}:
            typer.echo("type must be one of: all, runtime_error, heartbeat_error.")
            raise typer.Exit(code=1)
        rows = _load_error_events(
            limit=limit,
            event_type=None if normalized_type == "all" else normalized_type,
            session_id=session_id.strip() or None,
            since_hours=float(since_hours),
        )
        if as_json:
            typer.echo(json.dumps(rows, ensure_ascii=True, sort_keys=True))
            return
        if not rows:
            typer.echo("No error events found.")
            return
        for row in rows:
            typer.echo(
                f"{row['event_id']} {row['type']} session={row['session_id']} "
                f"ts={row['ts']} error_type={row['error_type'] or '-'}"
            )

    @events_app.command("diagnostics")
    def list_runtime_diagnostics(
        limit: int = typer.Option(100, "--limit", min=1, max=2000, help="Maximum rows to return."),
        session_id: str = typer.Option("", "--session-id", help="Optional session id filter."),
        provider: str = typer.Option("", "--provider", help="Optional provider filter."),
        model: str = typer.Option("", "--model", help="Optional model filter."),
        since_hours: float = typer.Option(
            0.0,
            "--since-hours",
            min=0.0,
            help="Optional lookback window in hours (0 disables).",
        ),
        compaction_only: bool = typer.Option(
            False,
            "--compaction-only",
            help="Show only diagnostics where compaction was triggered.",
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """List recent runtime diagnostics events."""
        rows = _load_runtime_diagnostics(
            limit=limit,
            session_id=session_id.strip() or None,
            provider=provider.strip() or None,
            model=model.strip() or None,
            since_hours=float(since_hours),
            compaction_only=bool(compaction_only),
        )
        if as_json:
            typer.echo(json.dumps(rows, ensure_ascii=True, sort_keys=True))
            return
        if not rows:
            typer.echo("No runtime diagnostics found.")
            return
        for row in rows:
            typer.echo(
                f"{row['event_id']} session={row['session_id']} ts={row['ts']} "
                f"provider={row['provider'] or '-'} model={row['model'] or '-'} "
                f"prompt_tokens={row['prompt_tokens_estimate']} compaction={row['compaction_triggered']}"  # noqa: E501
            )

    @events_app.command("summaries")
    def list_system_summaries(
        limit: int = typer.Option(100, "--limit", min=1, max=2000, help="Maximum rows to return."),
        session_id: str = typer.Option("", "--session-id", help="Optional session id filter."),
        since_hours: float = typer.Option(
            0.0,
            "--since-hours",
            min=0.0,
            help="Optional lookback window in hours (0 disables).",
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """List recent system summary events."""
        rows = _load_system_summaries(
            limit=limit,
            session_id=session_id.strip() or None,
            since_hours=float(since_hours),
        )
        if as_json:
            typer.echo(json.dumps(rows, ensure_ascii=True, sort_keys=True))
            return
        if not rows:
            typer.echo("No system summary events found.")
            return
        for row in rows:
            typer.echo(
                f"{row['event_id']} session={row['session_id']} ts={row['ts']} "
                f"covered_until={row['covered_until_event_id']} summary_chars={row['summary_chars']}"  # noqa: E501
            )

    @events_app.command("approvals")
    def list_approval_events(
        limit: int = typer.Option(100, "--limit", min=1, max=2000, help="Maximum rows to return."),
        event_type: str = typer.Option(
            "all",
            "--type",
            help="Filter by event type: all, approval_request, approval_grant, approval_deny.",
        ),
        session_id: str = typer.Option("", "--session-id", help="Optional session id filter."),
        request_id: str = typer.Option(
            "", "--request-id", help="Optional approval request id filter."
        ),
        tool_name: str = typer.Option("", "--tool-name", help="Optional tool name filter."),
        since_hours: float = typer.Option(
            0.0,
            "--since-hours",
            min=0.0,
            help="Optional lookback window in hours (0 disables).",
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """List recent approval lifecycle events."""
        normalized_type = event_type.strip().lower()
        if normalized_type not in {"all", "approval_request", "approval_grant", "approval_deny"}:
            typer.echo("type must be one of: all, approval_request, approval_grant, approval_deny.")
            raise typer.Exit(code=1)
        rows = _load_approval_events(
            limit=limit,
            event_type=None if normalized_type == "all" else normalized_type,
            session_id=session_id.strip() or None,
            request_id=request_id.strip() or None,
            tool_name=tool_name.strip() or None,
            since_hours=float(since_hours),
        )
        if as_json:
            typer.echo(json.dumps(rows, ensure_ascii=True, sort_keys=True))
            return
        if not rows:
            typer.echo("No approval events found.")
            return
        for row in rows:
            typer.echo(
                f"{row['event_id']} {row['type']} session={row['session_id']} ts={row['ts']} "
                f"request_id={row['request_id'] or '-'} tool={row['tool_name'] or '-'} "
                f"decision={row['decision'] or '-'} reason={row['reason'] or '-'}"
            )

    @events_app.command("export")
    def export_event_bundle(
        limit: int = typer.Option(
            2000, "--limit", min=1, max=20000, help="Maximum rows to export."
        ),
        profile: str = typer.Option(
            "",
            "--profile",
            help="Optional type profile: incident, runtime, approvals, compaction.",
        ),
        event_types: str = typer.Option(
            "all",
            "--types",
            help=(
                "Comma-separated event types to export, or 'all'. "
                "Allowed: runtime_error, heartbeat_error, approval_request, "
                "approval_grant, approval_deny, runtime_diagnostics, system_summary."
            ),
        ),
        session_id: str = typer.Option("", "--session-id", help="Optional session id filter."),
        request_id: str = typer.Option(
            "",
            "--request-id",
            help="Optional payload request_id filter (applies after SQL fetch).",
        ),
        since_hours: float = typer.Option(
            24.0,
            "--since-hours",
            min=0.0,
            help="Lookback window in hours (0 disables).",
        ),
        from_event_id: int = typer.Option(
            0,
            "--from-event-id",
            min=0,
            help="Optional inclusive lower bound for event_id (0 disables).",
        ),
        to_event_id: int = typer.Option(
            0,
            "--to-event-id",
            min=0,
            help="Optional inclusive upper bound for event_id (0 disables).",
        ),
        include_meta: bool = typer.Option(
            False,
            "--include-meta",
            help="Prepend a bundle metadata JSONL record.",
        ),
        output: str = typer.Option("-", "--output", help="Output path for JSONL ('-' for stdout)."),
        gzip_output: bool = typer.Option(
            False,
            "--gzip",
            help="Compress file output as gzip (.gz).",
        ),
        redact: bool = typer.Option(
            True,
            "--redact/--raw",
            help="Redact sensitive payload values in exported events.",
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable export summary."),
    ) -> None:
        """Export incident-related events as JSONL."""
        normalized_profile = str(profile).strip().lower()
        if normalized_profile:
            if normalized_profile not in _EXPORT_TYPE_PROFILES:
                allowed_profiles = ", ".join(sorted(_EXPORT_TYPE_PROFILES.keys()))
                typer.echo(f"Invalid --profile value. Use one of: {allowed_profiles}")
                raise typer.Exit(code=1)
            if str(event_types).strip().lower() != "all":
                typer.echo("Use either --profile or --types; do not combine both.")
                raise typer.Exit(code=1)
            selected_types = _EXPORT_TYPE_PROFILES[normalized_profile]
        else:
            selected_types = _parse_export_event_types(event_types)
        if selected_types is None:
            allowed = ", ".join(_INCIDENT_EXPORT_EVENT_TYPES)
            typer.echo(f"Invalid --types value. Use 'all' or comma-separated types from: {allowed}")
            raise typer.Exit(code=1)

        output_target = str(output).strip() or "-"
        if as_json and output_target == "-":
            typer.echo(
                "When using --json, provide --output <path> (stdout is reserved for JSONL data)."
            )
            raise typer.Exit(code=1)
        if gzip_output and output_target == "-":
            typer.echo("--gzip requires --output <path> (cannot gzip to stdout).")
            raise typer.Exit(code=1)
        min_event_id = int(from_event_id or 0)
        max_event_id = int(to_event_id or 0)
        if min_event_id > 0 and max_event_id > 0 and min_event_id > max_event_id:
            typer.echo("--from-event-id cannot be greater than --to-event-id.")
            raise typer.Exit(code=1)

        rows = _load_events_for_export(
            limit=limit,
            event_types=selected_types,
            session_id=session_id.strip() or None,
            request_id=request_id.strip() or None,
            since_hours=float(since_hours),
            from_event_id=min_event_id,
            to_event_id=max_event_id,
            redact=bool(redact),
        )
        event_lines = [json.dumps(row, ensure_ascii=True, sort_keys=True) for row in rows]
        event_payload = "\n".join(event_lines) + ("\n" if event_lines else "")
        event_payload_bytes = event_payload.encode("utf-8")
        events_sha256 = hashlib.sha256(event_payload_bytes).hexdigest()
        events_bytes = len(event_payload_bytes)
        output_rows = rows
        if include_meta:
            output_rows = [
                {
                    "bundle_meta": {
                        "generated_at": datetime.now(timezone.utc).isoformat(),
                        "types": list(selected_types),
                        "session_id": session_id.strip() or None,
                        "request_id": request_id.strip() or None,
                        "since_hours": float(since_hours),
                        "from_event_id": min_event_id or None,
                        "to_event_id": max_event_id or None,
                        "redact": bool(redact),
                        "gzip": bool(gzip_output),
                        "exported_rows": len(rows),
                        "events_sha256": events_sha256,
                        "events_bytes": events_bytes,
                    }
                },
                *rows,
            ]
        lines = "\n".join(json.dumps(row, ensure_ascii=True, sort_keys=True) for row in output_rows)
        payload = lines + ("\n" if lines else "")
        if output_target == "-":
            typer.echo(payload, nl=False)
        else:
            out_path = Path(output_target).expanduser()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if gzip_output:
                with gzip.open(out_path, "wt", encoding="utf-8") as handle:
                    handle.write(payload)
            else:
                out_path.write_text(payload, encoding="utf-8")

        if as_json:
            summary = {
                "exported": len(output_rows),
                "exported_events": len(rows),
                "output": str(Path(output_target).expanduser()),
                "types": list(selected_types),
                "profile": normalized_profile or None,
                "session_id": session_id.strip() or None,
                "request_id": request_id.strip() or None,
                "since_hours": float(since_hours),
                "from_event_id": min_event_id or None,
                "to_event_id": max_event_id or None,
                "events_sha256": events_sha256,
                "events_bytes": events_bytes,
                "redact": bool(redact),
                "gzip": bool(gzip_output),
                "include_meta": bool(include_meta),
            }
            typer.echo(json.dumps(summary, ensure_ascii=True, sort_keys=True))
            return
        if output_target != "-":
            typer.echo(
                f"Exported {len(output_rows)} event(s) to {Path(output_target).expanduser()}"
            )


def _write_if_allowed(path: Path, content: str, *, force: bool) -> None:
    if not force and path.exists():
        return
    path.write_text(content.strip() + "\n", encoding="utf-8")


def _read_template(name: str) -> str:
    path = _TEMPLATES_DIR / name
    if path.exists():
        return path.read_text(encoding="utf-8")
    return f"# {name}\n"


def _policy() -> PermissionPolicy:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return PermissionPolicy(settings.paths.db_path)


def _router(config_path: Path | None = None) -> IdentityRouter:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    config = load_gateway_config(config_path)
    return IdentityRouter(settings.paths.db_path, config)


def _outbound_queue() -> OutboundDeliveryQueue:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return OutboundDeliveryQueue(settings.paths.db_path)


def _runtime_db_path() -> Path:
    settings = get_settings()
    return resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)


def _load_error_events(
    *,
    limit: int,
    event_type: str | None,
    session_id: str | None,
    since_hours: float,
) -> list[dict[str, object]]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    safe_limit = max(1, min(2000, int(limit)))
    where = ["type IN ('runtime_error', 'heartbeat_error')"]
    params: list[object] = []
    if event_type:
        where.append("type = ?")
        params.append(event_type)
    if session_id:
        where.append("session_id = ?")
        params.append(session_id)
    cutoff = _since_hours_cutoff(since_hours)
    if cutoff:
        where.append("ts >= ?")
        params.append(cutoff)
    with get_connection(_runtime_db_path()) as conn:
        where_clause = " AND ".join(where)
        query = (
            "SELECT event_id, session_id, ts, type, payload_json "
            "FROM session_events "
            f"WHERE {where_clause} "
            "ORDER BY event_id DESC "
            "LIMIT ?"
        )
        rows = conn.execute(
            query,
            (*params, safe_limit),
        ).fetchall()
    out: list[dict[str, object]] = []
    for row in rows:
        payload: dict[str, object] = {}
        try:
            parsed = json.loads(str(row[4] or "{}"))
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = {}
        out.append(
            {
                "event_id": int(row[0]),
                "session_id": str(row[1]),
                "ts": str(row[2]),
                "type": str(row[3]),
                "error_type": str(payload.get("error_type") or ""),
                "error": str(payload.get("error") or ""),
                "payload": payload,
            }
        )
    return out


def _load_runtime_diagnostics(
    *,
    limit: int,
    session_id: str | None,
    provider: str | None,
    model: str | None,
    since_hours: float,
    compaction_only: bool,
) -> list[dict[str, object]]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    safe_limit = max(1, min(2000, int(limit)))
    where = ["type = 'runtime_diagnostics'"]
    params: list[object] = []
    if session_id:
        where.append("session_id = ?")
        params.append(session_id)
    cutoff = _since_hours_cutoff(since_hours)
    if cutoff:
        where.append("ts >= ?")
        params.append(cutoff)
    with get_connection(_runtime_db_path()) as conn:
        where_clause = " AND ".join(where)
        # Pull a wider recent window before payload-level filters so --limit still
        # returns useful rows when provider/model filters are applied.
        query_limit = min(10000, max(safe_limit * 10, safe_limit))
        query = (
            "SELECT event_id, session_id, ts, payload_json "
            "FROM session_events "
            f"WHERE {where_clause} "
            "ORDER BY event_id DESC "
            "LIMIT ?"
        )
        rows = conn.execute(query, (*params, query_limit)).fetchall()
    out: list[dict[str, object]] = []
    provider_filter = str(provider or "").strip().lower()
    model_filter = str(model or "").strip().lower()
    for row in rows:
        payload: dict[str, object] = {}
        try:
            parsed = json.loads(str(row[3] or "{}"))
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = {}
        event_provider = str(payload.get("provider") or "")
        event_model = str(payload.get("model") or "")
        if provider_filter and provider_filter != event_provider.lower():
            continue
        if model_filter and model_filter != event_model.lower():
            continue
        if compaction_only and not bool(payload.get("compaction_triggered")):
            continue
        out.append(
            {
                "event_id": int(row[0]),
                "session_id": str(row[1]),
                "ts": str(row[2]),
                "provider": event_provider,
                "model": event_model,
                "prompt_message_count": int(payload.get("prompt_message_count") or 0),
                "prompt_tokens_estimate": int(payload.get("prompt_tokens_estimate") or 0),
                "memory_hits": int(payload.get("memory_hits") or 0),
                "compaction_triggered": bool(payload.get("compaction_triggered")),
                "summary_event_created": bool(payload.get("summary_event_created")),
                "payload": payload,
            }
        )
        if len(out) >= safe_limit:
            break
    return out


def _since_hours_cutoff(since_hours: float) -> str | None:
    if float(since_hours) <= 0.0:
        return None
    return (datetime.now(timezone.utc) - timedelta(hours=float(since_hours))).isoformat()


def _load_system_summaries(
    *, limit: int, session_id: str | None, since_hours: float
) -> list[dict[str, object]]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    safe_limit = max(1, min(2000, int(limit)))
    where = ["type = 'system_summary'"]
    params: list[object] = []
    if session_id:
        where.append("session_id = ?")
        params.append(session_id)
    cutoff = _since_hours_cutoff(since_hours)
    if cutoff:
        where.append("ts >= ?")
        params.append(cutoff)
    with get_connection(_runtime_db_path()) as conn:
        where_clause = " AND ".join(where)
        query = (
            "SELECT event_id, session_id, ts, payload_json "
            "FROM session_events "
            f"WHERE {where_clause} "
            "ORDER BY event_id DESC "
            "LIMIT ?"
        )
        rows = conn.execute(query, (*params, safe_limit)).fetchall()
    out: list[dict[str, object]] = []
    for row in rows:
        payload: dict[str, object] = {}
        try:
            parsed = json.loads(str(row[3] or "{}"))
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = {}
        summary_text = str(payload.get("summary_text") or "")
        out.append(
            {
                "event_id": int(row[0]),
                "session_id": str(row[1]),
                "ts": str(row[2]),
                "covered_until_event_id": int(payload.get("covered_until_event_id") or 0),
                "summary_chars": len(summary_text),
                "summary_text": summary_text,
                "payload": payload,
            }
        )
    return out


def _load_approval_events(
    *,
    limit: int,
    event_type: str | None,
    session_id: str | None,
    request_id: str | None,
    tool_name: str | None,
    since_hours: float,
) -> list[dict[str, object]]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    safe_limit = max(1, min(2000, int(limit)))
    where = ["type IN ('approval_request', 'approval_grant', 'approval_deny')"]
    params: list[object] = []
    if event_type:
        where.append("type = ?")
        params.append(event_type)
    if session_id:
        where.append("session_id = ?")
        params.append(session_id)
    cutoff = _since_hours_cutoff(since_hours)
    if cutoff:
        where.append("ts >= ?")
        params.append(cutoff)
    with get_connection(_runtime_db_path()) as conn:
        where_clause = " AND ".join(where)
        query_limit = min(10000, max(safe_limit * 10, safe_limit))
        query = (
            "SELECT event_id, session_id, ts, type, payload_json "
            "FROM session_events "
            f"WHERE {where_clause} "
            "ORDER BY event_id DESC "
            "LIMIT ?"
        )
        rows = conn.execute(query, (*params, query_limit)).fetchall()
    out: list[dict[str, object]] = []
    request_filter = str(request_id or "").strip()
    tool_filter = str(tool_name or "").strip().lower()
    for row in rows:
        payload: dict[str, object] = {}
        try:
            parsed = json.loads(str(row[4] or "{}"))
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = {}
        row_request_id = str(payload.get("request_id") or "")
        row_tool_name = str(payload.get("tool_name") or "")
        if request_filter and request_filter != row_request_id:
            continue
        if tool_filter and tool_filter != row_tool_name.lower():
            continue
        out.append(
            {
                "event_id": int(row[0]),
                "session_id": str(row[1]),
                "ts": str(row[2]),
                "type": str(row[3]),
                "request_id": row_request_id,
                "tool_name": row_tool_name,
                "decision": str(payload.get("decision") or ""),
                "reason": str(payload.get("reason") or ""),
                "payload": payload,
            }
        )
        if len(out) >= safe_limit:
            break
    return out


def _parse_export_event_types(value: str) -> tuple[str, ...] | None:
    raw = str(value or "").strip().lower()
    if not raw or raw == "all":
        return _INCIDENT_EXPORT_EVENT_TYPES
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        return None
    unknown = [part for part in parts if part not in _INCIDENT_EXPORT_EVENT_TYPES]
    if unknown:
        return None
    ordered_unique: list[str] = []
    for part in parts:
        if part not in ordered_unique:
            ordered_unique.append(part)
    return tuple(ordered_unique)


def _load_events_for_export(
    *,
    limit: int,
    event_types: tuple[str, ...],
    session_id: str | None,
    request_id: str | None,
    since_hours: float,
    from_event_id: int,
    to_event_id: int,
    redact: bool,
) -> list[dict[str, object]]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    safe_limit = max(1, min(20000, int(limit)))
    placeholders = ", ".join("?" for _ in event_types)
    where = [f"type IN ({placeholders})"]
    params: list[object] = [*event_types]
    if session_id:
        where.append("session_id = ?")
        params.append(session_id)
    cutoff = _since_hours_cutoff(since_hours)
    if cutoff:
        where.append("ts >= ?")
        params.append(cutoff)
    if int(from_event_id or 0) > 0:
        where.append("event_id >= ?")
        params.append(int(from_event_id))
    if int(to_event_id or 0) > 0:
        where.append("event_id <= ?")
        params.append(int(to_event_id))
    with get_connection(_runtime_db_path()) as conn:
        where_clause = " AND ".join(where)
        query = (
            "SELECT event_id, session_id, ts, type, payload_json "
            "FROM session_events "
            f"WHERE {where_clause} "
            "ORDER BY event_id DESC "
            "LIMIT ?"
        )
        rows = conn.execute(query, (*params, safe_limit)).fetchall()
    out: list[dict[str, object]] = []
    request_filter = str(request_id or "").strip()
    for row in reversed(rows):
        payload: dict[str, object] | str = {}
        raw_payload = str(row[4] or "{}")
        try:
            parsed = json.loads(raw_payload)
            if isinstance(parsed, dict):
                payload = parsed
            else:
                payload = {"raw": parsed}
        except json.JSONDecodeError:
            payload = {"raw_text": raw_payload}
        payload_request_id = (
            str(payload.get("request_id") or "") if isinstance(payload, dict) else ""
        )
        if request_filter and payload_request_id != request_filter:
            continue
        if redact:
            payload = redact_payload(payload)
        out.append(
            {
                "event_id": int(row[0]),
                "session_id": str(row[1]),
                "ts": str(row[2]),
                "type": str(row[3]),
                "payload": payload,
            }
        )
    return out
