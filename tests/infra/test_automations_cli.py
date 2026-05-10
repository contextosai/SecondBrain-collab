"""CLI tests for top-level automations command family."""

from __future__ import annotations
import pytest

import json
import sqlite3

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _payload(stdout: str) -> dict:
    data = json.loads(stdout.strip())
    assert isinstance(data, dict)
    return data


def test_automations_list_and_run_due_dry_run(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_list_note.md").write_text("# Note\nautomations list", encoding="utf-8")

    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_list_inbox", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0

    listed = runner.invoke(app, ["automations", "list", "--json"])
    assert listed.exit_code == 0
    list_payload = _payload(listed.stdout)
    assert int(list_payload.get("count", 0)) >= 1
    assert any(
        str(item.get("name", "")) == "auto_list_inbox"
        for item in list_payload.get("automations", [])
    )

    run_due = runner.invoke(app, ["automations", "run", "--due-only", "--dry-run", "--json"])
    assert run_due.exit_code == 0
    run_payload = _payload(run_due.stdout)
    assert int(run_payload.get("target_count", 0)) >= 1
    assert int(run_payload.get("failure_count", 0)) == 0


def test_automations_run_identifier_and_due_filter(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_due_note.md").write_text("# Note\nautomations due filter", encoding="utf-8")

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-inbox",
            "auto_due_inbox",
            "--path",
            "01_inbox",
            "--interval-seconds",
            "3600",
            "--json",
        ],
    )
    assert add.exit_code == 0

    first_sync = runner.invoke(
        app, ["integrations", "sync", "auto_due_inbox", "--dry-run", "--json"]
    )
    assert first_sync.exit_code == 0

    run_due = runner.invoke(app, ["automations", "run", "--due-only", "--dry-run", "--json"])
    assert run_due.exit_code == 0
    due_payload = _payload(run_due.stdout)
    assert int(due_payload.get("target_count", 0)) == 0

    single = runner.invoke(app, ["automations", "run", "auto_due_inbox", "--dry-run", "--json"])
    assert single.exit_code == 0
    single_payload = _payload(single.stdout)
    assert single_payload.get("status") == "dry_run"


def test_automations_runs_and_failures(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_runs_note.md").write_text("# Note\nautomations runs", encoding="utf-8")

    add_ok = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_runs_ok", "--path", "01_inbox", "--json"],
    )
    assert add_ok.exit_code == 0
    add_fail = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_runs_fail", "--path", "01_inbox/missing", "--json"],
    )
    assert add_fail.exit_code == 0

    sync_ok = runner.invoke(app, ["integrations", "sync", "auto_runs_ok", "--dry-run", "--json"])
    assert sync_ok.exit_code == 0
    sync_fail = runner.invoke(
        app, ["integrations", "sync", "auto_runs_fail", "--dry-run", "--json"]
    )
    assert sync_fail.exit_code == 1

    runs = runner.invoke(app, ["automations", "runs", "auto_runs_ok", "--json"])
    assert runs.exit_code == 0
    runs_payload = _payload(runs.stdout)
    assert int(runs_payload.get("count", 0)) >= 1

    failures = runner.invoke(app, ["automations", "failures", "--limit", "20", "--json"])
    assert failures.exit_code == 0
    failures_payload = _payload(failures.stdout)
    assert int(failures_payload.get("count", 0)) >= 1
    assert any(
        str(item.get("name", "")) == "auto_runs_fail"
        for item in failures_payload.get("failures", [])
    )


def test_automations_health_threshold_exit_nonzero(test_env) -> None:
    _ = test_env
    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_health_stale", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0

    health = runner.invoke(app, ["automations", "health", "--max-stale-24h", "0", "--json"])
    assert health.exit_code == 1
    payload = _payload(health.stdout)
    thresholds = payload.get("thresholds", {})
    assert thresholds.get("stale_breach") is True


def test_automations_test_command(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_test_note.md").write_text("# Note\nautomations test", encoding="utf-8")

    added_ok = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_test_ok", "--path", "01_inbox", "--json"],
    )
    assert added_ok.exit_code == 0

    ok_result = runner.invoke(app, ["automations", "test", "auto_test_ok", "--json"])
    assert ok_result.exit_code == 0
    ok_payload = _payload(ok_result.stdout)
    assert ok_payload.get("ok") is True

    added_fail = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_test_fail", "--path", "01_inbox/missing", "--json"],
    )
    assert added_fail.exit_code == 0

    fail_result = runner.invoke(
        app,
        ["automations", "test", "auto_test_fail", "--skip-sync", "--json"],
    )
    assert fail_result.exit_code == 1
    fail_payload = _payload(fail_result.stdout)
    assert fail_payload.get("ok") is False


def test_automations_test_all_supports_filters_and_exit_code(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_test_all_note.md").write_text("# Note\nautomations test all", encoding="utf-8")

    add_ok_1 = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_test_all_ok_1", "--path", "01_inbox", "--json"],
    )
    add_ok_2 = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_test_all_ok_2", "--path", "01_inbox", "--json"],
    )
    add_fail = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_test_all_fail", "--path", "01_inbox/missing", "--json"],
    )
    assert add_ok_1.exit_code == 0
    assert add_ok_2.exit_code == 0
    assert add_fail.exit_code == 0

    # Exclude known failing integration with status filter.
    paused_fail = runner.invoke(app, ["automations", "pause", "auto_test_all_fail", "--json"])
    assert paused_fail.exit_code == 0

    active_only = runner.invoke(
        app,
        ["automations", "test", "--all", "--status", "active", "--skip-sync", "--json"],
    )
    assert active_only.exit_code == 0
    active_payload = _payload(active_only.stdout)
    assert active_payload.get("mode") == "bulk"
    assert int(active_payload.get("target_count", 0)) >= 2
    assert int(active_payload.get("issue_count", 0)) == 0
    assert int(active_payload.get("error_count", 0)) == 0

    # Include all integrations: failing one should produce issues.
    with_failures = runner.invoke(
        app,
        ["automations", "test", "--all", "--skip-sync", "--json"],
    )
    assert with_failures.exit_code == 1
    with_failures_payload = _payload(with_failures.stdout)
    assert with_failures_payload.get("mode") == "bulk"
    assert int(with_failures_payload.get("target_count", 0)) >= 3
    assert int(with_failures_payload.get("issue_count", 0)) >= 1
    assert int(with_failures_payload.get("failure_count", 0)) >= 1


def test_automations_remove_requires_delete_runs_when_history_exists(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_remove_note.md").write_text("# Note\nautomations remove", encoding="utf-8")

    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_remove_case", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0
    sync = runner.invoke(app, ["integrations", "sync", "auto_remove_case", "--dry-run", "--json"])
    assert sync.exit_code == 0

    blocked = runner.invoke(app, ["automations", "remove", "auto_remove_case", "--json"])
    assert blocked.exit_code == 1
    assert "delete_runs=True" in blocked.stdout

    removed = runner.invoke(
        app,
        ["automations", "remove", "auto_remove_case", "--delete-runs", "--json"],
    )
    assert removed.exit_code == 0
    payload = _payload(removed.stdout)
    assert payload.get("deleted") is True
    assert int(payload.get("runs_deleted", 0)) >= 1

    listed = runner.invoke(app, ["automations", "list", "--json"])
    assert listed.exit_code == 0
    list_payload = _payload(listed.stdout)
    assert all(
        str(item.get("name", "")) != "auto_remove_case"
        for item in list_payload.get("automations", [])
    )


def test_automations_remove_all_supports_dry_run_and_yes_gate(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_remove_all_note.md").write_text(
        "# Note\nautomations remove all", encoding="utf-8"
    )

    add1 = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_remove_all_1", "--path", "01_inbox", "--json"],
    )
    add2 = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_remove_all_2", "--path", "01_inbox", "--json"],
    )
    assert add1.exit_code == 0
    assert add2.exit_code == 0

    gated = runner.invoke(app, ["automations", "remove", "--all", "--json"])
    assert gated.exit_code == 1
    assert "--yes is required with --all" in gated.stdout

    preview = runner.invoke(
        app,
        ["automations", "remove", "--all", "--dry-run", "--json"],
    )
    assert preview.exit_code == 0
    preview_payload = _payload(preview.stdout)
    assert preview_payload.get("mode") == "bulk"
    assert preview_payload.get("dry_run") is True
    assert int(preview_payload.get("target_count", 0)) >= 2

    apply = runner.invoke(
        app,
        ["automations", "remove", "--all", "--delete-runs", "--yes", "--json"],
    )
    assert apply.exit_code == 0
    apply_payload = _payload(apply.stdout)
    assert apply_payload.get("mode") == "bulk"
    assert int(apply_payload.get("removed_count", 0)) >= 2


def test_automations_cleanup_dry_run_and_apply(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_cleanup_note.md").write_text("# Note\nautomations cleanup", encoding="utf-8")

    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_cleanup_case", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0
    sync = runner.invoke(app, ["integrations", "sync", "auto_cleanup_case", "--dry-run", "--json"])
    assert sync.exit_code == 0
    run_payload = _payload(sync.stdout)
    run_id = str(run_payload.get("run_id", ""))
    assert run_id

    # Force run row old enough to match cleanup cutoff.
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        conn.execute(
            """
            UPDATE integration_runs
            SET started_at = ?, ended_at = ?
            WHERE run_id = ?
            """,
            ("2000-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00", run_id),
        )
        conn.commit()

    preview = runner.invoke(
        app,
        ["automations", "cleanup", "--older-than-days", "30", "--dry-run", "--json"],
    )
    assert preview.exit_code == 0
    preview_payload = _payload(preview.stdout)
    assert int(preview_payload.get("candidate_count", 0)) >= 1
    assert int(preview_payload.get("removed_count", 0)) == 0

    apply = runner.invoke(
        app,
        ["automations", "cleanup", "--older-than-days", "30", "--json"],
    )
    assert apply.exit_code == 0
    apply_payload = _payload(apply.stdout)
    assert int(apply_payload.get("removed_count", 0)) >= 1

    runs = runner.invoke(app, ["automations", "runs", "auto_cleanup_case", "--json"])
    assert runs.exit_code == 0
    runs_payload = _payload(runs.stdout)
    assert int(runs_payload.get("count", 0)) == 0


def test_automations_pause_resume_and_run_blocked_when_paused(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_pause_note.md").write_text("# Note\nautomations pause resume", encoding="utf-8")

    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_pause_case", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0

    paused = runner.invoke(app, ["automations", "pause", "auto_pause_case", "--json"])
    assert paused.exit_code == 0
    paused_payload = _payload(paused.stdout)
    assert paused_payload.get("status") == "paused"

    blocked = runner.invoke(app, ["automations", "run", "auto_pause_case", "--dry-run", "--json"])
    assert blocked.exit_code == 1
    assert "Integration is not active" in blocked.stdout

    resumed = runner.invoke(app, ["automations", "resume", "auto_pause_case", "--json"])
    assert resumed.exit_code == 0
    resumed_payload = _payload(resumed.stdout)
    assert resumed_payload.get("status") == "active"

    run_ok = runner.invoke(app, ["automations", "run", "auto_pause_case", "--dry-run", "--json"])
    assert run_ok.exit_code == 0
    run_payload = _payload(run_ok.stdout)
    assert run_payload.get("status") == "dry_run"


def test_automations_pause_resume_all_supports_dry_run_and_yes_gate(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_pause_all_note.md").write_text(
        "# Note\nautomations pause resume all", encoding="utf-8"
    )

    add1 = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_pause_all_1", "--path", "01_inbox", "--json"],
    )
    add2 = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_pause_all_2", "--path", "01_inbox", "--json"],
    )
    assert add1.exit_code == 0
    assert add2.exit_code == 0

    gated_pause = runner.invoke(app, ["automations", "pause", "--all", "--json"])
    assert gated_pause.exit_code == 1
    assert "--yes is required with --all" in gated_pause.stdout

    pause_preview = runner.invoke(
        app,
        ["automations", "pause", "--all", "--status", "active", "--dry-run", "--json"],
    )
    assert pause_preview.exit_code == 0
    pause_preview_payload = _payload(pause_preview.stdout)
    assert pause_preview_payload.get("mode") == "bulk"
    assert pause_preview_payload.get("dry_run") is True
    assert int(pause_preview_payload.get("target_count", 0)) >= 2
    assert int(pause_preview_payload.get("changed_count", 0)) >= 2

    pause_apply = runner.invoke(
        app,
        ["automations", "pause", "--all", "--status", "active", "--yes", "--json"],
    )
    assert pause_apply.exit_code == 0
    pause_apply_payload = _payload(pause_apply.stdout)
    assert pause_apply_payload.get("mode") == "bulk"
    assert int(pause_apply_payload.get("updated_count", 0)) >= 2

    blocked = runner.invoke(app, ["automations", "run", "auto_pause_all_1", "--dry-run", "--json"])
    assert blocked.exit_code == 1
    assert "Integration is not active" in blocked.stdout

    gated_resume = runner.invoke(
        app, ["automations", "resume", "--all", "--status", "paused", "--json"]
    )
    assert gated_resume.exit_code == 1
    assert "--yes is required with --all" in gated_resume.stdout

    resume_preview = runner.invoke(
        app,
        ["automations", "resume", "--all", "--status", "paused", "--dry-run", "--json"],
    )
    assert resume_preview.exit_code == 0
    resume_preview_payload = _payload(resume_preview.stdout)
    assert resume_preview_payload.get("mode") == "bulk"
    assert resume_preview_payload.get("dry_run") is True
    assert int(resume_preview_payload.get("target_count", 0)) >= 2
    assert int(resume_preview_payload.get("changed_count", 0)) >= 2

    resume_apply = runner.invoke(
        app,
        ["automations", "resume", "--all", "--status", "paused", "--yes", "--json"],
    )
    assert resume_apply.exit_code == 0
    resume_apply_payload = _payload(resume_apply.stdout)
    assert resume_apply_payload.get("mode") == "bulk"
    assert int(resume_apply_payload.get("updated_count", 0)) >= 2

    listed = runner.invoke(app, ["automations", "list", "--json"])
    assert listed.exit_code == 0
    list_payload = _payload(listed.stdout)
    statuses = {
        str(item.get("name", "")): str(item.get("status", ""))
        for item in list_payload.get("automations", [])
    }
    assert statuses.get("auto_pause_all_1") == "active"
    assert statuses.get("auto_pause_all_2") == "active"


def test_automations_doctor_reports_recommendations_and_exit_code(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_doctor_note.md").write_text("# Note\nautomations doctor", encoding="utf-8")

    add_ok = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_doctor_ok", "--path", "01_inbox", "--json"],
    )
    assert add_ok.exit_code == 0
    add_fail = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_doctor_fail", "--path", "01_inbox/missing", "--json"],
    )
    assert add_fail.exit_code == 0
    # Create a failed run signal.
    failed_sync = runner.invoke(
        app, ["integrations", "sync", "auto_doctor_fail", "--dry-run", "--json"]
    )
    assert failed_sync.exit_code == 1

    doctor = runner.invoke(
        app,
        ["automations", "doctor", "--max-failing", "0", "--json"],
    )
    assert doctor.exit_code == 1
    payload = _payload(doctor.stdout)
    assert payload.get("status") in {"warn", "error"}
    recommendations = payload.get("recommendations", [])
    assert any("sb automations test auto_doctor_fail --json" == str(cmd) for cmd in recommendations)

    # Relax threshold to avoid failure.
    doctor_ok = runner.invoke(
        app,
        ["automations", "doctor", "--max-failing", "5", "--json"],
    )
    assert doctor_ok.exit_code == 0


def test_automations_fix_preview_and_apply(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_fix_note.md").write_text("# Note\nautomations fix", encoding="utf-8")

    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_fix_case", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0

    preview = runner.invoke(
        app,
        ["automations", "fix", "--json"],
    )
    assert preview.exit_code == 0
    preview_payload = _payload(preview.stdout)
    assert preview_payload.get("mode") == "preview"
    plan = preview_payload.get("plan", {})
    assert int(plan.get("target_count", 0)) >= 1
    assert int(plan.get("sync_count", 0)) >= 1

    apply = runner.invoke(
        app,
        ["automations", "fix", "--apply", "--json"],
    )
    assert apply.exit_code == 0
    apply_payload = _payload(apply.stdout)
    assert apply_payload.get("mode") == "apply"
    assert int(apply_payload.get("executed_action_count", 0)) >= 1
    assert int(apply_payload.get("failure_count", 0)) == 0


def test_automations_fix_write_sync_requires_yes(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_fix_yes_note.md").write_text("# Note\nautomations fix yes", encoding="utf-8")

    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_fix_yes_case", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0

    gated = runner.invoke(
        app,
        ["automations", "fix", "--apply", "--write-sync", "--json"],
    )
    assert gated.exit_code == 1
    assert "--yes is required with --apply --write-sync." in gated.stdout


def test_automations_fix_only_filter(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_fix_only_note.md").write_text("# Note\nautomations fix only", encoding="utf-8")

    add_ok = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_fix_only_ok", "--path", "01_inbox", "--json"],
    )
    add_fail = runner.invoke(
        app,
        ["integrations", "add-inbox", "auto_fix_only_fail", "--path", "01_inbox/missing", "--json"],
    )
    assert add_ok.exit_code == 0
    assert add_fail.exit_code == 0

    # Mark ok integration with a recent successful dry-run to avoid stale flag on it.
    sync_ok = runner.invoke(
        app, ["integrations", "sync", "auto_fix_only_ok", "--dry-run", "--json"]
    )
    assert sync_ok.exit_code == 0

    failing_only = runner.invoke(
        app,
        ["automations", "fix", "--only", "failing", "--json"],
    )
    assert failing_only.exit_code == 0
    failing_payload = _payload(failing_only.stdout)
    for target in (failing_payload.get("plan", {}) or {}).get("targets", []):
        assert "failing" in list(target.get("reasons") or [])

    stale_only = runner.invoke(
        app,
        ["automations", "fix", "--only", "stale", "--json"],
    )
    assert stale_only.exit_code == 0
    stale_payload = _payload(stale_only.stdout)
    for target in (stale_payload.get("plan", {}) or {}).get("targets", []):
        assert "stale" in list(target.get("reasons") or [])

    invalid = runner.invoke(
        app,
        ["automations", "fix", "--only", "invalid", "--json"],
    )
    assert invalid.exit_code == 1
    assert "--only must be one of: failing, stale" in invalid.stdout


def test_automations_fix_execution_controls(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_fix_controls_note.md").write_text(
        "# Note\nautomations fix controls", encoding="utf-8"
    )

    add_fail = runner.invoke(
        app,
        [
            "integrations",
            "add-inbox",
            "auto_fix_controls_fail",
            "--path",
            "01_inbox/missing",
            "--json",
        ],
    )
    assert add_fail.exit_code == 0

    # Seed a failed run signal so --only failing always has a deterministic target.
    failed_sync = runner.invoke(
        app, ["integrations", "sync", "auto_fix_controls_fail", "--dry-run", "--json"]
    )
    assert failed_sync.exit_code == 1

    capped = runner.invoke(
        app,
        [
            "automations",
            "fix",
            "--only",
            "failing",
            "--apply",
            "--max-actions",
            "1",
            "--retries",
            "1",
            "--json",
        ],
    )
    assert capped.exit_code == 1
    capped_payload = _payload(capped.stdout)
    assert int(capped_payload.get("executed_action_count", 0)) == 1
    assert bool(capped_payload.get("budget_exhausted")) is True
    failures = list(capped_payload.get("failures") or [])
    assert failures
    assert int((failures[0] or {}).get("attempts", 0)) == 2

    stop_on_error = runner.invoke(
        app,
        ["automations", "fix", "--only", "failing", "--apply", "--stop-on-error", "--json"],
    )
    assert stop_on_error.exit_code == 1
    stop_payload = _payload(stop_on_error.stdout)
    assert bool(stop_payload.get("stopped_on_error")) is True
    assert int(stop_payload.get("executed_action_count", 0)) == 1


def test_automations_fixes_history_lists_events(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "auto_fixes_history_note.md").write_text("# Note\nautomations fixes", encoding="utf-8")

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-inbox",
            "auto_fixes_history_fail",
            "--path",
            "01_inbox/missing",
            "--json",
        ],
    )
    assert add.exit_code == 0
    failed_sync = runner.invoke(
        app, ["integrations", "sync", "auto_fixes_history_fail", "--dry-run", "--json"]
    )
    assert failed_sync.exit_code == 1

    fix_run = runner.invoke(
        app,
        ["automations", "fix", "--only", "failing", "--apply", "--max-actions", "1", "--json"],
    )
    assert fix_run.exit_code == 1

    history = runner.invoke(
        app,
        ["automations", "fixes", "--limit", "10", "--json"],
    )
    assert history.exit_code == 0
    payload = _payload(history.stdout)
    assert int(payload.get("count", 0)) >= 1
    first = list(payload.get("fixes") or [])[0]
    assert str(first.get("mode", "")) in {"preview", "apply"}
    assert "failure_count" in first
