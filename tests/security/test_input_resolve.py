"""Tests for brain.cli._input — @file / stdin / @@ resolution."""

from __future__ import annotations

import io
import sys

import pytest

from brain.cli._input import InputResolutionError, _reset_stdin_guard, resolve_input


@pytest.fixture(autouse=True)
def reset_stdin_guard():
    """Reset the stdin-consumed guard before each test."""
    _reset_stdin_guard()
    yield
    _reset_stdin_guard()


# ── passthrough ───────────────────────────────────────────────────────────────


class TestPassthrough:
    def test_plain_string_is_returned_as_is(self):
        assert resolve_input("hello world") == "hello world"

    def test_empty_string_is_returned(self):
        assert resolve_input("") == ""

    def test_numeric_string(self):
        assert resolve_input("42") == "42"

    def test_multiline_string(self):
        text = "line one\nline two\nline three"
        assert resolve_input(text) == text


# ── @@ escape ─────────────────────────────────────────────────────────────────


class TestAtAtEscape:
    def test_double_at_returns_literal_at(self):
        assert resolve_input("@@") == "@"

    def test_double_at_does_not_read_file(self):
        # @@ should never be treated as a file path
        assert resolve_input("@@") == "@"


# ── @file ─────────────────────────────────────────────────────────────────────


class TestAtFile:
    def test_reads_file_content(self, tmp_path):
        f = tmp_path / "question.txt"
        f.write_text("What is the plan?", encoding="utf-8")
        assert resolve_input(f"@{f}") == "What is the plan?"

    def test_strips_trailing_whitespace(self, tmp_path):
        f = tmp_path / "q.txt"
        f.write_text("What is Q3 revenue?\n\n   ", encoding="utf-8")
        result = resolve_input(f"@{f}")
        assert result == "What is Q3 revenue?"

    def test_multiline_file(self, tmp_path):
        content = "Line 1\nLine 2\nLine 3"
        f = tmp_path / "multi.txt"
        f.write_text(content, encoding="utf-8")
        assert resolve_input(f"@{f}") == content

    def test_file_not_found_raises(self):
        with pytest.raises(InputResolutionError, match="not found"):
            resolve_input("@/nonexistent/path/question.txt")

    def test_directory_raises(self, tmp_path):
        with pytest.raises(InputResolutionError, match="not a regular file"):
            resolve_input(f"@{tmp_path}")

    def test_at_with_no_path_raises(self):
        with pytest.raises(InputResolutionError, match="file path"):
            resolve_input("@")

    def test_tilde_expanded(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        f = tmp_path / "q.txt"
        f.write_text("tilde test", encoding="utf-8")
        result = resolve_input("@~/q.txt")
        assert result == "tilde test"


# ── stdin ─────────────────────────────────────────────────────────────────────


class TestStdin:
    def test_reads_stdin(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", io.StringIO("stdin content"))
        result = resolve_input("-")
        assert result == "stdin content"

    def test_stdin_consumed_only_once(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", io.StringIO("data"))
        resolve_input("-")
        with pytest.raises(InputResolutionError, match="once"):
            resolve_input("-")

    def test_allow_stdin_false_raises(self):
        with pytest.raises(InputResolutionError, match="not allowed"):
            resolve_input("-", allow_stdin=False)

    def test_dash_not_confused_with_flag(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", io.StringIO("some data"))
        result = resolve_input("-")
        assert result == "some data"


# ── edge cases ────────────────────────────────────────────────────────────────


class TestEdgeCases:
    def test_at_in_middle_of_string_not_resolved(self):
        assert resolve_input("user@example.com") == "user@example.com"

    def test_double_dash_is_passthrough(self):
        assert resolve_input("--flag") == "--flag"

    def test_url_is_passthrough(self):
        url = "https://example.com/path?q=1"
        assert resolve_input(url) == url
