"""Tests for background-session verification and file checkpoints."""

from __future__ import annotations

import sqlite3
import sys
import zipfile
from pathlib import Path

from brain.agent_harness import AgentRunTraceStore
from brain.background_sessions.file_checkpoints import FileCheckpointManager
from brain.background_sessions.state_checkpoints import (
    SQLiteRowTarget,
    SQLiteTableTarget,
    StateCheckpointError,
    StateCheckpointManager,
)
from brain.background_sessions.verification import VerificationRunner
from brain.tasks import TaskPlanner


def test_verification_runner_executes_supported_check_types(tmp_path: Path) -> None:
    (tmp_path / "note.txt").write_text("alpha\nrelease beta-42\n", encoding="utf-8")
    (tmp_path / "result.json").write_text('{"status": "ok", "count": 2}', encoding="utf-8")
    (tmp_path / "report.md").write_text("# Report\nReady.\n", encoding="utf-8")

    runner = VerificationRunner(default_cwd=tmp_path)
    result = runner.run_plan(
        {
            "checks": [
                {
                    "type": "command",
                    "name": "python-smoke",
                    "argv": [sys.executable, "-c", "print('verification-ok')"],
                    "stdout_contains": "verification-ok",
                },
                {
                    "type": "grep",
                    "name": "note-pattern",
                    "path": "note.txt",
                    "pattern": r"beta-\d+",
                },
                {
                    "type": "file_exists",
                    "name": "note-exists",
                    "path": "note.txt",
                    "kind": "file",
                },
                {
                    "type": "json_schema",
                    "name": "result-schema",
                    "path": "result.json",
                    "schema": {
                        "type": "object",
                        "required": ["status", "count"],
                        "properties": {
                            "status": {"const": "ok"},
                            "count": {"type": "integer"},
                        },
                        "additionalProperties": False,
                    },
                },
                {
                    "type": "artifact_validation",
                    "name": "report-artifact",
                    "path": "report.md",
                    "suffix": ".md",
                    "min_size_bytes": 8,
                },
            ]
        }
    )

    assert result.ok is True
    assert [check.status for check in result.checks] == [
        "pass",
        "pass",
        "pass",
        "pass",
        "pass",
    ]


def test_verification_runner_rejects_shell_string_commands(tmp_path: Path) -> None:
    result = VerificationRunner(default_cwd=tmp_path).run_plan(
        {"checks": [{"type": "command", "name": "unsafe", "cmd": "echo no"}]}
    )

    assert result.ok is False
    assert result.checks[0].status == "error"
    assert "argv" in result.checks[0].message
    assert "shell strings" in result.checks[0].message


def test_artifact_validation_supports_rendered_outputs(tmp_path: Path) -> None:
    (tmp_path / "screen.png").write_bytes(
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR"
        b"\x00\x00\x00\x02\x00\x00\x00\x03"
        b"\x08\x02\x00\x00\x00"
        b"\x00\x00\x00\x00"
    )
    (tmp_path / "app.css").write_text("main { display: block; }", encoding="utf-8")
    (tmp_path / "index.html").write_text(
        (
            "<!doctype html><html><head><title>Ready UI</title>"
            '<link rel="stylesheet" href="app.css"></head>'
            '<body><main id="app" class="ready">Ready</main></body></html>'
        ),
        encoding="utf-8",
    )
    with zipfile.ZipFile(tmp_path / "deck.pptx", "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types />")
        archive.writestr("ppt/presentation.xml", "<presentation />")

    result = VerificationRunner(default_cwd=tmp_path).run_plan(
        {
            "checks": [
                {
                    "type": "artifact_validation",
                    "name": "screenshot",
                    "path": "screen.png",
                    "artifact_kind": "screenshot",
                    "min_width": 2,
                    "min_height": 3,
                },
                {
                    "type": "artifact_validation",
                    "name": "html",
                    "path": "index.html",
                    "artifact_kind": "rendered_ui",
                    "suffixes": [".html", ".htm"],
                    "min_visible_text_chars": 5,
                    "required_text": "Ready",
                    "required_selectors": ["main#app.ready"],
                    "validate_local_assets": True,
                    "require_no_placeholder_markers": True,
                },
                {
                    "type": "artifact_validation",
                    "name": "deck",
                    "path": "deck.pptx",
                    "artifact_kind": "deck",
                    "suffix": ".pptx",
                },
            ]
        }
    )

    assert result.ok is True
    assert result.checks[0].details["width"] == 2
    assert result.checks[0].details["height"] == 3
    assert result.checks[1].details["visible_text_chars"] == 5
    assert result.checks[1].details["title"] == "Ready UI"
    assert result.checks[1].details["missing_local_assets"] == []
    assert result.checks[2].details["zip_member_count"] == 2


def test_artifact_validation_detects_ui_asset_and_placeholder_failures(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(
        (
            "<!doctype html><html><body>"
            '<main class="shell">TODO {{name}}</main>'
            '<img src="missing.png">'
            "</body></html>"
        ),
        encoding="utf-8",
    )

    result = VerificationRunner(default_cwd=tmp_path).run_plan(
        {
            "checks": [
                {
                    "type": "artifact_validation",
                    "name": "html",
                    "path": "index.html",
                    "artifact_kind": "rendered_ui",
                    "required_selectors": ["main#app"],
                    "validate_local_assets": True,
                    "require_no_placeholder_markers": True,
                }
            ]
        }
    )

    assert result.ok is False
    message = result.checks[0].message
    assert "required selector" in message
    assert "placeholder markers" in message
    assert "missing local assets" in message


def test_artifact_validation_reads_jpeg_dimensions(tmp_path: Path) -> None:
    (tmp_path / "photo.jpg").write_bytes(
        b"\xff\xd8"
        b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xc0\x00\x11\x08\x00\x04\x00\x03\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00"
        b"\xff\xd9"
    )

    result = VerificationRunner(default_cwd=tmp_path).run_plan(
        {
            "checks": [
                {
                    "type": "artifact_validation",
                    "name": "jpeg",
                    "path": "photo.jpg",
                    "artifact_kind": "image",
                    "expected_image_type": "jpeg",
                    "min_width": 3,
                    "min_height": 4,
                    "min_pixels": 12,
                }
            ]
        }
    )

    assert result.ok is True
    assert result.checks[0].details["detected_image_type"] == "jpeg"
    assert result.checks[0].details["width"] == 3
    assert result.checks[0].details["height"] == 4
    assert result.checks[0].details["pixel_count"] == 12


def test_task_planner_generates_verification_checks_from_step_outputs(tmp_path: Path) -> None:
    planner = TaskPlanner(tmp_path / "work.sqlite3")
    graph = planner.plan("Prepare a rendered UI screenshot artifact")
    assert graph.metadata["verification_plan"]["checks"] == []

    step = graph.steps[-1]
    step.status = "completed"
    step.output = {
        "screenshot": "artifacts/home.png",
        "artifacts": [{"path": "artifacts/report.md"}, {"path": "artifacts/index.html"}],
    }
    graph.metadata["declared_outputs"] = [
        {"path": "artifacts/slides.pptx"},
        {"path": "artifacts/run.json"},
    ]
    planner.replace_graph(graph)
    planner.update_step(graph.task_graph_id, step)

    loaded = planner.load(graph.task_graph_id)

    assert loaded is not None
    plan = loaded.metadata["verification_plan"]
    assert plan["status"] == "ready"
    assert plan["unverified_reason"] == ""
    assert [check["path"] for check in plan["checks"]] == [
        "artifacts/home.png",
        "artifacts/report.md",
        "artifacts/index.html",
        "artifacts/slides.pptx",
        "artifacts/run.json",
    ]
    assert plan["checks"][0]["artifact_kind"] == "screenshot"
    assert plan["checks"][0]["expected_image_type"] == "png"
    assert plan["checks"][1]["artifact_kind"] == "document"
    assert plan["checks"][2]["artifact_kind"] == "rendered_ui"
    assert plan["checks"][2]["min_visible_text_chars"] == 1
    assert plan["checks"][3]["artifact_kind"] == "deck"
    assert plan["checks"][4]["artifact_kind"] == "json_data"


def test_file_checkpoint_manager_diffs_and_rewinds_directory_scope(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    repo = workspace / "repo"
    repo.mkdir(parents=True)
    state_dir = tmp_path / "state"
    tracked = repo / "tracked.txt"
    deleted = repo / "deleted.txt"
    tracked.write_text("original\n", encoding="utf-8")
    deleted.write_text("keep me\n", encoding="utf-8")

    manager = FileCheckpointManager(
        state_dir,
        roots={"workspace": workspace},
        default_root=workspace,
    )
    manifest = manager.create_checkpoint(["repo"], label="before edit")

    tracked.write_text("changed\n", encoding="utf-8")
    deleted.unlink()
    added = repo / "added.txt"
    added.write_text("new file\n", encoding="utf-8")

    diff = manager.diff_against_checkpoint(manifest.checkpoint_id)
    assert diff.summary["modified"] == 1
    assert diff.summary["deleted"] == 1
    assert diff.summary["added"] == 1

    result = manager.rewind(manifest.checkpoint_id)

    assert result.ok is True
    assert tracked.read_text(encoding="utf-8") == "original\n"
    assert deleted.read_text(encoding="utf-8") == "keep me\n"
    assert not added.exists()

    durable = FileCheckpointManager(
        state_dir,
        roots={"workspace": workspace},
        default_root=workspace,
    )
    assert durable.list_checkpoints()[0].checkpoint_id == manifest.checkpoint_id
    assert durable.get_checkpoint(manifest.checkpoint_id).label == "before edit"


def test_file_checkpoint_manager_rewinds_explicit_missing_file(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state_dir = tmp_path / "state"
    missing = workspace / "created-later.txt"
    manager = FileCheckpointManager(
        state_dir,
        roots={"workspace": workspace},
        default_root=workspace,
    )
    manifest = manager.create_checkpoint([missing])

    missing.write_text("temporary\n", encoding="utf-8")
    diff = manager.diff_against_checkpoint(manifest.checkpoint_id)
    assert diff.summary["added"] == 1

    result = manager.rewind(manifest.checkpoint_id)

    assert result.ok is True
    assert not missing.exists()


def test_state_checkpoint_manager_diffs_and_rewinds_sqlite_row(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    state_dir = tmp_path / "state"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("approval_mode", '{"mode":"ask"}', "2026-05-04T00:00:00+00:00"),
        )

    manager = StateCheckpointManager(state_dir)
    manifest = manager.create_sqlite_row_checkpoint(
        [
            SQLiteRowTarget(
                db_path=str(db_path),
                table="settings",
                key={"key": "approval_mode"},
            )
        ],
        label="before setting change",
    )

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "UPDATE settings SET value_json = ?, updated_at = ? WHERE key = ?",
            ('{"mode":"auto"}', "2026-05-04T01:00:00+00:00", "approval_mode"),
        )

    diff = manager.diff_against_checkpoint(manifest.checkpoint_id)
    assert diff.summary["modified"] == 1

    result = manager.rewind(manifest.checkpoint_id)

    assert result.ok is True
    assert result.trace_id
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute(
            "SELECT value_json, updated_at FROM settings WHERE key = ?",
            ("approval_mode",),
        ).fetchone()
    assert row == ('{"mode":"ask"}', "2026-05-04T00:00:00+00:00")

    trace = AgentRunTraceStore(state_dir).get(result.trace_id)
    assert trace.events[0].event_type == "agent.state_rewind"
    assert trace.checkpoints[0].checkpoint_id == manifest.checkpoint_id


def test_state_checkpoint_manager_rewinds_sqlite_row_created_after_checkpoint(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    state_dir = tmp_path / "state"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE cursors (
                cursor_id TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            )
            """
        )

    manager = StateCheckpointManager(state_dir)
    manifest = manager.create_sqlite_row_checkpoint(
        [{"db_path": str(db_path), "table": "cursors", "key": {"cursor_id": "teams-sync"}}],
        label="before cursor write",
    )

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO cursors (cursor_id, value_json) VALUES (?, ?)",
            ("teams-sync", '{"page":2}'),
        )

    diff = manager.diff_against_checkpoint(manifest.checkpoint_id)
    assert diff.summary["added"] == 1

    result = manager.rewind(manifest.checkpoint_id)

    assert result.ok is True
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute(
            "SELECT 1 FROM cursors WHERE cursor_id = ?",
            ("teams-sync",),
        ).fetchone()
    assert row is None


def test_state_checkpoint_manager_diffs_and_rewinds_sqlite_table_by_primary_key(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    state_dir = tmp_path / "state"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE approvals (
                approval_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                payload BLOB NOT NULL
            )
            """
        )
        conn.executemany(
            "INSERT INTO approvals (approval_id, status, payload) VALUES (?, ?, ?)",
            [
                ("appr_1", "pending", b"original-1"),
                ("appr_2", "approved", b"original-2"),
            ],
        )

    manager = StateCheckpointManager(state_dir)
    manifest = manager.create_sqlite_table_checkpoint(
        [SQLiteTableTarget(db_path=str(db_path), table="approvals")],
        label="before approval mutation",
    )
    assert manifest.sqlite_tables[0].key_columns == ["approval_id"]

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "UPDATE approvals SET status = ?, payload = ? WHERE approval_id = ?",
            ("denied", b"changed", "appr_1"),
        )
        conn.execute("DELETE FROM approvals WHERE approval_id = ?", ("appr_2",))
        conn.execute(
            "INSERT INTO approvals (approval_id, status, payload) VALUES (?, ?, ?)",
            ("appr_3", "pending", b"new"),
        )

    diff = manager.diff_against_checkpoint(manifest.checkpoint_id)
    assert diff.summary["modified"] == 1
    assert diff.summary["deleted"] == 1
    assert diff.summary["added"] == 1
    assert diff.sqlite_tables[0].status == "modified"

    result = manager.rewind(manifest.checkpoint_id)

    assert result.ok is True
    assert result.restored_tables == [
        {
            "db_path": str(db_path),
            "table": "approvals",
            "key_columns": ["approval_id"],
            "restored_rows": 2,
            "deleted_rows": 1,
        }
    ]
    with sqlite3.connect(str(db_path)) as conn:
        rows = conn.execute(
            "SELECT approval_id, status, payload FROM approvals ORDER BY approval_id"
        ).fetchall()
    assert rows == [
        ("appr_1", "pending", b"original-1"),
        ("appr_2", "approved", b"original-2"),
    ]


def test_state_checkpoint_manager_rewinds_sqlite_table_by_supplied_key_columns(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    state_dir = tmp_path / "state"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE connector_cursors (
                connector TEXT NOT NULL,
                cursor_name TEXT NOT NULL,
                value_json TEXT NOT NULL
            )
            """
        )
        conn.executemany(
            "INSERT INTO connector_cursors (connector, cursor_name, value_json) VALUES (?, ?, ?)",
            [
                ("teams", "messages", '{"page":1}'),
                ("calendar", "events", '{"syncToken":"a"}'),
            ],
        )

    manager = StateCheckpointManager(state_dir)
    manifest = manager.create_sqlite_table_checkpoint(
        [
            {
                "db_path": str(db_path),
                "table": "connector_cursors",
                "key_columns": ["connector", "cursor_name"],
            }
        ],
        label="before cursor mutation",
    )

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "UPDATE connector_cursors SET value_json = ? WHERE connector = ? AND cursor_name = ?",
            ('{"page":2}', "teams", "messages"),
        )
        conn.execute(
            "INSERT INTO connector_cursors (connector, cursor_name, value_json) VALUES (?, ?, ?)",
            ("teams", "threads", '{"page":3}'),
        )

    diff = manager.diff_against_checkpoint(manifest.checkpoint_id)
    assert diff.sqlite_tables[0].summary == {
        "added": 1,
        "modified": 1,
        "deleted": 0,
        "unchanged": 1,
    }

    result = manager.rewind(manifest.checkpoint_id)

    assert result.ok is True
    with sqlite3.connect(str(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT connector, cursor_name, value_json
            FROM connector_cursors
            ORDER BY connector, cursor_name
            """
        ).fetchall()
    assert rows == [
        ("calendar", "events", '{"syncToken":"a"}'),
        ("teams", "messages", '{"page":1}'),
    ]


def test_state_checkpoint_manager_requires_table_keys_for_sqlite_table_snapshot(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    state_dir = tmp_path / "state"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE unkeyed_events (
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO unkeyed_events (event_type, payload_json) VALUES (?, ?)",
            ("agent.started", "{}"),
        )

    manager = StateCheckpointManager(state_dir)
    try:
        manager.create_sqlite_table_checkpoint(
            [SQLiteTableTarget(db_path=str(db_path), table="unkeyed_events")]
        )
    except StateCheckpointError as exc:
        assert "primary key or supplied key_columns" in str(exc)
    else:
        raise AssertionError("Expected unkeyed SQLite table checkpoint to fail")
