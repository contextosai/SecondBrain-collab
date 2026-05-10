"""CLI tests for registry snapshot management commands."""

from __future__ import annotations
import pytest

import json
from typing import Any

from typer.testing import CliRunner

from brain.cli import app
from brain.config import reset_settings

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _payload(stdout: str) -> dict[str, Any]:
    data = json.loads(stdout.strip())
    assert isinstance(data, dict)
    return data


def test_registry_set_and_show_json(test_env, tmp_path) -> None:
    _ = test_env
    payload_path = tmp_path / "agent_snapshot.json"
    payload_path.write_text(
        json.dumps(
            {
                "default_profile": "snapshot_cli",
                "profiles": {
                    "snapshot_cli": {
                        "description": "CLI profile",
                        "think_level": "medium",
                        "web_mode": "off",
                        "top_k": 3,
                        "max_steps": 6,
                        "timeout_s": 60,
                        "lane": "default",
                        "tool_sets": ["code", "testing"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    set_result = runner.invoke(
        app,
        [
            "registry",
            "set",
            "agent_profiles",
            "--file",
            str(payload_path),
            "--snapshot",
            "active",
            "--json",
        ],
    )
    assert set_result.exit_code == 0
    set_payload = _payload(set_result.stdout)
    assert set_payload.get("ok") is True
    assert set_payload.get("snapshot_name") == "active"
    assert "snapshot_cli" in set_payload.get("payload", {}).get("profiles", {})

    show_result = runner.invoke(
        app,
        ["registry", "show", "agent_profiles", "--snapshot", "active", "--json"],
    )
    assert show_result.exit_code == 0
    show_payload = _payload(show_result.stdout)
    assert show_payload.get("scope") == "agent_profiles"
    assert show_payload.get("snapshot_name") == "active"
    assert show_payload.get("payload", {}).get("default_profile") == "snapshot_cli"


def test_registry_set_merge_and_promote(test_env, tmp_path) -> None:
    _ = test_env
    base = tmp_path / "base.yaml"
    base.write_text(
        """
templates:
  - template_id: tpl_canary_only
    intent: canary
    description: Canary template
""".strip(),
        encoding="utf-8",
    )
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        """
metadata:
  owner: platform
""".strip(),
        encoding="utf-8",
    )

    first = runner.invoke(
        app,
        [
            "registry",
            "set",
            "task_templates",
            "--file",
            str(base),
            "--snapshot",
            "canary",
            "--json",
        ],
    )
    assert first.exit_code == 0

    merged = runner.invoke(
        app,
        [
            "registry",
            "set",
            "task_templates",
            "--file",
            str(overlay),
            "--snapshot",
            "canary",
            "--merge",
            "--json",
        ],
    )
    assert merged.exit_code == 0
    merged_payload = _payload(merged.stdout)
    assert "templates" in merged_payload.get("payload", {})
    assert merged_payload.get("payload", {}).get("metadata", {}).get("owner") == "platform"

    promoted = runner.invoke(
        app,
        [
            "registry",
            "promote",
            "task_templates",
            "canary",
            "--to",
            "active",
            "--json",
        ],
    )
    assert promoted.exit_code == 0
    promoted_payload = _payload(promoted.stdout)
    assert promoted_payload.get("ok") is True
    assert promoted_payload.get("snapshot_name") == "active"
    assert promoted_payload.get("source") == "promoted:canary"


def test_registry_list_scope_and_task_templates_integration(test_env, tmp_path) -> None:
    _ = test_env
    payload_path = tmp_path / "task_templates.json"
    payload_path.write_text(
        json.dumps(
            {
                "templates": [
                    {
                        "template_id": "tpl_registry_cli",
                        "intent": "registry_cli",
                        "description": "Registry CLI template",
                        "proof_obligations": ["PO_REGISTRY_CLI"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    set_result = runner.invoke(
        app,
        [
            "registry",
            "set",
            "task_templates",
            "--file",
            str(payload_path),
            "--snapshot",
            "active",
            "--json",
        ],
    )
    assert set_result.exit_code == 0

    list_result = runner.invoke(
        app,
        ["registry", "list", "--scope", "task_templates", "--json"],
    )
    assert list_result.exit_code == 0
    listed = _payload(list_result.stdout)
    assert int(listed.get("count", 0)) >= 1
    assert all(
        row.get("scope") == "task_templates"
        for row in listed.get("snapshots", [])
        if isinstance(row, dict)
    )

    # Reset cached settings so layered task template loader re-reads active snapshot.
    reset_settings()
    templates_result = runner.invoke(app, ["tasks", "templates", "--json"])
    assert templates_result.exit_code == 0
    templates_payload = _payload(templates_result.stdout)
    ids = [
        str(item.get("template_id", ""))
        for item in templates_payload.get("templates", [])
        if isinstance(item, dict)
    ]
    assert "tpl_registry_cli" in ids


def test_registry_diff_json_reports_changes(test_env, tmp_path) -> None:
    _ = test_env
    base_path = tmp_path / "base.json"
    base_path.write_text(
        json.dumps(
            {
                "default_profile": "default",
                "profiles": {
                    "default": {"top_k": 5, "web_mode": "auto"},
                    "research": {"top_k": 8},
                },
            }
        ),
        encoding="utf-8",
    )
    canary_path = tmp_path / "canary.json"
    canary_path.write_text(
        json.dumps(
            {
                "default_profile": "default",
                "profiles": {
                    "default": {"top_k": 6, "web_mode": "off"},
                    "qa": {"top_k": 4},
                },
            }
        ),
        encoding="utf-8",
    )

    first = runner.invoke(
        app,
        [
            "registry",
            "set",
            "agent_profiles",
            "--file",
            str(base_path),
            "--snapshot",
            "base",
            "--json",
        ],
    )
    assert first.exit_code == 0
    second = runner.invoke(
        app,
        [
            "registry",
            "set",
            "agent_profiles",
            "--file",
            str(canary_path),
            "--snapshot",
            "canary",
            "--json",
        ],
    )
    assert second.exit_code == 0

    diff = runner.invoke(
        app,
        [
            "registry",
            "diff",
            "agent_profiles",
            "--from",
            "base",
            "--to",
            "canary",
            "--json",
        ],
    )
    assert diff.exit_code == 0
    payload = _payload(diff.stdout)
    assert payload.get("changed") is True
    assert int(payload.get("change_count", 0)) >= 1
    ops = [str(item.get("op", "")) for item in payload.get("changes", []) if isinstance(item, dict)]
    assert "replace" in ops or "add" in ops or "remove" in ops


def test_registry_diff_json_reports_no_changes(test_env, tmp_path) -> None:
    _ = test_env
    path = tmp_path / "same.json"
    path.write_text(json.dumps({"templates": [{"template_id": "tpl_same"}]}), encoding="utf-8")

    for snapshot in ("base", "active"):
        result = runner.invoke(
            app,
            [
                "registry",
                "set",
                "task_templates",
                "--file",
                str(path),
                "--snapshot",
                snapshot,
                "--json",
            ],
        )
        assert result.exit_code == 0

    diff = runner.invoke(
        app,
        [
            "registry",
            "diff",
            "task_templates",
            "--from",
            "base",
            "--to",
            "active",
            "--json",
        ],
    )
    assert diff.exit_code == 0
    payload = _payload(diff.stdout)
    assert payload.get("changed") is False
    assert payload.get("change_count") == 0
    assert payload.get("changes") == []


def test_registry_diff_errors_on_missing_snapshot(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        [
            "registry",
            "diff",
            "task_templates",
            "--from",
            "missing_a",
            "--to",
            "missing_b",
            "--json",
        ],
    )
    assert result.exit_code == 1


def test_registry_show_active_uses_layered_fallback_when_snapshot_missing(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        ["registry", "show", "agent_profiles", "--snapshot", "active", "--json"],
    )
    assert result.exit_code == 0
    payload = _payload(result.stdout)
    assert payload.get("scope") == "agent_profiles"
    assert payload.get("snapshot_name") == "active"
    assert str(payload.get("source", "")).startswith("layered-fallback")
    profiles = payload.get("payload", {}).get("profiles", {})
    assert isinstance(profiles, dict)
    assert "default" in profiles


def test_registry_list_scope_includes_virtual_active_when_db_empty(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        ["registry", "list", "--scope", "agent_profiles", "--json"],
    )
    assert result.exit_code == 0
    payload = _payload(result.stdout)
    assert int(payload.get("count", 0)) >= 1
    snapshots = payload.get("snapshots", [])
    assert isinstance(snapshots, list)
    active = next(
        (
            row
            for row in snapshots
            if isinstance(row, dict)
            and row.get("scope") == "agent_profiles"
            and row.get("snapshot_name") == "active"
        ),
        None,
    )
    assert isinstance(active, dict)
    assert str(active.get("source", "")).startswith("layered-fallback")
