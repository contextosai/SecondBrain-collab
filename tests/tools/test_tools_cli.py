"""CLI tests for tool visibility command."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _load_json(stdout: str) -> dict:
    return json.loads(stdout.strip())


def test_tools_command_json_plan_mode_blocks_write_tool(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["tools", "--permission-mode", "plan", "--web", "off", "--json"],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["permission_mode"] == "plan"
    ingest = next((t for t in payload["tools"] if t["name"] == "ingest_path"), None)
    assert ingest is not None
    assert ingest["status"] == "blocked"
    assert ingest["contract_fingerprint"].startswith("sha256:")
    assert ingest["registered_contract_fingerprint"].startswith("sha256:")
    assert ingest["contract_status"] == "matched"
    assert ingest["contract_mismatch"] is False


def test_runtime_guard_tools_json_reports_unapproved_contracts(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "runtime-guard",
            "tools",
            "--surface",
            "runtime",
            "--permission-mode",
            "ask",
            "--web",
            "off",
            "--json",
        ],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["surfaces"] == ["runtime"]
    assert payload["counts"]["new"] > 0
    tool_rows = {row["tool_name"]: row for row in payload["contracts"]}
    assert tool_rows["local_search"]["status"] == "new"
    assert tool_rows["local_search"]["current_contract_fingerprint"].startswith("sha256:")


def test_runtime_guard_snapshot_then_mismatches_is_clean(test_env):
    _ = test_env
    snapshot_result = runner.invoke(
        app,
        [
            "runtime-guard",
            "snapshot",
            "--surface",
            "runtime",
            "--permission-mode",
            "ask",
            "--web",
            "off",
            "--approved-by",
            "pytest",
            "--reason",
            "integration test",
            "--json",
        ],
    )
    assert snapshot_result.exit_code == 0
    snapshot_payload = _load_json(snapshot_result.stdout)
    assert snapshot_payload["approved_count"] > 0

    mismatch_result = runner.invoke(
        app,
        [
            "runtime-guard",
            "mismatches",
            "--surface",
            "runtime",
            "--permission-mode",
            "ask",
            "--web",
            "off",
            "--json",
        ],
    )
    assert mismatch_result.exit_code == 0
    mismatch_payload = _load_json(mismatch_result.stdout)
    assert mismatch_payload["counts"] == {
        "matched": 0,
        "new": 0,
        "mismatch": 0,
        "missing": 0,
    }
    assert mismatch_payload["contracts"] == []


def test_tools_command_json_ask_mode_marks_write_tool_confirm(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["tools", "--permission-mode", "ask", "--web", "auto", "--json"],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    ingest = next((t for t in payload["tools"] if t["name"] == "ingest_path"), None)
    assert ingest is not None
    assert ingest["status"] == "confirm"


def test_tools_command_json_web_off_disables_web_search(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["tools", "--permission-mode", "auto_edit", "--web", "off", "--json"],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    web_tool = next((t for t in payload["tools"] if t["name"] == "web_search"), None)
    assert web_tool is not None
    assert web_tool["status"] == "disabled"


def test_tools_command_json_includes_memory_tools_with_expected_modes(test_env):
    _ = test_env
    ask_result = runner.invoke(
        app,
        ["tools", "--permission-mode", "ask", "--web", "off", "--json"],
    )
    assert ask_result.exit_code == 0
    ask_payload = _load_json(ask_result.stdout)
    tool_rows = {row["name"]: row for row in ask_payload["tools"]}
    assert tool_rows["memory_recall"]["status"] == "enabled"
    assert tool_rows["memory_store"]["status"] == "confirm"
    assert tool_rows["memory_update"]["status"] == "confirm"

    plan_result = runner.invoke(
        app,
        ["tools", "--permission-mode", "plan", "--web", "off", "--json"],
    )
    assert plan_result.exit_code == 0
    plan_payload = _load_json(plan_result.stdout)
    plan_rows = {row["name"]: row for row in plan_payload["tools"]}
    assert plan_rows["memory_store"]["status"] == "blocked"
    assert plan_rows["memory_update"]["status"] == "blocked"


def test_tools_command_can_filter_tool_sets(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["tools", "--tool-set", "code", "--permission-mode", "ask", "--json"],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["enabled_tool_sets"] == ["code"]
    tool_names = {t["name"] for t in payload["tools"]}
    assert "read_file" in tool_names
    assert "codebase_status" in tool_names
    assert "codebase_search" in tool_names
    assert "create_project" not in tool_names

    tool_rows = {row["name"]: row for row in payload["tools"]}
    assert tool_rows["codebase_index"]["status"] == "confirm"
    assert tool_rows["codebase_promote"]["status"] == "confirm"


def test_tools_command_can_filter_checklist_tool_set(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["tools", "--tool-set", "checklist", "--permission-mode", "ask", "--json"],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["enabled_tool_sets"] == ["checklist"]
    tool_rows = {row["name"]: row for row in payload["tools"]}
    assert tool_rows["checklist_read"]["status"] == "enabled"
    assert tool_rows["checklist_update"]["status"] == "confirm"
    assert "read_file" not in tool_rows


def test_tools_command_can_filter_workspace_tool_set(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["tools", "--tool-set", "workspace", "--permission-mode", "ask", "--json"],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["enabled_tool_sets"] == ["workspace"]
    tool_rows = {row["name"]: row for row in payload["tools"]}
    assert tool_rows["workspace_read"]["status"] == "enabled"
    assert tool_rows["workspace_list"]["status"] == "enabled"
    assert tool_rows["workspace_search"]["status"] == "enabled"
    assert tool_rows["workspace_write"]["status"] == "confirm"
    assert tool_rows["workspace_edit"]["status"] == "confirm"
    assert "read_file" not in tool_rows


def test_tools_command_can_filter_workers_tool_set(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["tools", "--tool-set", "workers", "--permission-mode", "ask", "--json"],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["enabled_tool_sets"] == ["workers"]
    tool_rows = {row["name"]: row for row in payload["tools"]}
    assert tool_rows["worker_check"]["status"] == "enabled"
    assert tool_rows["worker_list"]["status"] == "enabled"
    assert tool_rows["worker_start"]["status"] == "confirm"
    assert tool_rows["worker_update"]["status"] == "confirm"
    assert tool_rows["worker_cancel"]["status"] == "confirm"
    assert "read_file" not in tool_rows


def test_tools_command_json_includes_capability_metadata(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["tools", "--permission-mode", "ask", "--web", "off", "--json"],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)

    tool_rows = {row["name"]: row for row in payload["tools"]}
    local_search = tool_rows["local_search"]["capability"]
    run_tests = tool_rows["run_tests"]["capability"]
    calendar = tool_rows["calendar_list_events"]["capability"]
    people_search = tool_rows["people_search"]["capability"]

    assert local_search["capability_class"] == "observe"
    assert local_search["transport"] == "native"
    assert local_search["locality"] == "local_first"
    assert run_tests["capability_class"] == "verify"
    assert run_tests["transport"] == "toolset"
    assert calendar["risk_level"] == "read_sensitive"
    assert people_search["capability_class"] == "recall"
    assert people_search["transport"] == "toolset"


def test_tools_command_rejects_unknown_tool_set(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["tools", "--tool-set", "unknown_set", "--json"],
    )
    assert result.exit_code == 1
    assert "Unknown tool set" in result.stdout


def test_tool_sets_command_json_lists_available_and_profiles(test_env):
    _ = test_env
    result = runner.invoke(app, ["tool-sets", "--json"])
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert "available_tool_sets" in payload
    assert "code" in payload["available_tool_sets"]
    assert "people" in payload["available_tool_sets"]
    assert "travel" in payload["available_tool_sets"]
    assert payload["default_profile"] in payload["profile_tool_sets"]
    assert "people" in payload["profile_tool_sets"][payload["default_profile"]]
