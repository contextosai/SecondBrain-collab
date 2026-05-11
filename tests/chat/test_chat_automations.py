"""Focused chat integration and automation command tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from brain.cli import app

from .helpers import initialized_settings, runner, runtime_db_path

pytestmark = pytest.mark.integration


def _payload(stdout: str) -> dict[str, object]:
    data = json.loads(stdout.strip())
    assert isinstance(data, dict)
    return data


def _write_inbox_note(test_env, filename: str, body: str) -> Path:
    inbox = test_env["vault"] / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    note = inbox / filename
    note.write_text(body, encoding="utf-8")
    return note


def _add_inbox_integration(name: str, path: str) -> None:
    result = runner.invoke(app, ["integrations", "add-inbox", name, "--path", path, "--json"])
    assert result.exit_code == 0


def test_chat_integration_and_automation_status_slash_commands(test_env):
    _write_inbox_note(test_env, "chat_integration_note.md", "# Note\nChat integration command test")
    _add_inbox_integration("inbox_chat_cmd", "01_inbox")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_1"],
        input=(
            "/integrations --status active\n"
            "/integration-sync inbox_chat_cmd --dry-run\n"
            "/automation-status\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Integrations" in result.stdout
    assert "inbox_chat_cmd" in result.stdout
    assert "Integration sync dry_run:" in result.stdout
    assert "Automation Status" in result.stdout

    with sqlite3.connect(runtime_db_path()) as conn:
        row = conn.execute(
            """
            SELECT metadata_json
            FROM events
            WHERE event_type = 'integrations.sync'
              AND session_id = (
                SELECT integration_id
                FROM integrations
                WHERE name = 'inbox_chat_cmd'
                LIMIT 1
              )
            ORDER BY ts DESC
            LIMIT 1
            """
        ).fetchone()
    assert row is not None
    metadata = json.loads(str(row[0] or "{}"))
    assert metadata.get("source") == "IntegrationService.sync_with_context"
    assert metadata.get("actor") == "agent"


def test_chat_integration_sync_all_and_automation_runs_slash_commands(test_env):
    _write_inbox_note(test_env, "chat_sync_all_note.md", "# Note\nchat sync-all command test")
    _add_inbox_integration("inbox_chat_sync_all", "01_inbox")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_2"],
        input=(
            "/integration-sync-all --due-only --dry-run\n"
            "/automation-runs inbox_chat_sync_all --limit 5\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Integration sync-all completed:" in result.stdout
    assert "Automation Runs: inbox_chat_sync_all" in result.stdout


def test_chat_integration_test_slash_command(test_env):
    _write_inbox_note(
        test_env,
        "chat_integration_test_note.md",
        "# Note\nChat integration test command",
    )
    _add_inbox_integration("inbox_chat_test", "01_inbox")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_test_1"],
        input="/integration-test inbox_chat_test\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Integration test passed:" in result.stdout
    assert "Sync probe passed:" in result.stdout


def test_chat_integration_test_all_slash_command(test_env):
    _write_inbox_note(
        test_env,
        "chat_integration_test_all_note.md",
        "# Note\nChat integration test all command",
    )
    _add_inbox_integration("inbox_chat_test_all_ok", "01_inbox")
    _add_inbox_integration("inbox_chat_test_all_fail", "01_inbox/missing")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_test_2"],
        input="/integration-test --all --skip-sync\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Integration test-all completed:" in result.stdout
    assert "issues=" in result.stdout
    assert "reported issues:" in result.stdout


def test_chat_integration_test_allowed_in_plan_mode(test_env):
    _write_inbox_note(
        test_env,
        "chat_integration_plan_note.md",
        "# Note\nChat integration test plan mode",
    )
    _add_inbox_integration("inbox_chat_test_plan", "01_inbox")

    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "integration_plan_allow_1",
        ],
        input="/integration-test inbox_chat_test_plan --skip-sync\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Integration test" in result.stdout


def test_chat_automations_test_all_umbrella_command(test_env):
    _write_inbox_note(
        test_env,
        "chat_automations_test_all_note.md",
        "# Note\nChat automations test all command",
    )
    _add_inbox_integration("inbox_chat_auto_test_all", "01_inbox")

    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "integration_plan_allow_2",
        ],
        input="/automations test --all --skip-sync\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Integration test-all completed:" in result.stdout


def test_chat_automation_failures_slash_command(test_env):
    _ = test_env
    _add_inbox_integration("inbox_chat_fail", "01_inbox/missing")

    failed_sync = runner.invoke(
        app, ["integrations", "sync", "inbox_chat_fail", "--dry-run", "--json"]
    )
    assert failed_sync.exit_code == 1

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_3"],
        input="/automation-failures --limit 10\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Automation Failures" in result.stdout
    assert "inbox_chat_fail" in result.stdout


def test_chat_automation_remove_and_cleanup_slash_commands(test_env):
    _write_inbox_note(
        test_env,
        "chat_automation_cleanup_note.md",
        "# Note\nChat automation cleanup command test",
    )
    _add_inbox_integration("inbox_chat_cleanup", "01_inbox")
    sync = runner.invoke(app, ["integrations", "sync", "inbox_chat_cleanup", "--dry-run", "--json"])
    assert sync.exit_code == 0
    sync_payload = _payload(sync.stdout)
    run_id = str(sync_payload.get("run_id", ""))
    assert run_id

    with sqlite3.connect(runtime_db_path()) as conn:
        conn.execute(
            """
            UPDATE integration_runs
            SET started_at = ?, ended_at = ?
            WHERE run_id = ?
            """,
            ("2000-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00", run_id),
        )
        conn.commit()

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_4"],
        input=(
            "/automation-cleanup --older-than-days 30 --dry-run\n"
            "/automation-remove inbox_chat_cleanup --delete-runs --yes\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Cleanup preview:" in result.stdout
    assert "Automation removed:" in result.stdout


def test_chat_automation_remove_all_dry_run(test_env):
    _write_inbox_note(
        test_env,
        "chat_automation_remove_all_note.md",
        "# Note\nChat automation remove all dry-run test",
    )
    _add_inbox_integration("inbox_chat_remove_all_1", "01_inbox")
    _add_inbox_integration("inbox_chat_remove_all_2", "01_inbox")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_8"],
        input="/automation-remove --all --dry-run\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Removal preview:" in result.stdout


def test_chat_automation_pause_resume_slash_commands(test_env):
    _write_inbox_note(
        test_env,
        "chat_automation_pause_note.md",
        "# Note\nChat automation pause command test",
    )
    _add_inbox_integration("inbox_chat_pause", "01_inbox")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_5"],
        input=(
            "/automation-pause inbox_chat_pause --yes\n"
            "/automation-resume inbox_chat_pause --yes\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Automation paused:" in result.stdout
    assert "Automation resumed:" in result.stdout


def test_chat_automation_pause_resume_all_dry_run_and_apply(test_env):
    _write_inbox_note(
        test_env,
        "chat_automation_pause_all_note.md",
        "# Note\nChat automation pause all command test",
    )
    _add_inbox_integration("inbox_chat_pause_all_1", "01_inbox")
    _add_inbox_integration("inbox_chat_pause_all_2", "01_inbox")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_9"],
        input=(
            "/automation-pause --all --dry-run\n"
            "/automation-pause --all --status active --yes\n"
            "/automation-resume --all --dry-run\n"
            "/automation-resume --all --status paused --yes\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Pause preview:" in result.stdout
    assert "Bulk pause completed:" in result.stdout
    assert "Resume preview:" in result.stdout
    assert "Bulk resume completed:" in result.stdout


def test_chat_automations_umbrella_command_dispatch(test_env):
    _write_inbox_note(
        test_env,
        "chat_automations_umbrella_note.md",
        "# Note\nChat automations umbrella command test",
    )
    _add_inbox_integration("inbox_chat_auto_umbrella", "01_inbox")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_6"],
        input=(
            "/automations list --status active\n"
            "/automations test inbox_chat_auto_umbrella --skip-sync\n"
            "/automations run inbox_chat_auto_umbrella --dry-run\n"
            "/automations pause inbox_chat_auto_umbrella --yes\n"
            "/automations resume inbox_chat_auto_umbrella --yes\n"
            "/automations doctor --max-stale-24h 2 --max-failing 0\n"
            "/automations health\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Integrations" in result.stdout
    assert "Integration test passed:" in result.stdout
    assert "Integration sync dry_run:" in result.stdout
    assert "Automation paused:" in result.stdout
    assert "Automation resumed:" in result.stdout
    assert "Automation doctor:" in result.stdout
    assert "Automation Status" in result.stdout


def test_chat_automations_umbrella_cleanup_blocked_in_plan_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "integration_plan_block_4",
        ],
        input="/automations cleanup --older-than-days 30 --yes\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Plan mode blocks mutating commands like /automation-cleanup." in result.stdout


def test_chat_workflow_automations_command_dispatch(test_env):
    _ = test_env
    from brain.workflows.automations import WorkflowAutomationStore

    settings = initialized_settings()
    store = WorkflowAutomationStore(settings.paths.state_dir)
    record, _plain = store.create(
        name="Chat Workflow Review",
        prompt="Review open loops and materialize a task",
        schedule="interval:60",
        status="active",
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "workflow_automation_cmds_1"],
        input=(
            "/workflow-automations list --json\n"
            f"/workflow-automations show {record.automation_id} --json\n"
            f"/workflow-automations run {record.automation_id} --dry-run --json\n"
            f"/workflow-automations pause {record.automation_id} --yes --json\n"
            f"/workflow-automations resume {record.automation_id} --yes --json\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert '"name": "Chat Workflow Review"' in result.stdout
    assert '"task_preview"' in result.stdout
    assert '"status": "paused"' in result.stdout
    assert '"status": "active"' in result.stdout


def test_chat_workflow_automations_mutations_blocked_in_plan_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "workflow_automation_plan_block_1",
        ],
        input=(
            '/workflow-automations create "Plan Blocked" --prompt "Review open loops" --schedule "interval:60" --yes\n'  # noqa: E501
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Plan mode blocks mutating commands like /workflow-automations create." in result.stdout


def test_chat_automation_doctor_direct_command(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_7"],
        input="/automation-doctor --max-stale-24h 2 --max-failing 0\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Automation doctor:" in result.stdout


def test_chat_automation_fix_preview_and_apply(test_env):
    _write_inbox_note(
        test_env,
        "chat_automation_fix_note.md",
        "# Note\nChat automation fix command test",
    )
    _add_inbox_integration("inbox_chat_fix", "01_inbox")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_10"],
        input="/automation-fix\n/automation-fix --apply\n/automations fix --apply\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Automation fix plan:" in result.stdout
    assert "Automation fix completed:" in result.stdout


def test_chat_automation_fix_write_sync_blocked_in_plan_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "integration_plan_block_7",
        ],
        input="/automation-fix --apply --write-sync --yes\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Plan mode blocks mutating commands like /automation-fix." in result.stdout


def test_chat_automation_fix_only_filter_and_validation(test_env):
    _write_inbox_note(
        test_env,
        "chat_automation_fix_only_note.md",
        "# Note\nChat automation fix only filter test",
    )
    _add_inbox_integration("inbox_chat_fix_only", "01_inbox/missing")

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_11"],
        input="/automation-fix --only failing\n/automations fix --only stale\n/automation-fix --only invalid\n/exit\n",  # noqa: E501
    )
    assert result.exit_code == 0
    assert "Automation fix plan:" in result.stdout
    assert "Filter:" in result.stdout
    assert "--only must be one of: failing, stale" in result.stdout


def test_chat_automation_fix_execution_controls(test_env):
    _write_inbox_note(
        test_env,
        "chat_automation_fix_controls_note.md",
        "# Note\nChat automation fix controls test",
    )
    _add_inbox_integration("inbox_chat_fix_controls", "01_inbox/missing")
    failed_sync = runner.invoke(
        app,
        ["integrations", "sync", "inbox_chat_fix_controls", "--dry-run", "--json"],
    )
    assert failed_sync.exit_code == 1

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_12"],
        input=(
            "/automation-fix --only failing --apply --max-actions 1 --retries 1\n"
            "/automation-fix --only failing --apply --stop-on-error\n"
            "/automation-fix --max-actions 0\n"
            "/automation-fix --retries -1\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Automation fix completed:" in result.stdout
    assert "Action budget reached before processing all planned actions." in result.stdout
    assert "Execution stopped after first error (--stop-on-error)." in result.stdout
    assert "--max-actions must be >= 1" in result.stdout
    assert "--retries must be >= 0" in result.stdout


def test_chat_automation_fixes_history_command(test_env):
    _write_inbox_note(
        test_env,
        "chat_automation_fixes_history_note.md",
        "# Note\nChat automation fixes history test",
    )
    _add_inbox_integration("inbox_chat_fixes_history", "01_inbox/missing")
    failed_sync = runner.invoke(
        app,
        ["integrations", "sync", "inbox_chat_fixes_history", "--dry-run", "--json"],
    )
    assert failed_sync.exit_code == 1

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "integration_cmds_13"],
        input="/automation-fix --apply --only failing --max-actions 1\n/automation-fixes --limit 10\n/automations fixes --limit 10\n/exit\n",  # noqa: E501
    )
    assert result.exit_code == 0
    assert "Automation fix completed:" in result.stdout
    assert "Automation Fix History" in result.stdout


def test_chat_automation_remove_and_cleanup_blocked_in_plan_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "integration_plan_block_3",
        ],
        input=(
            "/automation-pause inbox_chat_cleanup --yes\n"
            "/automation-resume inbox_chat_cleanup --yes\n"
            "/automation-remove inbox_chat_cleanup --delete-runs --yes\n"
            "/automation-cleanup --older-than-days 30 --yes\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Plan mode blocks mutating commands like /automation-pause." in result.stdout
    assert "Plan mode blocks mutating commands like /automation-resume." in result.stdout
    assert "Plan mode blocks mutating commands like /automation-remove." in result.stdout
    assert "Plan mode blocks mutating commands like /automation-cleanup." in result.stdout


def test_chat_automation_pause_resume_all_dry_run_allowed_in_plan_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "integration_plan_block_6",
        ],
        input="/automation-pause --all --dry-run\n/automation-resume --all --dry-run\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Pause preview:" in result.stdout
    assert "Resume preview:" in result.stdout


def test_chat_automation_remove_all_dry_run_allowed_in_plan_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "integration_plan_block_5",
        ],
        input="/automation-remove --all --dry-run\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Removal preview:" in result.stdout


def test_chat_integration_sync_blocked_in_plan_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "integration_plan_block_1",
        ],
        input="/integration-sync inbox_chat_cmd --yes\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Plan mode blocks mutating commands like /integration-sync." in result.stdout


def test_chat_integration_sync_all_blocked_in_plan_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "integration_plan_block_2",
        ],
        input="/integration-sync-all --yes\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Plan mode blocks mutating commands like /integration-sync-all." in result.stdout
