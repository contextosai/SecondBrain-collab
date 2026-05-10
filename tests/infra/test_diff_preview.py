"""Tests for brain.agent.diff_preview."""

from __future__ import annotations

from pathlib import Path

from brain.agent.diff_preview import (
    colorize_diff,
    generate_diff,
    generate_edit_diff,
    truncate_diff,
)


class TestGenerateDiff:
    def test_new_file(self, tmp_path: Path):
        p = tmp_path / "newfile.txt"
        diff = generate_diff(p, "hello\nworld\n")
        assert "+hello" in diff
        assert "+world" in diff

    def test_existing_file(self, tmp_path: Path):
        p = tmp_path / "existing.txt"
        p.write_text("line1\nline2\n")
        diff = generate_diff(p, "line1\nline3\n")
        assert "-line2" in diff
        assert "+line3" in diff

    def test_no_changes(self, tmp_path: Path):
        p = tmp_path / "same.txt"
        p.write_text("same\n")
        diff = generate_diff(p, "same\n")
        assert diff.strip() == ""

    def test_empty_to_content(self, tmp_path: Path):
        p = tmp_path / "empty.txt"
        p.write_text("")
        diff = generate_diff(p, "new content\n")
        assert "+new content" in diff


class TestGenerateEditDiff:
    def test_simple_edit(self, tmp_path: Path):
        p = tmp_path / "file.py"
        diff = generate_edit_diff(p, "old_text", "new_text")
        assert "-old_text" in diff
        assert "+new_text" in diff

    def test_multiline_edit(self, tmp_path: Path):
        p = tmp_path / "file.py"
        old = "line1\nline2\nline3"
        new = "line1\nmodified\nline3"
        diff = generate_edit_diff(p, old, new)
        assert "-line2" in diff
        assert "+modified" in diff

    def test_empty_old(self, tmp_path: Path):
        p = tmp_path / "file.py"
        diff = generate_edit_diff(p, "", "new content")
        assert "+new content" in diff


class TestColorizeDiff:
    def test_adds_green(self):
        diff = "+added line"
        colored = colorize_diff(diff)
        assert "\033[32m" in colored  # green

    def test_adds_red(self):
        diff = "-removed line"
        colored = colorize_diff(diff)
        assert "\033[31m" in colored  # red

    def test_header_bold(self):
        diff = "--- a/file.py\n+++ b/file.py"
        colored = colorize_diff(diff)
        assert "\033[1m" in colored  # bold

    def test_hunk_cyan(self):
        diff = "@@ -1,3 +1,3 @@"
        colored = colorize_diff(diff)
        assert "\033[36m" in colored  # cyan

    def test_context_line_unchanged(self):
        diff = " context line"
        colored = colorize_diff(diff)
        assert colored == " context line"


class TestTruncateDiff:
    def test_short_diff_unchanged(self):
        diff = "line1\nline2\nline3"
        assert truncate_diff(diff, max_lines=10) == diff

    def test_long_diff_truncated(self):
        lines = [f"line{i}" for i in range(100)]
        diff = "\n".join(lines)
        result = truncate_diff(diff, max_lines=10)
        result_lines = result.split("\n")
        assert len(result_lines) == 11  # 10 + summary
        assert "90 more lines" in result_lines[-1]

    def test_exact_limit_not_truncated(self):
        lines = [f"line{i}" for i in range(40)]
        diff = "\n".join(lines)
        result = truncate_diff(diff, max_lines=40)
        assert "more lines" not in result
