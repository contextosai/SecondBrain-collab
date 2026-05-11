"""Tests for brain.superpowers — ClaudeBridge, CodexBridge, and CLI integration."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from brain.superpowers.claude_bridge import (
    _CLAUDE_KEEP_AUTH_ENV,
    BridgeResult,
    ClaudeBridge,
)
from brain.superpowers.codex_bridge import (
    _CODEX_KEEP_AUTH_ENV,
    APPROVAL_MODES,
    CodexBridge,
)

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# BridgeResult
# ---------------------------------------------------------------------------


class TestBridgeResult:
    def test_fields_accessible(self):
        r = BridgeResult(ok=True, stdout="hello", stderr="", returncode=0, context_chars=42)
        assert r.ok is True
        assert r.stdout == "hello"
        assert r.stderr == ""
        assert r.returncode == 0
        assert r.context_chars == 42
        assert r.last_message == ""
        assert r.structured_output is None
        assert r.events == []
        assert r.runtime_metadata is None

    def test_defaults(self):
        r = BridgeResult(ok=False, stdout="", stderr="err", returncode=1)
        assert r.context_chars == 0
        assert r.events == []


# ---------------------------------------------------------------------------
# ClaudeBridge — unit tests (subprocess mocked)
# ---------------------------------------------------------------------------


class TestClaudeBridgeAvailability:
    def test_available_true(self):
        with patch("shutil.which", return_value="/usr/bin/claude"):
            bridge = ClaudeBridge()
            assert bridge.available() is True

    def test_available_false(self):
        with patch("shutil.which", return_value=None):
            bridge = ClaudeBridge()
            assert bridge.available() is False

    def test_not_available_returns_error_result(self):
        with patch("shutil.which", return_value=None):
            bridge = ClaudeBridge()
            result = bridge.run("do something")
        assert result.ok is False
        assert result.returncode == 127
        assert "not found" in result.stderr.lower()

    def test_version_happy(self):
        mock_proc = MagicMock()
        mock_proc.stdout = "1.2.3\n"
        mock_proc.stderr = ""
        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", return_value=mock_proc),
        ):
            bridge = ClaudeBridge()
            assert bridge.version() == "1.2.3"

    def test_version_error_returns_empty(self):
        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", side_effect=Exception("boom")),
        ):
            bridge = ClaudeBridge()
            assert bridge.version() == ""


class TestClaudeBridgeRun:
    def _bridge(self):
        with patch("shutil.which", return_value="/usr/bin/claude"):
            return ClaudeBridge()

    def _mock_proc(self, stdout="output", returncode=0):
        p = MagicMock()
        p.stdout = stdout
        p.stderr = ""
        p.returncode = returncode
        return p

    def test_run_success(self):
        bridge = self._bridge()
        with patch(
            "subprocess.run",
            return_value=self._mock_proc('{"type":"assistant","text":"result text"}\n'),
        ):
            r = bridge.run("do task")
        assert r.ok is True
        assert r.stdout == "result text"
        assert r.context_chars == 0

    def test_run_injects_context(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task", context_preamble="some vault context")

        prompt_arg = captured["cmd"][-1]
        assert "<context>" in prompt_arg
        assert "some vault context" in prompt_arg
        assert "task" in prompt_arg
        assert "<secondbrain_claude_contract>" in prompt_arg

    def test_run_no_context_uses_structured_contract(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("bare task")

        prompt_arg = captured["cmd"][-1]
        assert "<context>" not in prompt_arg
        assert "<secondbrain_claude_contract>" in prompt_arg
        assert prompt_arg.endswith("bare task")

    def test_run_model_flag(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task", model="claude-opus-4-6")

        assert "--model" in captured["cmd"]
        assert "claude-opus-4-6" in captured["cmd"]

    def test_run_supports_workspace_flags(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run(
                "task",
                cwd="/tmp/project",
                add_dirs=["/tmp/project/tests"],
                permission_mode="auto",
            )

        assert "--permission-mode" in captured["cmd"]
        assert "auto" in captured["cmd"]
        assert captured["cmd"].count("--add-dir") == 2
        assert "--verbose" in captured["cmd"]
        assert "--output-format" in captured["cmd"]
        assert "stream-json" in captured["cmd"]
        assert "--json-schema" in captured["cmd"]
        assert "--include-hook-events" in captured["cmd"]
        assert "--no-session-persistence" in captured["cmd"]
        assert captured["kwargs"]["cwd"] == "/tmp/project"

    def test_run_strips_anthropic_auth_env_by_default(self, monkeypatch):
        bridge = self._bridge()
        captured = {}

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.invalid")

        def fake_run(cmd, **kwargs):
            captured["env"] = kwargs["env"]
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task")

        assert "ANTHROPIC_API_KEY" not in captured["env"]
        assert "ANTHROPIC_BASE_URL" not in captured["env"]
        assert captured["env"].get("PATH") == os.environ.get("PATH")

    def test_run_can_preserve_auth_env_when_opted_in(self, monkeypatch):
        bridge = self._bridge()
        captured = {}

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setenv(_CLAUDE_KEEP_AUTH_ENV, "1")

        def fake_run(cmd, **kwargs):
            captured["env"] = kwargs["env"]
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task")

        assert captured["env"]["ANTHROPIC_API_KEY"] == "test-key"

    def test_run_failure_propagated(self):
        bridge = self._bridge()
        with patch("subprocess.run", return_value=self._mock_proc(stdout="", returncode=1)):
            r = bridge.run("task")
        assert r.ok is False
        assert r.returncode == 1
        assert "exited with code 1" in r.stderr

    def test_run_failure_uses_stdout_when_stderr_empty(self):
        bridge = self._bridge()
        with patch(
            "subprocess.run", return_value=self._mock_proc(stdout="permission denied", returncode=1)
        ):
            r = bridge.run("task")
        assert r.ok is False
        assert r.stderr == "permission denied"

    def test_run_timeout(self):
        bridge = self._bridge()
        with patch(
            "subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="claude", timeout=5)
        ):
            r = bridge.run("task", timeout=5)
        assert r.ok is False
        assert "timed out" in r.stderr

    def test_run_exception(self):
        bridge = self._bridge()
        with patch("subprocess.run", side_effect=OSError("exec error")):
            r = bridge.run("task")
        assert r.ok is False
        assert "exec error" in r.stderr

    def test_context_truncated_to_max(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return self._mock_proc()

        huge = "x" * 20_000
        with patch("subprocess.run", side_effect=fake_run):
            r = bridge.run("task", context_preamble=huge)

        assert r.context_chars == 12_000  # _MAX_CONTEXT_CHARS cap

    def test_review_path_not_found(self, tmp_path):
        bridge = self._bridge()
        r = bridge.review("/nonexistent/path/xyz.py")
        assert r.ok is False
        assert "not found" in r.stderr.lower()

    def test_review_existing_path(self, tmp_path):
        bridge = self._bridge()
        f = tmp_path / "code.py"
        f.write_text("x = 1")
        with patch(
            "subprocess.run",
            return_value=self._mock_proc('{"type":"assistant","text":"looks good"}\n'),
        ):
            r = bridge.review(str(f))
        assert r.ok is True

    def test_run_parses_structured_output_and_events(self):
        bridge = self._bridge()

        structured = (
            '{"status":"success","summary":"Updated planner","write_status":"succeeded",'
            '"changed_files":["brain/agent/planner.py"],"notes":["done"]}'
        )

        with patch(
            "subprocess.run",
            return_value=self._mock_proc(
                "\n".join(
                    [
                        '{"type":"session.started"}',
                        '{"type":"assistant","message":{"content":[{"type":"text","text":'
                        + json.dumps(structured)
                        + "}]}}",
                        '{"type":"session.completed"}',
                    ]
                )
                + "\n"
            ),
        ):
            r = bridge.run("task")

        assert r.ok is True
        assert r.events == [
            {"type": "session.started"},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "text",
                            "text": structured,
                        }
                    ]
                },
            },
            {"type": "session.completed"},
        ]
        assert r.structured_output == {
            "status": "success",
            "summary": "Updated planner",
            "write_status": "succeeded",
            "changed_files": ["brain/agent/planner.py"],
            "notes": ["done"],
        }
        assert "Updated planner" in r.stdout
        assert "brain/agent/planner.py" in r.stdout

    def test_run_parses_claude_runtime_metadata_and_auth_failure(self):
        bridge = self._bridge()
        stdout = (
            "\n".join(
                [
                    json.dumps(
                        {
                            "type": "system",
                            "subtype": "init",
                            "session_id": "sess_123",
                            "tools": ["Read", "Write"],
                            "model": "claude-opus-4-7",
                            "permissionMode": "default",
                            "slash_commands": ["compact"],
                            "agents": ["general-purpose"],
                            "skills": ["debug"],
                        }
                    ),
                    json.dumps(
                        {
                            "type": "assistant",
                            "message": {
                                "content": [
                                    {"type": "text", "text": "Not logged in · Please run /login"}
                                ]
                            },
                            "error": "authentication_failed",
                        }
                    ),
                    json.dumps(
                        {
                            "type": "result",
                            "subtype": "success",
                            "is_error": True,
                            "duration_ms": 35,
                            "result": "Not logged in · Please run /login",
                            "permission_denials": [],
                            "terminal_reason": "completed",
                            "total_cost_usd": 0,
                        }
                    ),
                ]
            )
            + "\n"
        )

        with patch("subprocess.run", return_value=self._mock_proc(stdout=stdout, returncode=1)):
            r = bridge.run("task")

        assert r.ok is False
        assert r.stderr == "Not logged in · Please run /login"
        assert r.runtime_metadata == {
            "session_id": "sess_123",
            "model": "claude-opus-4-7",
            "permission_mode": "default",
            "available_tools": ["Read", "Write"],
            "slash_commands": ["compact"],
            "agents": ["general-purpose"],
            "skills": ["debug"],
            "assistant_text": "Not logged in · Please run /login",
            "assistant_error": "authentication_failed",
            "result_subtype": "success",
            "terminal_reason": "completed",
            "duration_ms": 35,
            "total_cost_usd": 0,
            "result_text": "Not logged in · Please run /login",
        }


# ---------------------------------------------------------------------------
# CodexBridge — unit tests (subprocess mocked)
# ---------------------------------------------------------------------------


class TestCodexBridgeAvailability:
    def test_available_true(self):
        with patch("shutil.which", return_value="/usr/bin/codex"):
            assert CodexBridge().available() is True

    def test_available_false(self):
        with patch("shutil.which", return_value=None):
            assert CodexBridge().available() is False

    def test_not_available_returns_error(self):
        with patch("shutil.which", return_value=None):
            r = CodexBridge().run("task")
        assert r.ok is False
        assert r.returncode == 127
        assert "not found" in r.stderr.lower()


class TestCodexBridgeRun:
    def _bridge(self):
        with patch("shutil.which", return_value="/usr/bin/codex"):
            return CodexBridge()

    def _mock_proc(self, stdout="output", returncode=0):
        p = MagicMock()
        p.stdout = stdout
        p.stderr = ""
        p.returncode = returncode
        return p

    def test_run_success(self):
        bridge = self._bridge()
        with patch("subprocess.run", return_value=self._mock_proc("result")):
            r = bridge.run("task")
        assert r.ok is True

    def test_default_approval_mode_is_suggest(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task")

        assert captured["cmd"][:2] == ["codex", "exec"]
        assert "--json" in captured["cmd"]
        assert "--output-schema" in captured["cmd"]
        assert "--output-last-message" in captured["cmd"]
        assert "--ephemeral" in captured["cmd"]
        assert "--sandbox" in captured["cmd"]
        assert "--ask-for-approval" in captured["cmd"]
        ask_idx = captured["cmd"].index("--ask-for-approval")
        assert captured["cmd"][ask_idx + 1] == "never"
        idx = captured["cmd"].index("--sandbox")
        assert captured["cmd"][idx + 1] == "read-only"

    def test_auto_edit_mode_uses_workspace_write_sandbox(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task", approval_mode="auto-edit")

        idx = captured["cmd"].index("--sandbox")
        assert captured["cmd"][idx + 1] == "workspace-write"

    def test_context_injected(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task", context_preamble="vault facts")

        last_arg = captured["cmd"][-1]
        assert "<context>" in last_arg
        assert "vault facts" in last_arg

    def test_full_auto_mode(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task", approval_mode="full-auto")

        assert "--full-auto" in captured["cmd"]
        assert "--sandbox" not in captured["cmd"]
        assert "--ask-for-approval" not in captured["cmd"]

    def test_run_supports_workspace_flags(self):
        bridge = self._bridge()
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task", cwd="/tmp/repo", add_dirs=["/tmp/repo/tests"])

        assert "--cd" in captured["cmd"]
        assert "/tmp/repo" in captured["cmd"]
        assert "--add-dir" in captured["cmd"]
        assert captured["kwargs"]["cwd"] == "/tmp/repo"

    def test_run_strips_openai_auth_env_by_default(self, monkeypatch):
        bridge = self._bridge()
        captured = {}

        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")

        def fake_run(cmd, **kwargs):
            captured["env"] = kwargs["env"]
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task")

        assert "OPENAI_API_KEY" not in captured["env"]
        assert "OPENAI_BASE_URL" not in captured["env"]
        assert captured["env"].get("PATH") == os.environ.get("PATH")

    def test_run_can_preserve_openai_auth_env_when_opted_in(self, monkeypatch):
        bridge = self._bridge()
        captured = {}

        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        monkeypatch.setenv(_CODEX_KEEP_AUTH_ENV, "1")

        def fake_run(cmd, **kwargs):
            captured["env"] = kwargs["env"]
            return self._mock_proc()

        with patch("subprocess.run", side_effect=fake_run):
            bridge.run("task")

        assert captured["env"]["OPENAI_API_KEY"] == "test-key"

    def test_timeout(self):
        bridge = self._bridge()
        with patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="codex", timeout=5),
        ):
            r = bridge.run("task", timeout=5)
        assert r.ok is False
        assert "timed out" in r.stderr

    def test_failure_without_output_reports_exit_code(self):
        bridge = self._bridge()
        with patch("subprocess.run", return_value=self._mock_proc(stdout="", returncode=1)):
            r = bridge.run("task")
        assert r.ok is False
        assert "exited with code 1" in r.stderr

    def test_review_missing_path(self):
        bridge = self._bridge()
        r = bridge.review("/nonexistent/xyz.py")
        assert r.ok is False

    def test_review_existing_file(self, tmp_path):
        bridge = self._bridge()
        f = tmp_path / "app.py"
        f.write_text("def main(): pass")
        with patch("subprocess.run", return_value=self._mock_proc("ok")):
            r = bridge.review(str(f))
        assert r.ok is True

    def test_run_parses_structured_output_and_events(self):
        bridge = self._bridge()

        def fake_run(cmd, **kwargs):
            output_path = Path(cmd[cmd.index("--output-last-message") + 1])
            output_path.write_text(
                '{"status":"success","summary":"Updated tests","write_status":"succeeded",'
                '"changed_files":["tests/test_demo.py"],"notes":["done"]}',
                encoding="utf-8",
            )
            return self._mock_proc('{"type":"turn.started"}\n{"type":"turn.completed"}\n')

        with patch("subprocess.run", side_effect=fake_run):
            r = bridge.run("task")

        assert r.ok is True
        assert r.events == [{"type": "turn.started"}, {"type": "turn.completed"}]
        assert r.structured_output == {
            "status": "success",
            "summary": "Updated tests",
            "write_status": "succeeded",
            "changed_files": ["tests/test_demo.py"],
            "notes": ["done"],
        }
        assert "Updated tests" in r.stdout
        assert "tests/test_demo.py" in r.stdout

    def test_approval_modes_constant(self):
        assert "suggest" in APPROVAL_MODES
        assert "auto-edit" in APPROVAL_MODES
        assert "full-auto" in APPROVAL_MODES


# ---------------------------------------------------------------------------
# CLI integration tests (Typer runner — no real subprocess)
# ---------------------------------------------------------------------------


def _make_cli():
    """Build a minimal Typer app with just the superpowers commands registered."""
    import typer

    from brain.cli.superpowers_cmd import register_claude, register_codex

    app = typer.Typer()
    claude_app = typer.Typer()
    codex_app = typer.Typer()
    app.add_typer(claude_app, name="claude")
    app.add_typer(codex_app, name="codex")
    register_claude(claude_app)
    register_codex(codex_app)
    return app


class TestClaudeCLI:
    def setup_method(self):
        self.runner = CliRunner()
        self.app = _make_cli()

    def test_check_not_found(self):
        with patch("shutil.which", return_value=None):
            result = self.runner.invoke(self.app, ["claude", "check"])
        assert result.exit_code != 0
        assert "not found" in result.output.lower()

    def test_check_found(self):
        mock_proc = MagicMock()
        mock_proc.stdout = "v1.0\n"
        mock_proc.stderr = ""
        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", return_value=mock_proc),
        ):
            result = self.runner.invoke(self.app, ["claude", "check"])
        assert result.exit_code == 0
        assert "claude found" in result.output.lower()

    def test_run_binary_missing(self):
        with patch("shutil.which", return_value=None):
            result = self.runner.invoke(self.app, ["claude", "run", "hello"])
        assert result.exit_code != 0

    def test_run_success(self):
        mock_proc = MagicMock(stdout="great answer", stderr="", returncode=0)
        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", return_value=mock_proc),
            patch("brain.cli.superpowers_cmd._build_context", return_value=""),
        ):
            result = self.runner.invoke(self.app, ["claude", "run", "what are my open loops?"])
        assert result.exit_code == 0
        assert "great answer" in result.output

    def test_run_json_out(self):
        import json

        mock_proc = MagicMock(stdout="answer", stderr="", returncode=0)
        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", return_value=mock_proc),
            patch("brain.cli.superpowers_cmd._build_context", return_value=""),
        ):
            result = self.runner.invoke(self.app, ["claude", "run", "--json", "hello"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["ok"] is True
        assert data["stdout"] == "answer"

    def test_run_no_context_flag(self):
        captured = {}
        mock_proc = MagicMock(stdout="ok", stderr="", returncode=0)

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return mock_proc

        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            result = self.runner.invoke(self.app, ["claude", "run", "--no-context", "raw task"])
        assert result.exit_code == 0
        assert "<context>" not in captured.get("cmd", [""])[-1]

    def test_run_workspace_flags(self):
        captured = {}
        mock_proc = MagicMock(stdout="ok", stderr="", returncode=0)

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return mock_proc

        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            result = self.runner.invoke(
                self.app,
                [
                    "claude",
                    "run",
                    "--no-context",
                    "--cwd",
                    "/tmp/project",
                    "--add-dir",
                    "/tmp/project/tests",
                    "--permission-mode",
                    "auto",
                    "raw task",
                ],
            )
        assert result.exit_code == 0
        assert "--permission-mode" in captured["cmd"]
        assert captured["kwargs"]["cwd"] == "/tmp/project"

    def test_review_missing_path(self):
        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("brain.cli.superpowers_cmd._build_context", return_value=""),
        ):
            result = self.runner.invoke(self.app, ["claude", "review", "/nonexistent/xyz.py"])
        assert result.exit_code != 0


class TestCodexCLI:
    def setup_method(self):
        self.runner = CliRunner()
        self.app = _make_cli()

    def test_check_not_found(self):
        with patch("shutil.which", return_value=None):
            result = self.runner.invoke(self.app, ["codex", "check"])
        assert result.exit_code != 0

    def test_check_found(self):
        mock_proc = MagicMock()
        mock_proc.stdout = "0.1.0\n"
        mock_proc.stderr = ""
        with (
            patch("shutil.which", return_value="/usr/bin/codex"),
            patch("subprocess.run", return_value=mock_proc),
        ):
            result = self.runner.invoke(self.app, ["codex", "check"])
        assert result.exit_code == 0
        assert "codex found" in result.output.lower()

    def test_run_binary_missing(self):
        with patch("shutil.which", return_value=None):
            result = self.runner.invoke(self.app, ["codex", "run", "hello"])
        assert result.exit_code != 0

    def test_run_success(self):
        mock_proc = MagicMock(stdout="done", stderr="", returncode=0)
        with (
            patch("shutil.which", return_value="/usr/bin/codex"),
            patch("subprocess.run", return_value=mock_proc),
            patch("brain.cli.superpowers_cmd._build_context", return_value=""),
        ):
            result = self.runner.invoke(self.app, ["codex", "run", "refactor x"])
        assert result.exit_code == 0
        assert "done" in result.output

    def test_run_invalid_approval_mode(self):
        with patch("shutil.which", return_value="/usr/bin/codex"):
            result = self.runner.invoke(
                self.app, ["codex", "run", "--approval-mode", "yolo", "task"]
            )
        assert result.exit_code != 0

    def test_run_full_auto(self):
        captured = {}
        mock_proc = MagicMock(stdout="ok", stderr="", returncode=0)

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return mock_proc

        with (
            patch("shutil.which", return_value="/usr/bin/codex"),
            patch("subprocess.run", side_effect=fake_run),
            patch("brain.cli.superpowers_cmd._build_context", return_value=""),
        ):
            self.runner.invoke(self.app, ["codex", "run", "--approval-mode", "full-auto", "task"])

        assert "--full-auto" in captured.get("cmd", [])

    def test_run_json_out(self):
        import json

        mock_proc = MagicMock(stdout="result", stderr="", returncode=0)
        with (
            patch("shutil.which", return_value="/usr/bin/codex"),
            patch("subprocess.run", return_value=mock_proc),
            patch("brain.cli.superpowers_cmd._build_context", return_value=""),
        ):
            result = self.runner.invoke(self.app, ["codex", "run", "--json", "task"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["ok"] is True

    def test_run_workspace_flags(self):
        captured = {}
        mock_proc = MagicMock(stdout="ok", stderr="", returncode=0)

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return mock_proc

        with (
            patch("shutil.which", return_value="/usr/bin/codex"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            result = self.runner.invoke(
                self.app,
                [
                    "codex",
                    "run",
                    "--no-context",
                    "--cwd",
                    "/tmp/repo",
                    "--add-dir",
                    "/tmp/repo/tests",
                    "task",
                ],
            )
        assert result.exit_code == 0
        assert captured["cmd"][:2] == ["codex", "exec"]
        assert "--cd" in captured["cmd"]
        assert "--add-dir" in captured["cmd"]
        assert captured["kwargs"]["cwd"] == "/tmp/repo"
