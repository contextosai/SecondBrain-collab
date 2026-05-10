"""Unit tests for brain.agent.file_preview."""

from __future__ import annotations

from pathlib import Path

from brain.agent.file_preview import is_allowed_path, preview_file


def test_is_allowed_path_accepts_file_under_root(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "file.txt"
    target.parent.mkdir()
    target.write_text("hello")
    assert is_allowed_path(target, [str(tmp_path)]) is True


def test_is_allowed_path_rejects_file_outside_root(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    assert is_allowed_path(outside, [str(tmp_path / "elsewhere")]) is False


def test_is_allowed_path_rejects_when_roots_empty(tmp_path: Path) -> None:
    target = tmp_path / "x.txt"
    target.write_text("x")
    assert is_allowed_path(target, []) is False


def test_preview_file_reads_limited_lines(tmp_path: Path) -> None:
    target = tmp_path / "file.txt"
    target.write_text("\n".join(f"line {i}" for i in range(10)))
    result = preview_file(str(target), allowed_roots=[str(tmp_path)], lines=3)
    assert result["status"] == "ok"
    assert result["line_count"] == 3
    assert result["preview"] == "line 0\nline 1\nline 2"


def test_preview_file_rejects_disallowed_path(tmp_path: Path) -> None:
    target = tmp_path / "file.txt"
    target.write_text("x")
    result = preview_file(str(target), allowed_roots=[str(tmp_path / "elsewhere")])
    assert result["status"] == "error"
    assert "not allowed" in result["error"]


def test_preview_file_reports_missing_file(tmp_path: Path) -> None:
    result = preview_file(str(tmp_path / "missing.txt"), allowed_roots=[str(tmp_path)])
    assert result["status"] == "error"
    assert "not found" in result["error"].lower()


def test_preview_file_clamps_lines_argument(tmp_path: Path) -> None:
    target = tmp_path / "file.txt"
    target.write_text("\n".join(str(i) for i in range(500)))
    result = preview_file(str(target), allowed_roots=[str(tmp_path)], lines=10_000)
    assert result["status"] == "ok"
    assert result["line_count"] == 400
