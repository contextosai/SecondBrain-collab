"""Tests for the codex-plugin-cc style ``sb codex`` subcommands.

Covers:
    - prompt builders in brain.superpowers.codex_plugin
    - sb codex adversarial-review (read-only sandbox, adversarial prompt)
    - sb codex rescue (auto-edit default, bug + repro plumbed through)
    - sb codex bg (delegates to background-session runtime)
    - sb codex status (list + lookup, codex-engine filter)
    - sb codex result (last_output, status guard)
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import typer
from typer.testing import CliRunner

from brain.background_sessions.models import BackgroundSessionRecord
from brain.cli.superpowers_cmd import register_codex
from brain.superpowers.codex_plugin import (
    ADVERSARIAL_SYSTEM,
    RESCUE_SYSTEM,
    build_adversarial_task,
    build_rescue_task,
)

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Prompt builders
# ---------------------------------------------------------------------------


class TestPromptBuilders:
    def test_adversarial_system_covers_failure_modes(self):
        # The system prompt must explicitly call out the dimensions we promise.
        for keyword in (
            "Architecture",
            "Invariants",
            "Concurrency",
            "Failure handling",
            "Scalability",
            "Security",
            "Testability",
        ):
            assert keyword in ADVERSARIAL_SYSTEM, keyword

    def test_adversarial_grounds_in_existing_path(self, tmp_path: Path):
        target = tmp_path / "thing.py"
        target.write_text("# code\n")
        prompt = build_adversarial_task(str(target))
        assert ADVERSARIAL_SYSTEM in prompt
        assert str(target.resolve()) in prompt
        assert "topic" not in prompt.split("Target:", 1)[1].splitlines()[0]

    def test_adversarial_falls_back_to_topic(self):
        prompt = build_adversarial_task("our retry strategy")
        assert ADVERSARIAL_SYSTEM in prompt
        assert "our retry strategy" in prompt
        assert "topic" in prompt.lower()

    def test_rescue_system_demands_minimal_diff(self):
        for fragment in (
            "RESCUE",
            "minimal",
            "smallest diff",
            "root cause",
        ):
            assert fragment in RESCUE_SYSTEM, fragment

    def test_rescue_includes_bug_and_repro(self, tmp_path: Path):
        target = tmp_path / "broken.py"
        target.write_text("raise RuntimeError\n")
        prompt = build_rescue_task(
            str(target),
            bug="the classifier returns SQL for SYNTHESIS questions",
            repro="pytest tests/test_data_agent.py",
        )
        assert "the classifier returns SQL" in prompt
        assert "pytest tests/test_data_agent.py" in prompt
        assert str(target.resolve()) in prompt
        assert RESCUE_SYSTEM in prompt

    def test_rescue_omits_repro_line_when_absent(self):
        prompt = build_rescue_task("/nope/missing.py", bug="some bug")
        assert "Reproduction command" not in prompt


# ---------------------------------------------------------------------------
# CLI harness
# ---------------------------------------------------------------------------


def _make_app() -> typer.Typer:
    app = typer.Typer()
    codex_app = typer.Typer()
    app.add_typer(codex_app, name="codex")
    register_codex(codex_app)
    return app


def _fake_bridge_result(stdout: str = "ok") -> MagicMock:
    result = MagicMock()
    result.ok = True
    result.stdout = stdout
    result.stderr = ""
    result.returncode = 0
    result.context_chars = 0
    result.skill_injection = None
    result.session = None
    return result


# ---------------------------------------------------------------------------
# adversarial-review
# ---------------------------------------------------------------------------


class TestAdversarialReviewCLI:
    def setup_method(self):
        self.runner = CliRunner()
        self.app = _make_app()

    def test_requires_codex_binary(self):
        # CodexBridge.available() is gated by shutil.which("codex")
        with patch("shutil.which", return_value=None):
            result = self.runner.invoke(
                self.app, ["codex", "adversarial-review", "brain/data_agent"]
            )
        assert result.exit_code != 0
        assert "codex" in result.output.lower()

    def test_uses_read_only_sandbox_and_adversarial_prompt(self):
        captured = {}

        class _Bridge:
            def available(self):
                return True

            def run(self, task, **kwargs):
                captured["task"] = task
                captured["kwargs"] = kwargs
                return _fake_bridge_result(stdout="critique here")

        with (
            patch("brain.superpowers.codex_bridge.CodexBridge", _Bridge),
            patch("brain.cli.superpowers_cmd._build_context", return_value=""),
        ):
            result = self.runner.invoke(
                self.app,
                ["codex", "adversarial-review", "our retry strategy", "--no-context"],
            )
        assert result.exit_code == 0, result.output
        # Adversarial review must NEVER use a writable sandbox.
        assert captured["kwargs"]["approval_mode"] == "suggest"
        # System prompt fragments survive into the actual task.
        assert "ADVERSARIAL" in captured["task"]
        assert "Architecture" in captured["task"]
        assert "our retry strategy" in captured["task"]


# ---------------------------------------------------------------------------
# rescue
# ---------------------------------------------------------------------------


class TestRescueCLI:
    def setup_method(self):
        self.runner = CliRunner()
        self.app = _make_app()

    def test_defaults_to_auto_edit_so_codex_can_write(self, tmp_path: Path):
        target = tmp_path / "x.py"
        target.write_text("pass\n")
        captured = {}

        class _Bridge:
            def available(self):
                return True

            def run(self, task, **kwargs):
                captured["task"] = task
                captured["kwargs"] = kwargs
                return _fake_bridge_result()

        with (
            patch("brain.superpowers.codex_bridge.CodexBridge", _Bridge),
            patch("brain.cli.superpowers_cmd._build_context", return_value=""),
        ):
            result = self.runner.invoke(
                self.app,
                [
                    "codex",
                    "rescue",
                    str(target),
                    "--bug",
                    "the function returns None instead of 0",
                    "--no-context",
                ],
            )
        assert result.exit_code == 0, result.output
        assert captured["kwargs"]["approval_mode"] == "auto-edit"
        assert "the function returns None instead of 0" in captured["task"]
        assert "RESCUE" in captured["task"]

    def test_invalid_approval_mode_rejected(self):
        result = self.runner.invoke(
            self.app,
            [
                "codex",
                "rescue",
                "/tmp/x.py",
                "--bug",
                "x",
                "--approval-mode",
                "yolo",
            ],
        )
        assert result.exit_code != 0
        assert "approval-mode" in result.output.lower()

    def test_repro_command_threads_into_prompt(self, tmp_path: Path):
        target = tmp_path / "x.py"
        target.write_text("pass\n")
        captured = {}

        class _Bridge:
            def available(self):
                return True

            def run(self, task, **kwargs):
                captured["task"] = task
                return _fake_bridge_result()

        with (
            patch("brain.superpowers.codex_bridge.CodexBridge", _Bridge),
            patch("brain.cli.superpowers_cmd._build_context", return_value=""),
        ):
            self.runner.invoke(
                self.app,
                [
                    "codex",
                    "rescue",
                    str(target),
                    "--bug",
                    "boom",
                    "--repro",
                    "pytest -k something",
                    "--no-context",
                ],
            )
        assert "pytest -k something" in captured["task"]


# ---------------------------------------------------------------------------
# bg / status / result (BackgroundSessionStore-backed)
# ---------------------------------------------------------------------------


def _codex_record(
    session_id: str,
    *,
    status: str = "running",
    last_output: str = "",
    last_error: str = "",
    title: str = "delegated codex task",
    goal: str = "do the thing",
) -> BackgroundSessionRecord:
    return BackgroundSessionRecord(
        session_id=session_id,
        engine="codex",
        runner_kind="bridge",
        status=status,
        title=title,
        goal=goal,
        last_output=last_output,
        last_error=last_error,
        updated_at="2026-05-20T10:00:00Z",
    )


def _native_record(session_id: str) -> BackgroundSessionRecord:
    return BackgroundSessionRecord(
        session_id=session_id,
        engine="native",
        runner_kind="chat",
        status="running",
        title="native chat",
        goal="other",
        updated_at="2026-05-20T10:00:00Z",
    )


class _FakeStore:
    def __init__(self, records):
        self._records = {r.session_id: r for r in records}

    def get(self, session_id):
        return self._records.get(session_id)

    def list(self, *, limit=100, status=None):
        items = list(self._records.values())
        if status:
            items = [r for r in items if r.status == status]
        return items[:limit]


class _FakeSettings:
    class paths:  # noqa: N801 — mirror real attribute shape
        db_path = "/tmp/unused.db"


def _patch_store(records):
    return patch(
        "brain.background_sessions.store.BackgroundSessionStore",
        return_value=_FakeStore(records),
    )


def _patch_settings():
    return patch(
        "brain.cli._factory._ensure_initialized",
        return_value=_FakeSettings(),
    )


class TestStatusCLI:
    def setup_method(self):
        self.runner = CliRunner()
        self.app = _make_app()

    def test_list_only_includes_codex_sessions(self):
        records = [
            _codex_record("bg_codex_1", title="alpha"),
            _native_record("bg_native_2"),
            _codex_record("bg_codex_3", title="beta", status="completed"),
        ]
        with _patch_store(records), _patch_settings():
            result = self.runner.invoke(self.app, ["codex", "status"])
        assert result.exit_code == 0, result.output
        assert "bg_codex_1" in result.output
        assert "bg_codex_3" in result.output
        assert "bg_native_2" not in result.output

    def test_lookup_specific_session_succeeds(self):
        records = [_codex_record("bg_codex_x", status="completed")]
        with _patch_store(records), _patch_settings():
            result = self.runner.invoke(self.app, ["codex", "status", "bg_codex_x", "--json"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["session_id"] == "bg_codex_x"
        assert payload["engine"] == "codex"

    def test_lookup_rejects_native_session(self):
        records = [_native_record("bg_native_1")]
        with _patch_store(records), _patch_settings():
            result = self.runner.invoke(self.app, ["codex", "status", "bg_native_1"])
        assert result.exit_code != 0
        assert "no codex session" in result.output.lower()

    def test_empty_listing_hint(self):
        with _patch_store([]), _patch_settings():
            result = self.runner.invoke(self.app, ["codex", "status"])
        assert result.exit_code == 0
        assert "no background codex sessions" in result.output.lower()


class TestResultCLI:
    def setup_method(self):
        self.runner = CliRunner()
        self.app = _make_app()

    def test_prints_last_output_for_completed_session(self):
        records = [
            _codex_record(
                "bg_codex_done",
                status="completed",
                last_output="codex says: done — changed brain/x.py",
            )
        ]
        with _patch_store(records), _patch_settings():
            result = self.runner.invoke(self.app, ["codex", "result", "bg_codex_done"])
        assert result.exit_code == 0, result.output
        assert "codex says: done" in result.output

    def test_running_session_does_not_pretend_to_have_output(self):
        records = [_codex_record("bg_codex_run", status="running", last_output="")]
        with _patch_store(records), _patch_settings():
            result = self.runner.invoke(self.app, ["codex", "result", "bg_codex_run"])
        assert result.exit_code == 0
        assert "no final output yet" in result.output.lower()
        assert "sb sessions attach" in result.output

    def test_unknown_session_errors(self):
        with _patch_store([]), _patch_settings():
            result = self.runner.invoke(self.app, ["codex", "result", "bg_codex_nope"])
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# bg (delegates to start_background_session)
# ---------------------------------------------------------------------------


class TestBgCLI:
    def setup_method(self):
        self.runner = CliRunner()
        self.app = _make_app()

    def test_bg_requires_codex_binary(self):
        with patch("shutil.which", return_value=None):
            result = self.runner.invoke(self.app, ["codex", "bg", "do the thing"])
        assert result.exit_code != 0

    def test_bg_spawns_codex_engine_session(self):
        captured = {}

        class _Bridge:
            def available(self):
                return True

        def _fake_start(*, services, request, schedule):
            captured["request"] = request
            captured["schedule"] = schedule
            return _codex_record(request.session_id, title=request.title or request.goal)

        with (
            patch("brain.superpowers.codex_bridge.CodexBridge", _Bridge),
            patch("brain.cli.superpowers_cmd.build_services", return_value=MagicMock()),
            patch(
                "brain.cli.superpowers_cmd.start_background_session",
                side_effect=_fake_start,
            ),
        ):
            result = self.runner.invoke(
                self.app,
                ["codex", "bg", "delegate the migration", "--session-id", "bg_codex_test"],
            )
        assert result.exit_code == 0, result.output
        assert captured["request"].engine == "codex"
        assert captured["request"].session_id == "bg_codex_test"
        assert captured["schedule"] is True
        assert "bg_codex_test" in result.output
