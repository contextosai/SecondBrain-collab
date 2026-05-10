"""Tests for workflow tools."""

from __future__ import annotations

from pathlib import Path

from brain.workflows.executor import SandboxedExecutor
from brain.workflows.scheduler import Scheduler


class TestSandboxedExecutor:
    def test_execute_simple_command(self):
        executor = SandboxedExecutor()
        result = executor.execute("echo hello")
        assert result.returncode == 0
        assert "hello" in result.stdout
        assert not result.denied

    def test_deny_rm_rf(self):
        executor = SandboxedExecutor()
        result = executor.execute("rm -rf /")
        assert result.denied
        assert "Blocked" in result.deny_reason

    def test_deny_drop_table(self):
        executor = SandboxedExecutor()
        result = executor.execute("sqlite3 db.sqlite 'drop table users'")
        assert result.denied

    def test_deny_shutdown(self):
        executor = SandboxedExecutor()
        result = executor.execute("shutdown -h now")
        assert result.denied

    def test_timeout(self):
        executor = SandboxedExecutor(timeout_s=1)
        result = executor.execute("sleep 10")
        assert result.timed_out
        assert result.returncode == -1

    def test_working_directory(self, tmp_path):
        executor = SandboxedExecutor(allowed_cwd=tmp_path)
        result = executor.execute("pwd", cwd=tmp_path)
        assert result.returncode == 0
        assert str(tmp_path) in result.stdout

    def test_invalid_working_directory(self):
        executor = SandboxedExecutor()
        result = executor.execute("ls", cwd=Path("/nonexistent/path"))
        assert result.returncode == -1

    def test_check_command(self):
        executor = SandboxedExecutor()
        assert executor.check_command("ls -la") is None
        assert executor.check_command("rm -rf /") is not None
        assert executor.check_command("echo hello") is None

    def test_extra_denied(self):
        executor = SandboxedExecutor(extra_denied=["curl"])
        result = executor.execute("curl http://example.com")
        assert result.denied

    def test_to_dict(self):
        executor = SandboxedExecutor()
        result = executor.execute("echo test")
        d = result.to_dict()
        assert "command" in d
        assert "returncode" in d
        assert "stdout" in d


class TestScheduler:
    def test_parse_relative_date_does_not_open_write_queue(self, tmp_path, monkeypatch):
        opened = False

        def fail_get_write_queue(_db_path):  # noqa: ANN001
            nonlocal opened
            opened = True
            raise AssertionError("parse-only scheduler path should not open write queue")

        monkeypatch.setattr("brain.workflows.scheduler.get_write_queue", fail_get_write_queue)
        scheduler = Scheduler(tmp_path / "test.db")
        assert scheduler.parse_relative_date("+1m").count("T") == 1
        assert opened is False

    def test_parse_relative_date_days(self, tmp_path):
        scheduler = Scheduler(tmp_path / "test.db")
        result = scheduler.parse_relative_date("+3d")
        # Should return ISO date string
        assert "T" in result  # ISO format contains T

    def test_parse_relative_date_weeks(self, tmp_path):
        scheduler = Scheduler(tmp_path / "test.db")
        result = scheduler.parse_relative_date("+1w")
        assert "T" in result

    def test_parse_relative_date_iso_passthrough(self, tmp_path):
        scheduler = Scheduler(tmp_path / "test.db")
        result = scheduler.parse_relative_date("2025-12-31")
        assert result == "2025-12-31"

    def test_parse_relative_date_hours(self, tmp_path):
        scheduler = Scheduler(tmp_path / "test.db")
        result = scheduler.parse_relative_date("+2h")
        assert "T" in result
