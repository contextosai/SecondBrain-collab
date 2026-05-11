"""Gateway CLI command tests."""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from brain.agent_runtime import PermissionPolicy
from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
from brain.gateway.outbound_queue import OutboundDeliveryQueue
from brain.state import run_migrations
from brain.state.db import get_connection

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _state_db_path() -> Path:
    return get_settings().paths.db_path


def _runtime_db_path() -> Path:
    return db_path_for(StateDatabase.RUNTIME, _state_db_path())


def _runtime_connection():
    return get_connection(_runtime_db_path())


def test_gateway_init_scaffolds_safe_approval_mode(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-init.yaml"

    result = runner.invoke(app, ["gateway", "init", "--config", str(config_path)])
    assert result.exit_code == 0
    assert config_path.exists()

    payload = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    assert payload.get("approval_mode") == "safe"


def test_gateway_doctor_passes_with_valid_config(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-valid.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-doctor-valid"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")

    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "doctor-token",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
        "heartbeats": [
            {
                "id": "hb_main",
                "schedule": "interval:60",
                "agent_id": "main",
                "prompt": "status",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path)])
    assert result.exit_code == 0
    assert "ERROR" not in result.stdout


def test_gateway_doctor_fails_for_missing_files_and_invalid_auth(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-invalid.yaml"
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"]) / "missing-workspace"),
        "channels": {
            "http": {
                "enabled": True,
                "host": "0.0.0.0",
                "port": 8787,
                "auth_mode": "none",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(Path(test_env["temp_dir"]) / "missing" / "SOUL.md"),
                "constitution_path": str(
                    Path(test_env["temp_dir"]) / "missing" / "CONSTITUTION.md"
                ),
                "provider": "local",
                "model": "local-echo",
            }
        ],
        "heartbeats": [
            {
                "id": "hb_bad",
                "schedule": "cron:not-a-cron",
                "agent_id": "main",
                "prompt": "status",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path)])
    assert result.exit_code == 1
    assert "missing soul.md" in result.stdout.lower()
    assert "http auth is disabled on non-loopback host" in result.stdout.lower()


def test_gateway_doctor_warns_for_main_only_session_scope(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-main-only.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-doctor-main-only"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "session_scope": "main_only",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "doctor-token",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path)])
    assert result.exit_code == 1
    assert "session_scope=main_only merges all channel/peer traffic" in result.stdout


def test_gateway_doctor_warns_for_full_approval_mode(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-full-approval.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-doctor-full-approval"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "approval_mode": "full",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "doctor-token",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path)])
    assert result.exit_code == 1
    assert "approval_mode=full allows non-dangerous commands" in result.stdout


def test_gateway_doctor_fails_when_telegram_has_no_allowlist(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-telegram-allowlist.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-doctor-telegram-allowlist"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "doctor-token",
            },
            "telegram": {
                "enabled": True,
                "token": "telegram-token",
                "allowed_peer_ids": [],
            },
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path)])
    assert result.exit_code == 1
    assert "telegram is enabled without allowed_peer_ids" in result.stdout.lower()


def test_gateway_config_summary_reports_effective_safety_settings(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-config-summary.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-config-summary"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "approval_mode": "safe",
        "stale_outbound_recovery_s": 45,
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "doctor-token",
                "inbound_dedupe_ttl_s": 123,
                "inbound_dedupe_max_rows": 456,
            },
            "telegram": {
                "enabled": True,
                "token": "telegram-token",
                "allowed_peer_ids": ["u123", "u456"],
            },
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    result = runner.invoke(
        app, ["gateway", "config-summary", "--config", str(config_path), "--json"]
    )
    assert result.exit_code == 0
    body = json.loads(result.stdout)
    assert body["http_auth_mode"] == "token"
    assert body["approval_mode"] == "safe"
    assert body["session_scope"] == "per_peer"
    assert body["stale_outbound_recovery_s"] == 45
    assert body["inbound_dedupe_ttl_s"] == 123
    assert body["inbound_dedupe_max_rows"] == 456
    assert body["telegram_enabled"] is True
    assert body["telegram_allowlist_size"] == 2


def test_gateway_doctor_warns_on_legacy_permission_mode_alias(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-legacy-permission-mode.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-doctor-legacy-permission-mode"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "permission_mode": "plan",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "doctor-token",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path)])
    assert result.exit_code == 0
    assert "Gateway config uses legacy permission_mode" in result.stdout


def test_gateway_doctor_json_output_is_machine_readable(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-json.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-doctor-json"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "t",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path), "--json"])
    assert result.exit_code == 0
    body = json.loads(result.stdout)
    assert body["ok"] is True
    assert "checks" in body
    assert "outbound_counts" in body
    assert "inbound_counts" in body
    assert "error_event_counts" in body
    assert "approval_counts" in body


def test_gateway_doctor_json_output_preserves_nonzero_exit_on_errors(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-json-invalid.yaml"
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"]) / "missing-workspace"),
        "channels": {
            "http": {"enabled": True, "host": "0.0.0.0", "port": 8787, "auth_mode": "none"}
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(Path(test_env["temp_dir"]) / "missing" / "SOUL.md"),
                "constitution_path": str(
                    Path(test_env["temp_dir"]) / "missing" / "CONSTITUTION.md"
                ),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path), "--json"])
    assert result.exit_code == 1
    body = json.loads(result.stdout)
    assert body["ok"] is False


def test_gateway_doctor_warns_with_dlq_remediation_guidance(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-dlq.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-doctor-dlq"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "t",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    db_path = _state_db_path()
    run_migrations(db_path)
    queue = OutboundDeliveryQueue(db_path)
    queue_id = queue.enqueue(
        channel="http",
        peer_id="peer_doctor_dlq",
        thread_id=None,
        text_payload="dlq payload",
        session_id="main:cron:doctor:person",
        agent_id="main",
        heartbeat_id="hb_doctor",
        next_attempt_at=0.0,
    )
    queue.mark_attempt(queue_id)
    queue.mark_failed(queue_id, error="send failed")

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path)])
    assert result.exit_code == 0
    lowered = result.stdout.lower()
    assert "failed deliveries" in lowered
    assert "gateway outbound list --status failed" in lowered


def test_gateway_doctor_warns_with_runtime_error_event_remediation(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-errors.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-doctor-errors"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "t",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    db_path = _state_db_path()
    run_migrations(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:doctor_runtime_error', ?, 'runtime_error', ?)
            """,
            (
                now_iso,
                json.dumps(
                    {"error_type": "RuntimeError", "error": "runtime failed"}, ensure_ascii=True
                ),
            ),
        )

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path)])
    assert result.exit_code == 0
    lowered = result.stdout.lower()
    assert "runtime/heartbeat error events detected (1 in last 24h)" in lowered
    assert "gateway events errors --limit 100" in lowered
    assert "runtime_error_24h=1" in lowered


def test_gateway_doctor_warns_with_stale_pending_approval_requests(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-doctor-approvals.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-doctor-approvals"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "t",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    db_path = _state_db_path()
    run_migrations(db_path)
    policy = PermissionPolicy(db_path)
    request_id = policy.create_approval_request(
        session_id="main:p:doctor_approval_pending",
        agent_id="main",
        tool_name="run_command",
        person_id="person_doctor",
        payload={
            "argv": ["uname", "-s"],
            "pattern": PermissionPolicy.command_pattern(["uname", "-s"], "/tmp"),
        },
    )
    with _runtime_connection() as conn:
        conn.execute(
            "UPDATE approval_requests SET created_at = '2000-01-01T00:00:00+00:00' WHERE request_id = ?",  # noqa: E501
            (request_id,),
        )

    result = runner.invoke(app, ["gateway", "doctor", "--config", str(config_path)])
    assert result.exit_code == 0
    lowered = result.stdout.lower()
    assert "pending approval requests: 1 (1 older than 24h)" in lowered
    assert "gateway approvals expire --max-age-hours 24" in lowered
    assert "approval request counts: pending=1, pending_older_24h=1" in lowered


def test_gateway_approvals_cli_lists_revoke_and_expire(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    policy = PermissionPolicy(db_path)

    req_pending = policy.create_approval_request(
        session_id="sess_cli_pending",
        agent_id="main",
        tool_name="run_command",
        person_id="person_cli",
        payload={
            "argv": ["uname", "-s"],
            "pattern": PermissionPolicy.command_pattern(["uname", "-s"], "/tmp"),
        },
    )
    req_rule = policy.create_approval_request(
        session_id="sess_cli_rule",
        agent_id="main",
        tool_name="run_command",
        person_id="person_cli",
        payload={
            "argv": ["uname", "-a"],
            "pattern": PermissionPolicy.command_pattern(["uname", "-a"], "/tmp"),
        },
    )
    ok, _ = policy.resolve_approval(req_rule, approve=True, scope="person")
    assert ok is True

    list_req = runner.invoke(
        app, ["gateway", "approvals", "requests", "--status", "pending", "--json"]
    )
    assert list_req.exit_code == 0
    req_rows = json.loads(list_req.stdout)
    assert any(row["request_id"] == req_pending for row in req_rows)

    list_rules = runner.invoke(app, ["gateway", "approvals", "rules", "--json"])
    assert list_rules.exit_code == 0
    rule_rows = json.loads(list_rules.stdout)
    assert rule_rows
    rule_id = int(rule_rows[0]["rule_id"])

    revoke = runner.invoke(app, ["gateway", "approvals", "revoke", str(rule_id)])
    assert revoke.exit_code == 0
    assert "revoked" in revoke.stdout.lower()

    # Ensure one pending request can be expired by forcing old timestamp.
    with _runtime_connection() as conn:
        conn.execute(
            "UPDATE approval_requests SET created_at = '2000-01-01T00:00:00+00:00' WHERE request_id = ?",  # noqa: E501
            (req_pending,),
        )

    expire = runner.invoke(
        app, ["gateway", "approvals", "expire", "--max-age-hours", "0", "--json"]
    )
    assert expire.exit_code == 0
    payload = json.loads(expire.stdout)
    assert int(payload["expired"]) >= 1


def test_gateway_identity_cli_link_list_unlink(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-identity-cli.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-identity-cli"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    link = runner.invoke(
        app,
        [
            "gateway",
            "identity",
            "link",
            "person_cli_identity",
            "--channel",
            "telegram",
            "--peer-id",
            "u999",
            "--config",
            str(config_path),
        ],
    )
    assert link.exit_code == 0

    listed = runner.invoke(
        app,
        [
            "gateway",
            "identity",
            "list",
            "--person-id",
            "person_cli_identity",
            "--config",
            str(config_path),
            "--json",
        ],
    )
    assert listed.exit_code == 0
    rows = json.loads(listed.stdout)
    assert any(row["channel"] == "telegram" and row["external_peer_id"] == "u999" for row in rows)

    unlink = runner.invoke(
        app,
        [
            "gateway",
            "identity",
            "unlink",
            "--channel",
            "telegram",
            "--peer-id",
            "u999",
            "--config",
            str(config_path),
        ],
    )
    assert unlink.exit_code == 0

    missing = runner.invoke(
        app,
        [
            "gateway",
            "identity",
            "unlink",
            "--channel",
            "telegram",
            "--peer-id",
            "u999",
            "--config",
            str(config_path),
        ],
    )
    assert missing.exit_code == 1


def test_gateway_outbound_cli_list_and_retry(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    queue = OutboundDeliveryQueue(db_path)

    failed_id = queue.enqueue(
        channel="http",
        peer_id="peer_dlq",
        thread_id=None,
        text_payload="dead letter payload",
        session_id="main:cron:dlq:person",
        agent_id="main",
        heartbeat_id="hb_dlq",
        next_attempt_at=0.0,
    )
    queue.mark_attempt(failed_id)
    queue.mark_failed(failed_id, error="send failed")

    listed = runner.invoke(app, ["gateway", "outbound", "list", "--status", "failed", "--json"])
    assert listed.exit_code == 0
    rows = json.loads(listed.stdout)
    assert any(row["queue_id"] == failed_id for row in rows)

    retried = runner.invoke(
        app, ["gateway", "outbound", "retry", "--queue-id", failed_id, "--json"]
    )
    assert retried.exit_code == 0
    payload = json.loads(retried.stdout)
    assert int(payload["requeued"]) == 1

    row = queue.get(failed_id)
    assert row is not None
    assert row.status == "pending"

    bad = runner.invoke(app, ["gateway", "outbound", "retry"])
    assert bad.exit_code == 1


def test_gateway_outbound_cli_purge_terminal_rows(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    queue = OutboundDeliveryQueue(db_path)

    old_id = queue.enqueue(
        channel="http",
        peer_id="peer_old_purge",
        thread_id=None,
        text_payload="old delivered",
        session_id="main:cron:purge:person",
        agent_id="main",
        heartbeat_id="hb_purge",
        next_attempt_at=0.0,
    )
    queue.mark_delivered(old_id)
    with _runtime_connection() as conn:
        conn.execute(
            "UPDATE gateway_outbound_queue SET updated_at = '2000-01-01T00:00:00+00:00' WHERE queue_id = ?",  # noqa: E501
            (old_id,),
        )

    recent_id = queue.enqueue(
        channel="http",
        peer_id="peer_recent_purge",
        thread_id=None,
        text_payload="recent delivered",
        session_id="main:cron:purge:person",
        agent_id="main",
        heartbeat_id="hb_purge",
        next_attempt_at=0.0,
    )
    queue.mark_delivered(recent_id)

    purged = runner.invoke(
        app,
        [
            "gateway",
            "outbound",
            "purge",
            "--status",
            "delivered",
            "--older-than-hours",
            "0.001",
            "--json",
        ],
    )
    assert purged.exit_code == 0
    payload = json.loads(purged.stdout)
    assert int(payload["removed"]) == 1

    assert queue.get(old_id) is None
    recent = queue.get(recent_id)
    assert recent is not None
    assert recent.status == "delivered"


def test_gateway_events_errors_lists_runtime_and_heartbeat_errors(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:err_runtime', '2026-02-14T10:00:00+00:00', 'runtime_error', ?)
            """,
            (
                json.dumps(
                    {"error_type": "RuntimeError", "error": "runtime failed"}, ensure_ascii=True
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:cron:err_hb:person', '2026-02-14T10:01:00+00:00', 'heartbeat_error', ?)
            """,
            (
                json.dumps(
                    {"error_type": "RuntimeError", "error": "heartbeat failed"}, ensure_ascii=True
                ),
            ),
        )

    listed = runner.invoke(app, ["gateway", "events", "errors", "--json"])
    assert listed.exit_code == 0
    rows = json.loads(listed.stdout)
    assert any(row["type"] == "runtime_error" for row in rows)
    assert any(row["type"] == "heartbeat_error" for row in rows)


def test_gateway_events_errors_supports_type_and_session_filters(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:filter_runtime', '2026-02-14T10:10:00+00:00', 'runtime_error', ?)
            """,
            (
                json.dumps(
                    {"error_type": "RuntimeError", "error": "runtime failed"}, ensure_ascii=True
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:filter_heartbeat', '2026-02-14T10:11:00+00:00', 'heartbeat_error', ?)
            """,
            (
                json.dumps(
                    {"error_type": "RuntimeError", "error": "heartbeat failed"}, ensure_ascii=True
                ),
            ),
        )

    runtime_only = runner.invoke(
        app, ["gateway", "events", "errors", "--type", "runtime_error", "--json"]
    )
    assert runtime_only.exit_code == 0
    runtime_rows = json.loads(runtime_only.stdout)
    assert runtime_rows
    assert all(row["type"] == "runtime_error" for row in runtime_rows)

    session_only = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "errors",
            "--session-id",
            "main:p:filter_heartbeat",
            "--json",
        ],
    )
    assert session_only.exit_code == 0
    session_rows = json.loads(session_only.stdout)
    assert len(session_rows) == 1
    assert session_rows[0]["session_id"] == "main:p:filter_heartbeat"
    assert session_rows[0]["type"] == "heartbeat_error"


def test_gateway_events_errors_rejects_invalid_type_filter(test_env):
    result = runner.invoke(app, ["gateway", "events", "errors", "--type", "oops"])
    assert result.exit_code == 1
    assert "type must be one of" in result.stdout.lower()


def test_gateway_events_errors_supports_since_hours_filter(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now = datetime.now(timezone.utc)
    recent_ts = now.isoformat()
    old_ts = (now - timedelta(hours=48)).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:err_recent', ?, 'runtime_error', ?)
            """,
            (
                recent_ts,
                json.dumps({"error_type": "RuntimeError", "error": "recent"}, ensure_ascii=True),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:err_old', ?, 'runtime_error', ?)
            """,
            (old_ts, json.dumps({"error_type": "RuntimeError", "error": "old"}, ensure_ascii=True)),
        )

    filtered = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "errors",
            "--since-hours",
            "1",
            "--session-id",
            "main:p:err_recent",
            "--json",
        ],
    )
    assert filtered.exit_code == 0
    rows = json.loads(filtered.stdout)
    assert rows
    assert all(row["session_id"] == "main:p:err_recent" for row in rows)


def test_gateway_events_diagnostics_lists_recent_runtime_diagnostics(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:diag_cli', '2026-02-14T10:20:00+00:00', 'runtime_diagnostics', ?)
            """,
            (
                json.dumps(
                    {
                        "provider": "local",
                        "model": "local-echo",
                        "prompt_message_count": 4,
                        "prompt_tokens_estimate": 123,
                        "memory_hits": 2,
                        "compaction_triggered": False,
                        "summary_event_created": False,
                    },
                    ensure_ascii=True,
                ),
            ),
        )

    listed = runner.invoke(app, ["gateway", "events", "diagnostics", "--json"])
    assert listed.exit_code == 0
    rows = json.loads(listed.stdout)
    assert any(row["session_id"] == "main:p:diag_cli" for row in rows)
    target = next(row for row in rows if row["session_id"] == "main:p:diag_cli")
    assert target["provider"] == "local"
    assert target["model"] == "local-echo"
    assert int(target["prompt_tokens_estimate"]) == 123


def test_gateway_events_diagnostics_supports_filters(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:diag_filter_a', '2026-02-14T10:21:00+00:00', 'runtime_diagnostics', ?)
            """,
            (
                json.dumps(
                    {
                        "provider": "local",
                        "model": "local-echo",
                        "prompt_message_count": 3,
                        "prompt_tokens_estimate": 80,
                        "memory_hits": 0,
                        "compaction_triggered": True,
                        "summary_event_created": True,
                    },
                    ensure_ascii=True,
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:diag_filter_b', '2026-02-14T10:22:00+00:00', 'runtime_diagnostics', ?)
            """,
            (
                json.dumps(
                    {
                        "provider": "other",
                        "model": "model-x",
                        "prompt_message_count": 5,
                        "prompt_tokens_estimate": 150,
                        "memory_hits": 1,
                        "compaction_triggered": False,
                        "summary_event_created": False,
                    },
                    ensure_ascii=True,
                ),
            ),
        )

    filtered = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "diagnostics",
            "--provider",
            "local",
            "--compaction-only",
            "--json",
        ],
    )
    assert filtered.exit_code == 0
    rows = json.loads(filtered.stdout)
    assert rows
    assert all(str(row["provider"]).lower() == "local" for row in rows)
    assert all(bool(row["compaction_triggered"]) is True for row in rows)

    by_session = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "diagnostics",
            "--session-id",
            "main:p:diag_filter_b",
            "--json",
        ],
    )
    assert by_session.exit_code == 0
    session_rows = json.loads(by_session.stdout)
    assert len(session_rows) == 1
    assert session_rows[0]["session_id"] == "main:p:diag_filter_b"


def test_gateway_events_diagnostics_supports_since_hours_filter(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now = datetime.now(timezone.utc)
    recent_ts = now.isoformat()
    old_ts = (now - timedelta(hours=72)).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:diag_recent', ?, 'runtime_diagnostics', ?)
            """,
            (
                recent_ts,
                json.dumps(
                    {
                        "provider": "local",
                        "model": "local-echo",
                        "prompt_message_count": 2,
                        "prompt_tokens_estimate": 50,
                        "memory_hits": 0,
                        "compaction_triggered": False,
                        "summary_event_created": False,
                    },
                    ensure_ascii=True,
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:diag_old', ?, 'runtime_diagnostics', ?)
            """,
            (
                old_ts,
                json.dumps(
                    {
                        "provider": "local",
                        "model": "local-echo",
                        "prompt_message_count": 4,
                        "prompt_tokens_estimate": 90,
                        "memory_hits": 0,
                        "compaction_triggered": False,
                        "summary_event_created": False,
                    },
                    ensure_ascii=True,
                ),
            ),
        )

    filtered = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "diagnostics",
            "--since-hours",
            "1",
            "--session-id",
            "main:p:diag_recent",
            "--json",
        ],
    )
    assert filtered.exit_code == 0
    rows = json.loads(filtered.stdout)
    assert rows
    assert all(row["session_id"] == "main:p:diag_recent" for row in rows)


def test_gateway_events_summaries_lists_and_filters(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now = datetime.now(timezone.utc)
    recent_ts = now.isoformat()
    old_ts = (now - timedelta(hours=72)).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:summary_recent', ?, 'system_summary', ?)
            """,
            (
                recent_ts,
                json.dumps(
                    {
                        "summary_text": "Recent summary body",
                        "covered_until_event_id": 42,
                    },
                    ensure_ascii=True,
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:summary_old', ?, 'system_summary', ?)
            """,
            (
                old_ts,
                json.dumps(
                    {
                        "summary_text": "Old summary body",
                        "covered_until_event_id": 7,
                    },
                    ensure_ascii=True,
                ),
            ),
        )

    listed = runner.invoke(app, ["gateway", "events", "summaries", "--json"])
    assert listed.exit_code == 0
    all_rows = json.loads(listed.stdout)
    assert any(row["session_id"] == "main:p:summary_recent" for row in all_rows)
    assert any(row["session_id"] == "main:p:summary_old" for row in all_rows)

    filtered = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "summaries",
            "--session-id",
            "main:p:summary_recent",
            "--since-hours",
            "1",
            "--json",
        ],
    )
    assert filtered.exit_code == 0
    rows = json.loads(filtered.stdout)
    assert len(rows) == 1
    assert rows[0]["session_id"] == "main:p:summary_recent"
    assert int(rows[0]["covered_until_event_id"]) == 42


def test_gateway_events_approvals_lists_and_filters(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now = datetime.now(timezone.utc)
    recent_ts = now.isoformat()
    old_ts = (now - timedelta(hours=72)).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:approval_recent', ?, 'approval_request', ?)
            """,
            (
                recent_ts,
                json.dumps(
                    {
                        "request_id": "req_cli_a",
                        "tool_name": "run_command",
                        "reason": "Command requires approval",
                    },
                    ensure_ascii=True,
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:approval_recent', ?, 'approval_grant', ?)
            """,
            (
                recent_ts,
                json.dumps(
                    {
                        "request_id": "req_cli_a",
                        "tool_name": "run_command",
                        "decision": "allow",
                    },
                    ensure_ascii=True,
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:approval_old', ?, 'approval_deny', ?)
            """,
            (
                old_ts,
                json.dumps(
                    {
                        "request_id": "req_cli_b",
                        "tool_name": "run_command",
                        "decision": "deny",
                        "reason": "identity_mismatch",
                    },
                    ensure_ascii=True,
                ),
            ),
        )

    listed = runner.invoke(app, ["gateway", "events", "approvals", "--json"])
    assert listed.exit_code == 0
    rows = json.loads(listed.stdout)
    assert any(row["type"] == "approval_request" for row in rows)
    assert any(row["type"] == "approval_grant" for row in rows)
    assert any(row["type"] == "approval_deny" for row in rows)

    by_request = runner.invoke(
        app, ["gateway", "events", "approvals", "--request-id", "req_cli_a", "--json"]
    )
    assert by_request.exit_code == 0
    req_rows = json.loads(by_request.stdout)
    assert req_rows
    assert all(row["request_id"] == "req_cli_a" for row in req_rows)

    recent_only = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "approvals",
            "--session-id",
            "main:p:approval_recent",
            "--since-hours",
            "1",
            "--json",
        ],
    )
    assert recent_only.exit_code == 0
    recent_rows = json.loads(recent_only.stdout)
    assert recent_rows
    assert all(row["session_id"] == "main:p:approval_recent" for row in recent_rows)


def test_gateway_events_approvals_rejects_invalid_type_filter(test_env):
    result = runner.invoke(app, ["gateway", "events", "approvals", "--type", "oops"])
    assert result.exit_code == 1
    assert "type must be one of" in result.stdout.lower()


def test_gateway_events_export_outputs_jsonl_timeline_to_stdout(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now = datetime.now(timezone.utc)
    recent_ts = now.isoformat()
    old_ts = (now - timedelta(hours=96)).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_cli', ?, 'runtime_error', ?)
            """,
            (
                recent_ts,
                json.dumps({"error_type": "RuntimeError", "error": "recent"}, ensure_ascii=True),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_cli', ?, 'approval_request', ?)
            """,
            (
                recent_ts,
                json.dumps(
                    {"request_id": "req_export_1", "tool_name": "run_command"}, ensure_ascii=True
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_cli', ?, 'runtime_error', ?)
            """,
            (
                old_ts,
                json.dumps({"error_type": "RuntimeError", "error": "old"}, ensure_ascii=True),
            ),
        )

    exported = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "export",
            "--session-id",
            "main:p:export_cli",
            "--types",
            "runtime_error,approval_request",
            "--since-hours",
            "1",
        ],
    )
    assert exported.exit_code == 0
    lines = [line for line in exported.stdout.splitlines() if line.strip()]
    assert len(lines) == 2
    rows = [json.loads(line) for line in lines]
    assert [row["type"] for row in rows] == ["runtime_error", "approval_request"]
    assert rows[0]["event_id"] < rows[1]["event_id"]


def test_gateway_events_export_writes_file_and_json_summary(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    out_path = Path(test_env["temp_dir"]) / "incident-bundle.jsonl"

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_file', ?, 'system_summary', ?)
            """,
            (
                now_iso,
                json.dumps(
                    {"summary_text": "bundle summary", "covered_until_event_id": 11},
                    ensure_ascii=True,
                ),
            ),
        )

    exported = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "export",
            "--session-id",
            "main:p:export_file",
            "--types",
            "system_summary",
            "--output",
            str(out_path),
            "--json",
        ],
    )
    assert exported.exit_code == 0
    summary = json.loads(exported.stdout)
    assert int(summary["exported"]) == 1
    assert int(summary["exported_events"]) == 1
    assert summary["output"] == str(out_path)
    assert int(summary["events_bytes"]) > 0
    assert len(str(summary["events_sha256"])) == 64
    assert out_path.exists()
    file_text = out_path.read_text(encoding="utf-8")
    lines = [line for line in file_text.splitlines() if line.strip()]
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["session_id"] == "main:p:export_file"
    assert row["type"] == "system_summary"
    assert summary["events_sha256"] == hashlib.sha256(file_text.encode("utf-8")).hexdigest()


def test_gateway_events_export_rejects_invalid_types(test_env):
    result = runner.invoke(
        app, ["gateway", "events", "export", "--types", "runtime_error,bad_type"]
    )
    assert result.exit_code == 1
    assert "invalid --types value" in result.stdout.lower()


def test_gateway_events_export_redacts_sensitive_payload_by_default(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_redact', ?, 'runtime_error', ?)
            """,
            (
                now_iso,
                json.dumps(
                    {
                        "error_type": "RuntimeError",
                        "error": "token sk-ABCDEF1234567890ZZZZ for user@example.com",
                    },
                    ensure_ascii=True,
                ),
            ),
        )

    exported = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "export",
            "--session-id",
            "main:p:export_redact",
            "--types",
            "runtime_error",
        ],
    )
    assert exported.exit_code == 0
    lines = [line for line in exported.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    row = json.loads(lines[0])
    payload = row.get("payload") or {}
    error_text = str(payload.get("error") or "")
    assert "[REDACTED]" in error_text
    assert "user@example.com" not in error_text
    assert "sk-ABCDEF1234567890ZZZZ" not in error_text


def test_gateway_events_export_supports_request_id_filter(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_req', ?, 'approval_request', ?)
            """,
            (
                now_iso,
                json.dumps(
                    {"request_id": "req_export_target", "tool_name": "run_command"},
                    ensure_ascii=True,
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_req', ?, 'approval_grant', ?)
            """,
            (
                now_iso,
                json.dumps(
                    {"request_id": "req_export_other", "tool_name": "run_command"},
                    ensure_ascii=True,
                ),
            ),
        )

    exported = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "export",
            "--session-id",
            "main:p:export_req",
            "--types",
            "approval_request,approval_grant",
            "--request-id",
            "req_export_target",
        ],
    )
    assert exported.exit_code == 0
    lines = [line for line in exported.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["type"] == "approval_request"
    assert row["payload"]["request_id"] == "req_export_target"


def test_gateway_events_export_writes_gzip_bundle_and_json_summary(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    out_path = Path(test_env["temp_dir"]) / "incident-bundle.jsonl.gz"

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_gzip', ?, 'runtime_error', ?)
            """,
            (
                now_iso,
                json.dumps({"error_type": "RuntimeError", "error": "gzip me"}, ensure_ascii=True),
            ),
        )

    exported = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "export",
            "--session-id",
            "main:p:export_gzip",
            "--types",
            "runtime_error",
            "--output",
            str(out_path),
            "--gzip",
            "--json",
        ],
    )
    assert exported.exit_code == 0
    summary = json.loads(exported.stdout)
    assert int(summary["exported"]) == 1
    assert bool(summary["gzip"]) is True
    assert out_path.exists()
    with gzip.open(out_path, "rt", encoding="utf-8") as handle:
        lines = [line for line in handle.read().splitlines() if line.strip()]
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["session_id"] == "main:p:export_gzip"
    assert row["type"] == "runtime_error"


def test_gateway_events_export_rejects_gzip_stdout(test_env):
    result = runner.invoke(app, ["gateway", "events", "export", "--gzip"])
    assert result.exit_code == 1
    assert "--gzip requires --output" in result.stdout.lower()


def test_gateway_events_export_include_meta_prepends_metadata_record(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_meta', ?, 'runtime_error', ?)
            """,
            (
                now_iso,
                json.dumps(
                    {"error_type": "RuntimeError", "error": "meta row test"}, ensure_ascii=True
                ),
            ),
        )

    exported = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "export",
            "--session-id",
            "main:p:export_meta",
            "--types",
            "runtime_error",
            "--include-meta",
        ],
    )
    assert exported.exit_code == 0
    lines = [line for line in exported.stdout.splitlines() if line.strip()]
    assert len(lines) == 2
    meta = json.loads(lines[0])
    event = json.loads(lines[1])
    assert "bundle_meta" in meta
    assert meta["bundle_meta"]["session_id"] == "main:p:export_meta"
    assert meta["bundle_meta"]["exported_rows"] == 1
    assert int(meta["bundle_meta"]["events_bytes"]) > 0
    assert len(str(meta["bundle_meta"]["events_sha256"])) == 64
    event_payload = lines[1] + "\n"
    assert (
        meta["bundle_meta"]["events_sha256"]
        == hashlib.sha256(event_payload.encode("utf-8")).hexdigest()
    )
    assert event["type"] == "runtime_error"


def test_gateway_events_export_supports_profile_runtime(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_profile', ?, 'runtime_error', ?)
            """,
            (
                now_iso,
                json.dumps(
                    {"error_type": "RuntimeError", "error": "runtime event"}, ensure_ascii=True
                ),
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_profile', ?, 'approval_request', ?)
            """,
            (
                now_iso,
                json.dumps(
                    {"request_id": "req_profile", "tool_name": "run_command"}, ensure_ascii=True
                ),
            ),
        )

    exported = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "export",
            "--session-id",
            "main:p:export_profile",
            "--profile",
            "runtime",
        ],
    )
    assert exported.exit_code == 0
    lines = [line for line in exported.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["type"] == "runtime_error"


def test_gateway_events_export_rejects_profile_and_types_combo(test_env):
    result = runner.invoke(
        app,
        ["gateway", "events", "export", "--profile", "runtime", "--types", "runtime_error"],
    )
    assert result.exit_code == 1
    assert "use either --profile or --types" in result.stdout.lower()


def test_gateway_events_export_supports_event_id_bounds(test_env):
    db_path = _state_db_path()
    run_migrations(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()

    with _runtime_connection() as conn:
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_bounds', ?, 'runtime_error', ?)
            """,
            (now_iso, json.dumps({"error": "first"}, ensure_ascii=True)),
        )
        conn.execute(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES ('main:p:export_bounds', ?, 'runtime_error', ?)
            """,
            (now_iso, json.dumps({"error": "second"}, ensure_ascii=True)),
        )
        rows = conn.execute(
            """
            SELECT event_id
            FROM session_events
            WHERE session_id = 'main:p:export_bounds'
            ORDER BY event_id ASC
            """
        ).fetchall()
    assert len(rows) >= 2
    first_event_id = int(rows[0][0])
    second_event_id = int(rows[1][0])

    exported = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "export",
            "--session-id",
            "main:p:export_bounds",
            "--types",
            "runtime_error",
            "--from-event-id",
            str(second_event_id),
            "--to-event-id",
            str(second_event_id),
        ],
    )
    assert exported.exit_code == 0
    lines = [line for line in exported.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert int(row["event_id"]) == second_event_id
    assert int(row["event_id"]) != first_event_id


def test_gateway_events_export_rejects_invalid_event_id_bounds(test_env):
    result = runner.invoke(
        app,
        [
            "gateway",
            "events",
            "export",
            "--from-event-id",
            "20",
            "--to-event-id",
            "10",
        ],
    )
    assert result.exit_code == 1
    assert "from-event-id cannot be greater" in result.stdout.lower()
