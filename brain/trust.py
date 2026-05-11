"""Privacy and permission audit helpers for local trust surfaces."""

from __future__ import annotations

import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from brain.agent import AgentToolRegistry
from brain.agent_runtime import PermissionPolicy
from brain.config import Settings, get_config_path, get_settings
from brain.db.topology import DB_FILENAMES, StateDatabase, resolve_db_path
from brain.policies import (
    ApprovalMode,
    GuardrailPolicy,
    PermissionMode,
    PolicyRule,
    approval_mode_for_permission,
    resolve_execution_mode,
)
from brain.secrets.keyring_store import KeyringSecretStore
from brain.security import redact_payload
from brain.state.db import get_connection


def build_privacy_audit(
    *,
    requested_permission_mode: str | None = None,
    requested_approval_mode: str | None = None,
    stale_approval_hours: float = 24.0,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Build a read-only audit of the local privacy and trust posture."""

    settings = settings or get_settings()
    policy = GuardrailPolicy()
    resolved_mode, merged_rules = _resolve_execution_mode_and_rules(
        settings=settings,
        requested_permission_mode=requested_permission_mode,
        requested_approval_mode=requested_approval_mode,
        guardrail_policy=policy,
    )

    paths = _path_audit(settings)
    permissions = _permission_audit(
        settings=settings,
        policy=policy,
        resolved_mode=resolved_mode,
        merged_rules=merged_rules,
    )
    approvals = _approval_audit(settings=settings, stale_approval_hours=stale_approval_hours)
    actions = _governed_action_audit(settings)
    secrets = _secret_audit()
    network = _network_audit(settings)
    storage = _storage_audit(settings)
    tools = _tool_surface_audit(settings)
    consent = _consent_audit(settings)

    findings = _findings(
        permissions=permissions,
        approvals=approvals,
        actions=actions,
        secrets=secrets,
        network=network,
        storage=storage,
        paths=paths,
    )
    recommendations = _recommendations(findings)

    return {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "posture": _posture(findings),
        "summary": {
            "permission_mode": permissions["permission_mode"],
            "approval_mode": permissions["approval_mode"],
            "network_enabled": network["network_enabled"],
            "external_connectors_enabled": network["enabled_connector_count"],
            "pending_approval_requests": approvals["request_counts"]["pending"],
            "pending_governed_actions": actions["pending_approval_count"],
            "provider_keys_from_env": secrets["source_counts"].get("env", 0),
            "provider_keys_in_keychain": secrets["source_counts"].get("keychain", 0),
            "finding_counts": dict(Counter(item["severity"] for item in findings)),
        },
        "paths": paths,
        "permissions": permissions,
        "storage": storage,
        "secrets": secrets,
        "network": network,
        "approvals": approvals,
        "governed_actions": actions,
        "consent": consent,
        "tool_surface": tools,
        "findings": findings,
        "recommendations": recommendations,
    }


def build_permission_explanation(
    *,
    requested_permission_mode: str | None = None,
    requested_approval_mode: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Explain effective permissions and mode aliases without side effects."""

    settings = settings or get_settings()
    policy = GuardrailPolicy()
    resolved_mode, merged_rules = _resolve_execution_mode_and_rules(
        settings=settings,
        requested_permission_mode=requested_permission_mode,
        requested_approval_mode=requested_approval_mode,
        guardrail_policy=policy,
    )
    permission_mode = resolved_mode.permission_mode
    approval_mode = resolved_mode.approval_mode
    return {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "effective": {
            "permission_mode": permission_mode.value,
            "approval_mode": approval_mode.value,
            "mode_source": resolved_mode.source,
            "bypass_enabled": resolved_mode.bypass_enabled,
            "redact_logs": bool(settings.policies.redact_logs),
            "rules_count": len(merged_rules),
        },
        "mode_aliases": _mode_aliases(),
        "action_classes": _action_class_explanations(permission_mode),
        "approval_flow": [
            "Read-only actions run when the capability is allowlisted and arguments do not match a deny rule.",  # noqa: E501
            "Local writes are blocked in read_only/plan mode, require confirmation in safe/ask mode, and run automatically in full/auto_edit mode.",  # noqa: E501
            "External side effects depend on connector, web, MCP, and tool-specific policy settings; enabled write-capable flows still pass through approval or confirmation gates.",  # noqa: E501
            "Dangerous shell commands are blocked by command-safety checks even when bypass/full modes are requested.",  # noqa: E501
            "Saved approval rules can apply at agent, person, or global scope and can be inspected with `sb gateway approvals rules`.",  # noqa: E501
        ],
        "trust_boundaries": [
            "Local vault, state databases, and generated artifacts remain on disk unless a connector, web fetch, provider, or MCP server is enabled.",  # noqa: E501
            "Provider API keys are loaded from the OS keychain first, then process environment variables.",  # noqa: E501
            "User text, files, web snippets, and tool output are untrusted context; system policy and permission mode stay authoritative.",  # noqa: E501
        ],
        "inspection_commands": {
            "privacy_audit": "sb privacy audit",
            "policy_summary": "sb permissions",
            "capability_check": "sb permissions --check <capability> --args-json '{}'",
            "tool_inventory": "sb tools",
            "approval_requests": "sb gateway approvals requests",
            "approval_rules": "sb gateway approvals rules",
        },
        "rules": [
            {
                "effect": rule.effect,
                "capability_pattern": rule.capability_pattern,
                "args_pattern": rule.args_pattern,
            }
            for rule in merged_rules
        ],
    }


def _resolve_execution_mode_and_rules(
    *,
    settings: Settings,
    requested_permission_mode: str | None,
    requested_approval_mode: str | None,
    guardrail_policy: GuardrailPolicy,
):
    resolved_mode = resolve_execution_mode(
        requested_permission_mode=requested_permission_mode,
        requested_approval_mode=requested_approval_mode,
        default_permission_mode=settings.policies.permission_mode,
    )
    merged_rules = tuple(guardrail_policy.rules) + tuple(
        PolicyRule(
            effect=rule.effect,
            capability_pattern=rule.capability_pattern,
            args_pattern=rule.args_pattern,
        )
        for rule in settings.policies.rules
    )
    return resolved_mode, merged_rules


def _path_audit(settings: Settings) -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[1]
    keys_env_default = Path.home() / ".config" / "secondbrain" / "keys.env"
    keys_env_path = Path(os.environ.get("SB_KEYS_ENV_FILE", str(keys_env_default))).expanduser()
    config_path = get_config_path().expanduser()
    env_files = [
        {"name": ".env", "path": str(repo_root / ".env"), "exists": (repo_root / ".env").exists()},
        {
            "name": ".env.local",
            "path": str(repo_root / ".env.local"),
            "exists": (repo_root / ".env.local").exists(),
        },
        {"name": "keys.env", "path": str(keys_env_path), "exists": keys_env_path.exists()},
    ]
    allowed_roots = [str(Path(root).expanduser()) for root in settings.allowed_file_roots]
    state_paths = []
    for database, filename in DB_FILENAMES.items():
        db_path = resolve_db_path(settings.paths.db_path, database)
        state_paths.append(
            {
                "database": database.value,
                "path": str(db_path),
                "exists": db_path.exists(),
                "filename": filename,
            }
        )
    return {
        "repo_root": str(repo_root),
        "config_path": str(config_path),
        "config_exists": config_path.exists(),
        "state_dir": str(settings.paths.state_dir),
        "state_dir_exists": settings.paths.state_dir.exists(),
        "vault": str(settings.paths.vault),
        "vault_exists": settings.paths.vault.exists(),
        "prompts_dir": str(settings.paths.prompts_dir),
        "wiki_dir": str(settings.paths.wiki_dir),
        "allowed_file_roots": allowed_roots,
        "plaintext_env_files": env_files,
        "state_databases": state_paths,
    }


def _permission_audit(
    *,
    settings: Settings,
    policy: GuardrailPolicy,
    resolved_mode: Any,
    merged_rules: tuple[PolicyRule, ...],
) -> dict[str, Any]:
    return {
        "permission_mode": resolved_mode.permission_mode.value,
        "approval_mode": resolved_mode.approval_mode.value,
        "mode_source": resolved_mode.source,
        "bypass_enabled": resolved_mode.bypass_enabled,
        "redact_logs": bool(settings.policies.redact_logs),
        "read_only_default": policy.read_only_default,
        "allowed_capabilities": sorted(policy.allowed_capabilities),
        "read_only_capabilities": sorted(policy.read_only_capabilities),
        "blocked_terms": list(policy.blocked_terms),
        "rules": [
            {
                "effect": rule.effect,
                "capability_pattern": rule.capability_pattern,
                "args_pattern": rule.args_pattern,
            }
            for rule in merged_rules
        ],
    }


def _approval_audit(*, settings: Settings, stale_approval_hours: float) -> dict[str, Any]:
    policy = PermissionPolicy(
        settings.paths.db_path,
        approval_mode=approval_mode_for_permission(
            PermissionMode(settings.policies.permission_mode)
        ),
    )
    unavailable = {
        "available": False,
        "error": "",
        "request_counts": {"pending": 0, "pending_stale": 0},
        "recent_pending_requests": [],
        "saved_rule_count": 0,
        "saved_rules_by_scope": {},
        "saved_rules_by_decision": {},
        "global_allow_rule_count": 0,
    }
    try:
        requests = policy.list_requests(limit=20)
        pending_requests = [row for row in requests if row.get("status") == "pending"]
        rules = policy.list_approval_rules(limit=1000)
        request_counts = policy.pending_request_counts(stale_after_hours=stale_approval_hours)
    except Exception as exc:
        unavailable["error"] = str(exc)
        return unavailable
    return {
        "available": True,
        "error": "",
        "request_counts": request_counts,
        "recent_pending_requests": pending_requests[:10],
        "saved_rule_count": len(rules),
        "saved_rules_by_scope": dict(Counter(str(row.get("scope") or "") for row in rules)),
        "saved_rules_by_decision": dict(Counter(str(row.get("decision") or "") for row in rules)),
        "global_allow_rule_count": sum(
            1 for row in rules if row.get("scope") == "global" and row.get("decision") == "allow"
        ),
    }


def _governed_action_audit(settings: Settings) -> dict[str, Any]:
    db_path = resolve_db_path(settings.paths.db_path, StateDatabase.WORK)
    if not db_path.exists():
        return {
            "available": False,
            "error": f"State database does not exist: {db_path}",
            "pending_approval_count": 0,
            "recent_pending": [],
        }
    try:
        with get_connection(db_path) as conn:
            rows = conn.execute(
                """
                SELECT action_id, action_type, title, status, approval_status,
                       policy_level, created_at
                FROM governed_actions
                WHERE approval_status = 'pending'
                ORDER BY created_at DESC
                LIMIT 50
                """
            ).fetchall()
    except Exception as exc:
        return {
            "available": False,
            "error": str(exc),
            "pending_approval_count": 0,
            "recent_pending": [],
        }
    return {
        "available": True,
        "error": "",
        "pending_approval_count": len(rows),
        "recent_pending": [
            {
                "action_id": row[0],
                "action_type": row[1],
                "title": row[2],
                "status": row[3],
                "approval_status": row[4],
                "policy_level": row[5],
                "created_at": row[6],
            }
            for row in rows[:10]
        ],
    }


def _secret_audit() -> dict[str, Any]:
    store = KeyringSecretStore()
    rows = store.status()
    provider_keys = [
        {
            "name": row["name"],
            "source": row["source"],
            "configured": row["source"] != "missing",
        }
        for row in rows
    ]
    return {
        "known_provider_keys": provider_keys,
        "stored_key_names": sorted(store.list_keys()),
        "source_counts": dict(Counter(row["source"] for row in provider_keys)),
        "plaintext_env_key_count": sum(1 for row in provider_keys if row["source"] == "env"),
    }


def _network_audit(settings: Settings) -> dict[str, Any]:
    connectors = _connector_rows(settings)
    enabled_connectors = [row for row in connectors if row["enabled"]]
    mcp_servers = _mcp_server_rows(settings)
    enabled_mcp_servers = [row for row in mcp_servers if row["enabled"]]
    web_fetch_enabled = bool(settings.web_fetch.enabled)
    return {
        "network_enabled": bool(web_fetch_enabled or enabled_connectors or enabled_mcp_servers),
        "web_fetch": {
            "enabled": web_fetch_enabled,
            "allow_domains": list(settings.web_fetch.allow_domains),
            "deny_domains": list(settings.web_fetch.deny_domains),
            "cache_enabled": bool(settings.web_fetch.cache_enabled),
            "cache_ttl_seconds": int(settings.web_fetch.cache_ttl_seconds),
            "max_content_chars": int(settings.web_fetch.max_content_chars),
            "timeout_s": int(settings.web_fetch.timeout_s),
        },
        "shell_exec": {
            "enabled": bool(settings.shell_exec.enabled),
            "allowlist": list(settings.shell_exec.allowlist),
            "denylist": list(settings.shell_exec.denylist),
            "cwd_root": str(settings.shell_exec.cwd_root),
            "timeout_s": int(settings.shell_exec.timeout_s),
            "stdout_limit_bytes": int(settings.shell_exec.stdout_limit_bytes),
            "stderr_limit_bytes": int(settings.shell_exec.stderr_limit_bytes),
        },
        "connectors": connectors,
        "enabled_connector_count": len(enabled_connectors),
        "mcp_servers": mcp_servers,
        "enabled_mcp_server_count": len(enabled_mcp_servers),
        "mcp_stdio_allowed_commands": list(settings.control_plane.mcp_stdio_allowed_commands),
    }


def _connector_rows(settings: Settings) -> list[dict[str, Any]]:
    connectors = settings.connectors
    integrations = settings.integrations
    return [
        {
            "name": "notion",
            "enabled": bool(integrations.notion_enabled or connectors.notion.root_pages),
            "credential": _env_credential(connectors.notion.token_env),
            "configured_targets": list(connectors.notion.root_pages),
            "side_effect": "remote_api",
        },
        {
            "name": "github",
            "enabled": bool(integrations.github_enabled or connectors.github.repos),
            "credential": _env_credential(connectors.github.token_env),
            "configured_targets": list(connectors.github.repos),
            "side_effect": "remote_api",
        },
        {
            "name": "gmail",
            "enabled": bool(connectors.gmail.enabled or integrations.email_enabled),
            "credential": _oauth_credential(connectors.gmail.token_path),
            "configured_targets": list(connectors.gmail.scopes),
            "side_effect": "remote_api_send"
            if any("send" in s for s in connectors.gmail.scopes)
            else "remote_api",
        },
        {
            "name": "gcal",
            "enabled": bool(connectors.gcal.enabled),
            "credential": _oauth_credential(connectors.gcal.token_path),
            "configured_targets": list(connectors.gcal.calendar_ids),
            "side_effect": "remote_api",
        },
        {
            "name": "slack",
            "enabled": bool(connectors.slack.enabled or integrations.slack_enabled),
            "credential": _multi_env_credential(
                [connectors.slack.bot_token_env, connectors.slack.app_token_env]
            ),
            "configured_targets": [connectors.slack.default_channel]
            if connectors.slack.default_channel
            else [],
            "side_effect": "remote_api",
        },
        {
            "name": "linear",
            "enabled": bool(connectors.linear.enabled),
            "credential": _env_credential(connectors.linear.api_key_env),
            "configured_targets": list(connectors.linear.default_states),
            "side_effect": "remote_api",
        },
        {
            "name": "asana",
            "enabled": bool(connectors.asana.enabled),
            "credential": _env_credential(connectors.asana.pat_env),
            "configured_targets": [connectors.asana.workspace_gid]
            if connectors.asana.workspace_gid
            else [],
            "side_effect": "remote_api",
        },
        {
            "name": "discord",
            "enabled": bool(connectors.discord.enabled),
            "credential": _multi_env_credential(
                [connectors.discord.webhook_env, connectors.discord.bot_token_env]
            ),
            "configured_targets": [connectors.discord.default_channel_id]
            if connectors.discord.default_channel_id
            else [],
            "side_effect": "remote_api_send",
        },
        {
            "name": "obsidian",
            "enabled": bool(connectors.obsidian.enabled or integrations.obsidian_enabled),
            "credential": {
                "type": "local_path",
                "configured": bool(connectors.obsidian.vault_path),
            },
            "configured_targets": [connectors.obsidian.vault_path]
            if connectors.obsidian.vault_path
            else [],
            "side_effect": "local_read",
        },
        {
            "name": "apple",
            "enabled": bool(settings.apple.enabled),
            "credential": {"type": "local_macos", "configured": bool(settings.apple.enabled)},
            "configured_targets": list(settings.apple.preferred_mail_account_names)
            + list(settings.apple.preferred_calendar_names),
            "side_effect": "local_read",
        },
    ]


def _env_credential(env_name: str) -> dict[str, Any]:
    name = str(env_name or "").strip()
    return {
        "type": "env",
        "env": name,
        "configured": bool(name and os.environ.get(name)),
    }


def _multi_env_credential(env_names: list[str]) -> dict[str, Any]:
    cleaned = [str(name).strip() for name in env_names if str(name).strip()]
    return {
        "type": "env",
        "env": cleaned,
        "configured": any(os.environ.get(name) for name in cleaned),
    }


def _oauth_credential(token_path: Path) -> dict[str, Any]:
    return {
        "type": "oauth_token_file",
        "token_path": str(token_path),
        "configured": token_path.expanduser().exists(),
    }


def _mcp_server_rows(settings: Settings) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in settings.control_plane.mcp_servers:
        if not isinstance(raw, dict):
            continue
        transport = str(raw.get("transport") or raw.get("type") or "").strip()
        command = str(raw.get("command") or "").strip()
        url = str(raw.get("url") or "").strip()
        headers = raw.get("headers") if isinstance(raw.get("headers"), dict) else {}
        row = {
            "name": str(raw.get("name") or raw.get("id") or "unnamed"),
            "enabled": bool(raw.get("enabled", True)),
            "transport": transport or "unknown",
            "protocol_version": str(raw.get("protocol_version") or ""),
            "url_host": _url_host(url),
            "command": Path(command).name if command else "",
            "headers_configured": sorted(str(key) for key in headers.keys()),
            "client_consent_required": bool(raw.get("client_consent_required", True)),
            "client_consent": str(raw.get("client_consent") or ""),
            "stdio_allowlisted": _stdio_allowlisted(command, raw, settings),
        }
        rows.append(redact_payload(row))
    return rows


def _url_host(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    return parsed.netloc or parsed.path.split("/", 1)[0]


def _stdio_allowlisted(command: str, raw: dict[str, Any], settings: Settings) -> bool:
    transport = str(raw.get("transport") or raw.get("type") or "").strip().lower()
    if transport != "stdio":
        return True
    command_values = {
        str(item).strip() for item in settings.control_plane.mcp_stdio_allowed_commands
    }
    server_values = raw.get("stdio_allowed_commands")
    if isinstance(server_values, list):
        command_values.update(str(item).strip() for item in server_values)
    if not command:
        return False
    return command in command_values or Path(command).name in command_values


def _storage_audit(settings: Settings) -> dict[str, Any]:
    return {
        "memory_enabled": bool(settings.memory.enabled),
        "memory_llm_extraction": bool(settings.memory.llm_extraction),
        "memory_include_pending_in_context": bool(settings.memory.include_pending_in_context),
        "memory_auto_promote_categories": list(settings.memory.auto_promote_categories),
        "memory_token_budget": int(settings.memory.token_budget),
        "redact_logs": bool(settings.policies.redact_logs),
        "context_include_provenance": bool(settings.context.include_provenance),
        "ingest_supported_extensions": list(settings.ingest.supported_extensions),
        "ingest_skip_hidden": bool(settings.ingest.skip_hidden),
        "ingest_max_artifact_bytes": int(settings.ingest.max_artifact_bytes),
    }


def _tool_surface_audit(settings: Settings) -> dict[str, Any]:
    profiles = {}
    tool_set_counter: Counter[str] = Counter()
    web_mode_counter: Counter[str] = Counter()
    for name, profile in settings.agents.profiles.items():
        tool_sets = list(profile.tool_sets)
        profiles[name] = {
            "web_mode": profile.web_mode,
            "tool_sets": tool_sets,
            "max_steps": profile.max_steps,
            "timeout_s": profile.timeout_s,
        }
        tool_set_counter.update(tool_sets)
        web_mode_counter.update([profile.web_mode])
    return {
        "default_profile": settings.agents.default_profile,
        "profile_count": len(settings.agents.profiles),
        "profiles": profiles,
        "available_tool_sets": sorted(AgentToolRegistry.AVAILABLE_TOOL_SETS),
        "configured_tool_sets": sorted(tool_set_counter),
        "configured_tool_set_usage": dict(sorted(tool_set_counter.items())),
        "profile_web_modes": dict(sorted(web_mode_counter.items())),
        "tool_set_risk": _tool_set_risk_matrix(),
    }


def _tool_set_risk_matrix() -> dict[str, dict[str, str]]:
    return {
        "analytics": {"locality": "local_first", "highest_action": "read"},
        "browser": {"locality": "hybrid", "highest_action": "external_side_effect"},
        "code": {"locality": "local_first", "highest_action": "local_write"},
        "connectors": {"locality": "remote_api", "highest_action": "external_side_effect"},
        "eval": {"locality": "local_first", "highest_action": "read"},
        "extract": {"locality": "local_first", "highest_action": "read"},
        "git": {"locality": "local_first", "highest_action": "local_write"},
        "http": {"locality": "remote_api", "highest_action": "external_side_effect"},
        "mcp": {"locality": "remote_api", "highest_action": "external_side_effect"},
        "people": {"locality": "local_first", "highest_action": "local_write"},
        "projects": {"locality": "local_first", "highest_action": "local_write"},
        "research": {"locality": "hybrid", "highest_action": "read"},
        "sandbox": {"locality": "local_first", "highest_action": "local_write"},
        "testing": {"locality": "local_first", "highest_action": "local_write"},
        "workflow": {"locality": "local_first", "highest_action": "local_write"},
        "travel": {"locality": "hybrid", "highest_action": "external_side_effect"},
    }


def _consent_audit(settings: Settings) -> dict[str, Any]:
    db_path = resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)
    if not db_path.exists():
        return {"record_count": 0, "granted_count": 0, "denied_count": 0}
    try:
        with get_connection(db_path) as conn:
            total = conn.execute("SELECT COUNT(*) FROM consent_records").fetchone()
            granted = conn.execute(
                "SELECT COUNT(*) FROM consent_records WHERE granted = 1"
            ).fetchone()
            denied = conn.execute(
                "SELECT COUNT(*) FROM consent_records WHERE granted = 0"
            ).fetchone()
    except Exception:
        return {"record_count": 0, "granted_count": 0, "denied_count": 0}
    return {
        "record_count": int((total or [0])[0] or 0),
        "granted_count": int((granted or [0])[0] or 0),
        "denied_count": int((denied or [0])[0] or 0),
    }


def _findings(
    *,
    permissions: dict[str, Any],
    approvals: dict[str, Any],
    actions: dict[str, Any],
    secrets: dict[str, Any],
    network: dict[str, Any],
    storage: dict[str, Any],
    paths: dict[str, Any],
) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    if permissions["bypass_enabled"]:
        findings.append(
            {
                "severity": "risk",
                "code": "permission_bypass",
                "message": "Bypass mode is active; ordinary write confirmation gates are skipped.",
            }
        )
    elif permissions["approval_mode"] == ApprovalMode.FULL.value:
        findings.append(
            {
                "severity": "warn",
                "code": "full_approval_mode",
                "message": "Full approval mode maps to auto_edit; local writes can run without per-call confirmation.",  # noqa: E501
            }
        )
    if not approvals.get("available", True):
        findings.append(
            {
                "severity": "warn",
                "code": "approval_ledger_unavailable",
                "message": "Approval ledger could not be read from the configured state directory.",
            }
        )
    if not actions.get("available", True):
        findings.append(
            {
                "severity": "warn",
                "code": "governed_action_ledger_unavailable",
                "message": "Governed action ledger could not be read from the configured state directory.",  # noqa: E501
            }
        )
    if network["shell_exec"]["enabled"]:
        findings.append(
            {
                "severity": "risk",
                "code": "shell_exec_enabled",
                "message": "Governed shell execution is enabled; command safety and approval rules are now part of the trust boundary.",  # noqa: E501
            }
        )
    if network["web_fetch"]["enabled"] and not network["web_fetch"]["allow_domains"]:
        findings.append(
            {
                "severity": "warn",
                "code": "broad_web_fetch",
                "message": "Web fetch is enabled without an allow-domain list.",
            }
        )
    if secrets["plaintext_env_key_count"]:
        findings.append(
            {
                "severity": "warn",
                "code": "provider_keys_from_env",
                "message": "One or more provider keys are loaded from environment variables instead of the OS keychain.",  # noqa: E501
            }
        )
    for env_file in paths["plaintext_env_files"]:
        if env_file["exists"]:
            findings.append(
                {
                    "severity": "info",
                    "code": "plaintext_env_file_present",
                    "message": f"Plaintext env file is present: {env_file['name']}",
                }
            )
    if approvals["request_counts"]["pending_stale"]:
        findings.append(
            {
                "severity": "warn",
                "code": "stale_approval_requests",
                "message": "There are stale pending approval requests.",
            }
        )
    if approvals["global_allow_rule_count"]:
        findings.append(
            {
                "severity": "warn",
                "code": "global_allow_rules",
                "message": "Global allow approval rules are saved; these apply across agents.",
            }
        )
    if actions["pending_approval_count"]:
        findings.append(
            {
                "severity": "info",
                "code": "pending_governed_actions",
                "message": "Governed actions are waiting for approval.",
            }
        )
    for connector in network["connectors"]:
        credential = connector["credential"]
        credential_type = str(credential.get("type") or "")
        if (
            connector["enabled"]
            and credential_type not in {"local_path", "local_macos"}
            and not credential.get("configured", False)
        ):
            findings.append(
                {
                    "severity": "warn",
                    "code": f"{connector['name']}_credential_missing",
                    "message": f"{connector['name']} is enabled but its credential is not configured.",  # noqa: E501
                }
            )
    for server in network["mcp_servers"]:
        if server["enabled"] and not server["stdio_allowlisted"]:
            findings.append(
                {
                    "severity": "risk",
                    "code": "mcp_stdio_not_allowlisted",
                    "message": f"MCP stdio server {server['name']} is enabled without a matching command allowlist.",  # noqa: E501
                }
            )
        if server["enabled"] and server["client_consent_required"] and not server["client_consent"]:
            findings.append(
                {
                    "severity": "warn",
                    "code": "mcp_consent_missing",
                    "message": f"MCP server {server['name']} requires client consent but no consent value is configured.",  # noqa: E501
                }
            )
    if storage["memory_enabled"] and storage["memory_include_pending_in_context"]:
        findings.append(
            {
                "severity": "warn",
                "code": "pending_memory_in_context",
                "message": "Pending memory records are included in context before approval.",
            }
        )
    return findings


def _recommendations(findings: list[dict[str, str]]) -> list[str]:
    codes = {item["code"] for item in findings}
    recommendations: list[str] = []
    if "permission_bypass" in codes or "full_approval_mode" in codes:
        recommendations.append(
            "Use `--approval-mode safe` or set `policies.permission_mode: ask` for routine work."
        )
    if "shell_exec_enabled" in codes:
        recommendations.append(
            "Keep `shell_exec.allowlist` narrow and inspect saved approvals with `sb gateway approvals rules`."  # noqa: E501
        )
    if "broad_web_fetch" in codes:
        recommendations.append(
            "Configure `web_fetch.allow_domains` when web access should be constrained."
        )
    if "provider_keys_from_env" in codes:
        recommendations.append(
            "Move provider keys into the OS keychain with `sb keys set KEY_NAME`."
        )
    if "stale_approval_requests" in codes:
        recommendations.append(
            "Review `sb gateway approvals requests --status pending` or expire stale requests."
        )
    if "global_allow_rules" in codes:
        recommendations.append(
            "Prefer agent/person-scoped approval rules unless the global rule is intentional."
        )
    if "mcp_stdio_not_allowlisted" in codes:
        recommendations.append(
            "Add reviewed stdio MCP commands to `control_plane.mcp_stdio_allowed_commands` or disable the server."  # noqa: E501
        )
    if "mcp_consent_missing" in codes:
        recommendations.append(
            "Set explicit MCP `client_consent` values for enabled servers that require consent."
        )
    if "approval_ledger_unavailable" in codes or "governed_action_ledger_unavailable" in codes:
        recommendations.append(
            "Set `SB_STATE_DIR` to a readable state directory when you need ledger counts in the audit."  # noqa: E501
        )
    if "pending_memory_in_context" in codes:
        recommendations.append(
            "Disable `memory.include_pending_in_context` unless unapproved memory should be visible to prompts."  # noqa: E501
        )
    if not recommendations:
        recommendations.append("No immediate trust hardening actions were detected by this audit.")
    return recommendations


def _posture(findings: list[dict[str, str]]) -> str:
    severities = {item["severity"] for item in findings}
    if "risk" in severities:
        return "attention_required"
    if "warn" in severities:
        return "guarded_with_warnings"
    return "guarded"


def _mode_aliases() -> list[dict[str, Any]]:
    return [
        {
            "approval_mode": ApprovalMode.READ_ONLY.value,
            "permission_mode": PermissionMode.PLAN.value,
            "summary": "Read-only planning posture; write-capable actions are blocked.",
        },
        {
            "approval_mode": ApprovalMode.SAFE.value,
            "permission_mode": PermissionMode.ASK.value,
            "summary": "Default trust posture; write-capable actions require explicit confirmation or approval.",  # noqa: E501
        },
        {
            "approval_mode": ApprovalMode.FULL.value,
            "permission_mode": PermissionMode.AUTO_EDIT.value,
            "summary": "Autonomous local-write posture; dangerous commands remain blocked by command safety.",  # noqa: E501
        },
    ]


def _action_class_explanations(permission_mode: PermissionMode) -> list[dict[str, str]]:
    default_by_mode = {
        PermissionMode.PLAN: {
            "read_only": "allowed when allowlisted",
            "local_write": "blocked",
            "external_side_effect": "blocked unless surfaced as a read-only inspection",
            "sensitive_destructive": "blocked",
        },
        PermissionMode.ASK: {
            "read_only": "allowed when allowlisted",
            "local_write": "requires confirmation",
            "external_side_effect": "requires connector/tool policy and confirmation or approval",
            "sensitive_destructive": "requires explicit approval and may still be denied",
        },
        PermissionMode.AUTO_EDIT: {
            "read_only": "allowed when allowlisted",
            "local_write": "allowed",
            "external_side_effect": "depends on connector/tool policy",
            "sensitive_destructive": "requires approval or command-safety clearance",
        },
        PermissionMode.BYPASS: {
            "read_only": "allowed when allowlisted",
            "local_write": "allowed by bypass after hard safety checks",
            "external_side_effect": "allowed by bypass after hard safety checks",
            "sensitive_destructive": "dangerous shell commands remain blocked",
        },
        PermissionMode.AUTO: {
            "read_only": "allowed when allowlisted",
            "local_write": "allowed",
            "external_side_effect": "requires confirmation",
            "sensitive_destructive": "requires approval or command-safety clearance",
        },
    }
    rules = default_by_mode.get(permission_mode, default_by_mode[PermissionMode.ASK])
    descriptions = {
        "read_only": "Retrieval, inspection, local status, diagnostics.",
        "local_write": "Local file, database, memory, task, draft, or artifact mutation.",
        "external_side_effect": "Network calls, remote connectors, MCP tools, provider-backed write paths.",  # noqa: E501
        "sensitive_destructive": "Delete, remove, force, archive, credential, or irreversible operations.",  # noqa: E501
    }
    return [
        {
            "class": key,
            "description": descriptions[key],
            "effective_default": value,
        }
        for key, value in rules.items()
    ]
