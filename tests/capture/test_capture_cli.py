"""Tests for capture entrypoints and capture management CLI commands."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import reset_settings
from brain.ingest.adapters.watch_folder import write_watch_manifest
from brain.ingest.models import CaptureStatus, RawCapture, SourceType
from brain.ingest.pipeline import PipelineResult

pytestmark = [pytest.mark.integration]


runner = CliRunner()


class _RecordingEventLog:
    def __init__(self):
        self.events: list[dict] = []

    def log_event(self, **kwargs):
        self.events.append(kwargs)


def _rewrite_manifest(path, **updates):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    data.update(updates)
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return data


@pytest.fixture(autouse=True)
def _reset_settings():
    """Reset the settings singleton before and after each test."""
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    """Set up isolated state + vault dirs and reset settings."""
    state_dir = tmp_path / "state"
    vault_dir = tmp_path / "vault"
    monkeypatch.setenv("SB_CONFIG", str(tmp_path / "nonexistent_config.yaml"))
    monkeypatch.setenv("SB_STATE_DIR", str(state_dir))
    monkeypatch.setenv("SB_VAULT_DIR", str(vault_dir))
    reset_settings()
    for d in ("00_inbox", "04_meetings", "03_decisions"):
        (vault_dir / d).mkdir(parents=True, exist_ok=True)
    return tmp_path


class TestNoteCommand:
    def test_note_inline_text(self, cli_env):
        result = runner.invoke(app, ["note", "Quick test thought CLI-1", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["status"] in ("indexed", "normalized")
        assert data["capture_id"].startswith("cap_")

    def test_note_with_title(self, cli_env):
        result = runner.invoke(
            app, ["note", "Some content unique-A", "--title", "My Title", "--json"]
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["vault_path"] is not None
        assert "my-title" in data["vault_path"]

    def test_note_with_tags_and_project(self, cli_env):
        result = runner.invoke(
            app,
            [
                "note",
                "Tagged note unique-B",
                "--tag",
                "test",
                "--tag",
                "demo",
                "--project",
                "sb",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output

    def test_note_meeting_flag(self, cli_env):
        result = runner.invoke(app, ["note", "Meeting notes here unique-C", "--meeting", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "04_meetings" in (data.get("vault_path") or "")

    def test_note_from_file(self, cli_env):
        note_file = cli_env / "notes.txt"
        note_file.write_text("Content from file unique-D.")
        result = runner.invoke(app, ["note", "--file", str(note_file), "--json"])
        assert result.exit_code == 0, result.output

    def test_note_defer_queues_capture(self, cli_env):
        result = runner.invoke(app, ["note", "Deferred note unique-G", "--defer", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["status"] == "persisted"
        assert data["deferred"] is True


class TestCaptureEntryCommands:
    def test_capture_note_alias(self, cli_env):
        result = runner.invoke(app, ["capture", "note", "Quick capture alias unique-1", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["status"] in ("indexed", "normalized")
        assert data["source_type"] == "cli_text"
        assert data["user_intent"] == "note"

    def test_capture_file_command(self, cli_env):
        note_file = cli_env / "capture-source.md"
        note_file.write_text("# Capture Source\nUnique capture file", encoding="utf-8")

        result = runner.invoke(app, ["capture", "file", str(note_file), "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["status"] in ("indexed", "normalized")
        assert data["source_type"] == "file"
        assert data["source_ref"] == str(note_file.resolve())

    def test_capture_meeting_command(self, cli_env):
        result = runner.invoke(
            app,
            [
                "capture",
                "meeting",
                "--title",
                "Sprint Sync",
                "--text",
                "Alice: Ship on Friday.\nBob: I own follow-up.",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["status"] in ("indexed", "normalized")
        assert data["source_type"] == "transcript"
        assert data["user_intent"] == "meeting"
        assert data["title_hint"] == "Sprint Sync"

    def test_capture_web_command(self, cli_env):
        result = runner.invoke(
            app,
            [
                "capture",
                "web",
                "https://example.com/spec",
                "--title",
                "Spec",
                "--note",
                "Review for launch",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["status"] in ("indexed", "normalized")
        assert data["source_type"] == "url"
        assert data["source_ref"] == "https://example.com/spec"
        assert data["user_intent"] == "reference"


class TestClipCommand:
    def test_clip_success(self, cli_env):
        with patch(
            "brain.ingest.adapters.clipboard.read_clipboard", return_value="Clipped text unique-E"
        ):
            result = runner.invoke(app, ["clip", "--json"])
            assert result.exit_code == 0, result.output
            data = json.loads(result.output)
            assert data["status"] in ("indexed", "normalized")

    def test_clip_empty_clipboard(self, cli_env):
        with patch("brain.ingest.adapters.clipboard.read_clipboard", return_value=None):
            result = runner.invoke(app, ["clip", "--json"])
            assert result.exit_code != 0


class TestCaptureStatus:
    def test_status_empty(self, cli_env):
        result = runner.invoke(app, ["capture", "status", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "counts" in data
        assert "recent" in data

    def test_status_after_capture(self, cli_env):
        runner.invoke(app, ["note", "First note unique-F", "--json"])
        result = runner.invoke(app, ["capture", "status", "--json"])
        data = json.loads(result.output)
        assert len(data["recent"]) >= 1


class TestCaptureProcessing:
    def test_process_deferred_capture(self, cli_env):
        note = runner.invoke(app, ["note", "Queued note unique-H", "--defer", "--json"])
        assert note.exit_code == 0, note.output

        result = runner.invoke(app, ["capture", "process", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["processed"] == 1
        assert data["results"][0]["status"] in ("indexed", "normalized")

    def test_worker_processes_deferred_capture_once(self, cli_env):
        note = runner.invoke(app, ["note", "Queued note unique-worker", "--defer", "--json"])
        assert note.exit_code == 0, note.output

        result = runner.invoke(app, ["capture", "worker", "--once", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["cycles"] == 1
        assert data["processed"] == 1
        assert data["results"][0]["status"] in ("indexed", "normalized")

    def test_worker_once_empty_queue(self, cli_env):
        result = runner.invoke(app, ["capture", "worker", "--once", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["cycles"] == 1
        assert data["processed"] == 0
        assert data["results"] == []


class TestWatchCommand:
    def test_watch_once_queues_and_archives_file(self, cli_env):
        inbox = cli_env / "watch_inbox"
        inbox.mkdir()
        archive = cli_env / "watch_archive"
        dropped = inbox / "drop-note.md"
        dropped.write_text("# Drop Note\nUnique-I", encoding="utf-8")
        event_log = _RecordingEventLog()

        with patch("brain.cli.capture_cmd.get_event_log", return_value=event_log):
            result = runner.invoke(
                app,
                [
                    "watch",
                    str(inbox),
                    "--once",
                    "--archive-dir",
                    str(archive),
                    "--json",
                ],
            )

        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert len(data["results"]) == 1
        assert data["results"][0]["status"] == "persisted"
        assert data["results"][0]["disposition"] == "archived"
        assert data["results"][0]["archived_to"] is not None
        assert data["results"][0]["quarantined_to"] is None
        assert data["results"][0]["manifest_path"] is not None
        assert not dropped.exists()
        archived = archive.joinpath("drop-note.md")
        assert archived.exists()
        manifest = archive.joinpath("drop-note.md.sb.json")
        assert manifest.exists()
        manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
        assert manifest_data["disposition"] == "archived"
        assert manifest_data["final_path"] == str(archived.resolve())
        assert event_log.events[-1]["event_type"] == "capture.watch.archived"

    def test_watch_once_quarantines_failed_file(self, cli_env):
        inbox = cli_env / "watch_inbox_failed"
        inbox.mkdir()
        quarantine = cli_env / "watch_quarantine"
        dropped = inbox / "bad-note.md"
        dropped.write_text("# Broken\nUnique-watch-fail", encoding="utf-8")
        event_log = _RecordingEventLog()

        capture = RawCapture(
            source_type=SourceType.FILE,
            source_ref=str(dropped),
            raw_text="# Broken\nUnique-watch-fail",
        )

        failed_result = PipelineResult(
            capture_id=capture.capture_id,
            status=CaptureStatus.FAILED,
            error="simulated failure",
        )

        with (
            patch("brain.ingest.adapters.file_import.capture_from_file", return_value=capture),
            patch("brain.ingest.pipeline.process_capture", return_value=failed_result),
            patch("brain.cli.capture_cmd.get_event_log", return_value=event_log),
        ):
            result = runner.invoke(
                app,
                [
                    "watch",
                    str(inbox),
                    "--once",
                    "--process-now",
                    "--quarantine-dir",
                    str(quarantine),
                    "--json",
                ],
            )

        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert len(data["results"]) == 1
        assert data["results"][0]["status"] == "failed"
        assert data["results"][0]["disposition"] == "quarantined"
        assert data["results"][0]["archived_to"] is None
        assert data["results"][0]["quarantined_to"] is not None
        assert data["results"][0]["manifest_path"] is not None
        assert not dropped.exists()
        quarantined = quarantine.joinpath("bad-note.md")
        assert quarantined.exists()
        manifest = quarantine.joinpath("bad-note.md.sb.json")
        assert manifest.exists()
        manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
        assert manifest_data["disposition"] == "quarantined"
        assert manifest_data["error"] == "simulated failure"
        assert manifest_data["final_path"] == str(quarantined.resolve())
        assert event_log.events[-1]["event_type"] == "capture.watch.quarantined"


class TestQuarantineCommands:
    def test_quarantine_list(self, cli_env):
        quarantine = cli_env / "watch_quarantine_list"
        quarantine.mkdir()
        file_path = quarantine / "retry-note.md"
        file_path.write_text("# Retry\nList me", encoding="utf-8")
        write_watch_manifest(
            file_path,
            original_path="/tmp/original-note.md",
            disposition="quarantined",
            status="failed",
            error="broken parser",
        )

        result = runner.invoke(app, ["capture", "quarantine-list", str(quarantine), "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert len(data["items"]) == 1
        assert data["items"][0]["status"] == "failed"
        assert data["items"][0]["exists"] is True
        assert data["items"][0]["error"] == "broken parser"

    def test_quarantine_retry_success_archives_file(self, cli_env):
        quarantine = cli_env / "watch_quarantine_retry"
        quarantine.mkdir()
        archive = cli_env / "watch_retry_archive"
        file_path = quarantine / "retry-note.md"
        file_path.write_text("# Retry\nProcess me", encoding="utf-8")
        manifest = write_watch_manifest(
            file_path,
            original_path="/tmp/original-retry-note.md",
            disposition="quarantined",
            status="failed",
            error="broken parser",
            metadata={"user_intent": "note", "project": "sb", "tags": ["retry"]},
        )
        event_log = _RecordingEventLog()

        capture = RawCapture(
            source_type=SourceType.FILE,
            source_ref=str(file_path),
            raw_text="# Retry\nProcess me",
        )
        success_result = PipelineResult(
            capture_id=capture.capture_id,
            status=CaptureStatus.NORMALIZED,
            note_id="note_retry",
            vault_path="00_inbox/retry-note.md",
        )

        with (
            patch("brain.ingest.adapters.file_import.capture_from_file", return_value=capture),
            patch("brain.ingest.pipeline.process_capture", return_value=success_result),
            patch("brain.cli.capture_cmd.get_event_log", return_value=event_log),
        ):
            result = runner.invoke(
                app,
                [
                    "capture",
                    "quarantine-retry",
                    str(quarantine),
                    "--archive-dir",
                    str(archive),
                    "--json",
                ],
            )

        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["retried"] == 1
        assert data["results"][0]["status"] == "normalized"
        assert data["results"][0]["disposition"] == "archived"
        archived_file = archive / "retry-note.md"
        archived_manifest = archive / "retry-note.md.sb.json"
        assert archived_file.exists()
        assert archived_manifest.exists()
        assert not manifest.exists()
        manifest_data = json.loads(archived_manifest.read_text(encoding="utf-8"))
        assert manifest_data["status"] == "normalized"
        assert manifest_data["metadata"]["project"] == "sb"
        assert manifest_data["retry_count"] == 1
        assert event_log.events[-1]["event_type"] == "capture.watch.retry.succeeded"

    def test_quarantine_retry_failure_updates_manifest(self, cli_env):
        quarantine = cli_env / "watch_quarantine_retry_failed"
        quarantine.mkdir()
        file_path = quarantine / "retry-fail.md"
        file_path.write_text("# Retry\nStill broken", encoding="utf-8")
        manifest = write_watch_manifest(
            file_path,
            original_path="/tmp/original-retry-fail.md",
            disposition="quarantined",
            status="failed",
            error="first failure",
        )
        event_log = _RecordingEventLog()

        capture = RawCapture(
            source_type=SourceType.FILE,
            source_ref=str(file_path),
            raw_text="# Retry\nStill broken",
        )
        failed_result = PipelineResult(
            capture_id=capture.capture_id,
            status=CaptureStatus.FAILED,
            error="second failure",
        )

        with (
            patch("brain.ingest.adapters.file_import.capture_from_file", return_value=capture),
            patch("brain.ingest.pipeline.process_capture", return_value=failed_result),
            patch("brain.cli.capture_cmd.get_event_log", return_value=event_log),
        ):
            result = runner.invoke(
                app,
                [
                    "capture",
                    "quarantine-retry",
                    str(quarantine),
                    "--json",
                ],
            )

        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["results"][0]["status"] == "failed"
        assert data["results"][0]["disposition"] == "quarantined"
        assert manifest.exists()
        manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
        assert manifest_data["error"] == "second failure"
        assert manifest_data["retry_count"] == 1
        assert event_log.events[-1]["event_type"] == "capture.watch.retry.failed"

    def test_quarantine_report(self, cli_env):
        quarantine = cli_env / "watch_quarantine_report"
        quarantine.mkdir()

        failed_file = quarantine / "report-fail.md"
        failed_file.write_text("# Fail\nStill broken", encoding="utf-8")
        write_watch_manifest(
            failed_file,
            original_path="/tmp/report-fail.md",
            disposition="quarantined",
            status="failed",
            error="parse failed",
        )

        indexed_file = quarantine / "report-indexed.md"
        indexed_file.write_text("# Indexed\nRecovered", encoding="utf-8")
        write_watch_manifest(
            indexed_file,
            original_path="/tmp/report-indexed.md",
            disposition="archived",
            status="indexed",
            metadata={"project": "sb"},
            previous={"recorded_at": "2026-03-08T00:00:00+00:00", "retry_count": 1},
        )

        result = runner.invoke(app, ["capture", "quarantine-report", str(quarantine), "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["total"] == 2
        assert data["status_counts"]["failed"] == 1
        assert data["status_counts"]["indexed"] == 1
        assert data["disposition_counts"]["quarantined"] == 1
        assert data["disposition_counts"]["archived"] == 1
        assert data["retry_total"] == 2
        assert data["stale_count"] == 0
        assert data["repeated_failure_count"] == 1
        assert data["attention_count"] == 1
        assert data["top_errors"][0]["error"] == "parse failed"

    def test_quarantine_stale(self, cli_env):
        quarantine = cli_env / "watch_quarantine_stale"
        quarantine.mkdir()

        stale_file = quarantine / "stale.md"
        stale_file.write_text("# Stale\nNeeds attention", encoding="utf-8")
        stale_manifest = write_watch_manifest(
            stale_file,
            original_path="/tmp/stale.md",
            disposition="quarantined",
            status="failed",
            error="old failure",
        )
        _rewrite_manifest(
            stale_manifest,
            last_updated_at="2026-03-05T00:00:00+00:00",
            status_updated_at="2026-03-05T00:00:00+00:00",
            retry_count=0,
        )

        repeated_file = quarantine / "repeated.md"
        repeated_file.write_text("# Repeat\nStill failing", encoding="utf-8")
        repeated_manifest = write_watch_manifest(
            repeated_file,
            original_path="/tmp/repeated.md",
            disposition="quarantined",
            status="failed",
            error="same failure",
        )
        _rewrite_manifest(
            repeated_manifest,
            retry_count=3,
        )

        result = runner.invoke(
            app,
            [
                "capture",
                "quarantine-stale",
                str(quarantine),
                "--older-than-hours",
                "24",
                "--min-retries",
                "2",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert len(data["items"]) == 2
        reasons = {
            Path(item["file_path"]).name: set(item["attention_reasons"]) for item in data["items"]
        }
        assert "stale" in reasons["stale.md"]
        assert "repeated_failures" in reasons["repeated.md"]

        report = runner.invoke(app, ["capture", "quarantine-report", str(quarantine), "--json"])
        report_data = json.loads(report.output)
        assert report_data["stale_count"] == 1
        assert report_data["repeated_failure_count"] == 1
        assert report_data["attention_count"] == 2

    def test_quarantine_ack_and_unack(self, cli_env):
        quarantine = cli_env / "watch_quarantine_ack"
        quarantine.mkdir()
        file_path = quarantine / "ack-me.md"
        file_path.write_text("# Ack\nOperator review", encoding="utf-8")
        manifest = write_watch_manifest(
            file_path,
            original_path="/tmp/ack-me.md",
            disposition="quarantined",
            status="failed",
            error="needs review",
        )
        _rewrite_manifest(
            manifest,
            last_updated_at="2026-03-05T00:00:00+00:00",
            status_updated_at="2026-03-05T00:00:00+00:00",
        )
        event_log = _RecordingEventLog()

        with patch("brain.cli.capture_cmd.get_event_log", return_value=event_log):
            ack = runner.invoke(
                app,
                ["capture", "quarantine-ack", str(manifest), "--note", "investigating", "--json"],
            )
        assert ack.exit_code == 0, ack.output
        ack_data = json.loads(ack.output)
        assert ack_data["acknowledged_at"] is not None
        manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
        assert manifest_data["acknowledgment_note"] == "investigating"
        assert event_log.events[-1]["event_type"] == "capture.watch.quarantine.acknowledged"

        stale = runner.invoke(app, ["capture", "quarantine-stale", str(quarantine), "--json"])
        stale_data = json.loads(stale.output)
        assert stale_data["items"] == []

        stale_with_ack = runner.invoke(
            app,
            ["capture", "quarantine-stale", str(quarantine), "--include-acknowledged", "--json"],
        )
        stale_with_ack_data = json.loads(stale_with_ack.output)
        assert len(stale_with_ack_data["items"]) == 1
        assert stale_with_ack_data["items"][0]["acknowledgment_note"] == "investigating"

        report = runner.invoke(app, ["capture", "quarantine-report", str(quarantine), "--json"])
        report_data = json.loads(report.output)
        assert report_data["acknowledged_count"] == 1
        assert report_data["attention_count"] == 0

        with patch("brain.cli.capture_cmd.get_event_log", return_value=event_log):
            unack = runner.invoke(app, ["capture", "quarantine-unack", str(manifest), "--json"])
        assert unack.exit_code == 0, unack.output
        unack_data = json.loads(unack.output)
        assert unack_data["acknowledged_at"] is None
        manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
        assert "acknowledged_at" not in manifest_data
        assert event_log.events[-1]["event_type"] == "capture.watch.quarantine.unacknowledged"

        stale_again = runner.invoke(app, ["capture", "quarantine-stale", str(quarantine), "--json"])
        stale_again_data = json.loads(stale_again.output)
        assert len(stale_again_data["items"]) == 1
