"""Tests for the ``sb dev silent-failures`` CLI command.

The underlying analyzer is covered by ``tests/infra/test_check_silent_failures.py``.
These tests focus on the CLI surface: exit codes, table vs JSON output,
and the baseline-comparison behavior.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]

runner = CliRunner()


def _write(tmp_path: Path, name: str, body: str) -> None:
    (tmp_path / name).write_text(textwrap.dedent(body), encoding="utf-8")


def test_silent_failures_cli_clean_tree_exits_zero(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "clean.py",
        """
        import logging
        log = logging.getLogger(__name__)

        def f():
            try:
                risky()
            except ValueError:
                log.exception("oh no")
                raise
        """,
    )
    result = runner.invoke(
        app,
        [
            "dev",
            "silent-failures",
            "--root",
            str(tmp_path),
            "--scan",
            str(tmp_path),
            "--min-severity",
            "low",
            "--no-check-baseline",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert "ok" in result.stdout


def test_silent_failures_cli_findings_no_baseline_exits_one(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "bad.py",
        """
        def f():
            try:
                risky()
            except Exception:
                pass
        """,
    )
    result = runner.invoke(
        app,
        [
            "dev",
            "silent-failures",
            "--root",
            str(tmp_path),
            "--scan",
            str(tmp_path),
            "--min-severity",
            "high",
            "--no-check-baseline",
        ],
    )
    assert result.exit_code == 1, result.stdout
    assert "empty_handler" in result.stdout
    assert "bad.py" in result.stdout


def test_silent_failures_cli_json_shape(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "bad.py",
        """
        def f():
            try:
                risky()
            except Exception:
                pass
        """,
    )
    result = runner.invoke(
        app,
        [
            "dev",
            "silent-failures",
            "--root",
            str(tmp_path),
            "--scan",
            str(tmp_path),
            "--min-severity",
            "high",
            "--no-check-baseline",
            "--json",
        ],
    )
    assert result.exit_code == 1, result.stdout
    payload = json.loads(result.stdout)
    assert set(payload) == {
        "min_severity",
        "scan_roots",
        "counts",
        "baseline",
        "regressions",
        "findings",
    }
    assert payload["counts"] == {"empty_handler": 1}
    assert payload["regressions"] == {}
    assert payload["baseline"] == {}
    assert payload["findings"][0]["rule_id"] == "empty_handler"


def test_silent_failures_cli_missing_scan_root_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "dev",
            "silent-failures",
            "--root",
            str(tmp_path),
            "--scan",
            str(tmp_path / "nope"),
        ],
    )
    assert result.exit_code == 2, result.stdout
    assert "scan root not found" in result.stdout


def test_silent_failures_cli_invalid_severity_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "dev",
            "silent-failures",
            "--root",
            str(tmp_path),
            "--scan",
            str(tmp_path),
            "--min-severity",
            "lethal",
        ],
    )
    assert result.exit_code == 2, result.stdout
    assert "min-severity" in result.stdout
