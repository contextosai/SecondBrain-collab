"""Tests for the ``sb dev test-quality`` CLI command.

The underlying analyzer is covered by ``tests/infra/test_check_test_quality.py``.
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


def test_test_quality_cli_clean_tree_exits_zero(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        def test_x():
            assert 1 + 1 == 2
        """,
    )
    result = runner.invoke(
        app,
        [
            "dev",
            "test-quality",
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


def test_test_quality_cli_findings_no_baseline_exits_one(tmp_path: Path) -> None:
    _write(tmp_path, "test_a.py", "def test_x():\n    pass\n")
    result = runner.invoke(
        app,
        [
            "dev",
            "test-quality",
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
    assert "empty_test" in result.stdout
    assert "test_a.py" in result.stdout


def test_test_quality_cli_json_shape(tmp_path: Path) -> None:
    _write(tmp_path, "test_a.py", "def test_x():\n    pass\n")
    result = runner.invoke(
        app,
        [
            "dev",
            "test-quality",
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
    assert payload["counts"] == {"empty_test": 1}
    assert payload["regressions"] == {}
    assert payload["findings"][0]["rule_id"] == "empty_test"


def test_test_quality_cli_missing_scan_root_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "dev",
            "test-quality",
            "--root",
            str(tmp_path),
            "--scan",
            str(tmp_path / "nope"),
        ],
    )
    assert result.exit_code == 2, result.stdout
    assert "scan root not found" in result.stdout


def test_test_quality_cli_invalid_severity_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "dev",
            "test-quality",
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
