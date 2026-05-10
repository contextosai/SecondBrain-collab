"""Tests for brain/agent/toolsets/_output_policy.py and the read_file/list_directory wiring.

Covered by the harness comparison plan in docs/harness/.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from brain.agent.toolsets._output_policy import (
    DEFAULT_VIEW_WINDOW,
    cap_entries,
    format_lines,
    get_view_cursor,
    set_view_cursor,
    window_file,
)
from brain.agent.toolsets import code as code_tools
from brain.kernel import RunContext


# ---------------------------------------------------------------------------
# format_lines
# ---------------------------------------------------------------------------


def test_format_lines_prepends_aligned_numbers():
    out = format_lines("a\nb\nc", start_line=1)
    assert out == " 1: a\n 2: b\n 3: c"


def test_format_lines_widens_gutter_for_large_files():
    out = format_lines("alpha\nbeta", start_line=998)
    # Highest line number is 999 → width 3
    assert out.startswith("998: alpha")
    assert "999: beta" in out


def test_format_lines_empty_input():
    assert format_lines("", start_line=1) == ""


# ---------------------------------------------------------------------------
# window_file
# ---------------------------------------------------------------------------


def _make_text(n: int) -> str:
    return "\n".join(f"line{i}" for i in range(1, n + 1))


def test_window_file_default_returns_first_window_with_truncation():
    text = _make_text(500)
    view = window_file(text, start_line=None, end_line=None)
    assert view["view_start"] == 1
    assert view["view_end"] == DEFAULT_VIEW_WINDOW
    assert view["total_lines"] == 500
    assert view["truncated"] is True
    assert view["next_cursor"] == DEFAULT_VIEW_WINDOW + 1
    assert "hint" in view
    assert view["content"].startswith("  1: line1")
    assert view["content"].endswith(f"{DEFAULT_VIEW_WINDOW}: line{DEFAULT_VIEW_WINDOW}")


def test_window_file_explicit_end_line_disables_truncation():
    text = _make_text(500)
    view = window_file(text, start_line=1, end_line=500)
    assert view["truncated"] is False
    assert view["view_end"] == 500
    assert view["next_cursor"] is None
    assert "hint" not in view


def test_window_file_explicit_start_only_windows_from_there():
    text = _make_text(500)
    view = window_file(text, start_line=200, end_line=None)
    assert view["view_start"] == 200
    assert view["view_end"] == 200 + DEFAULT_VIEW_WINDOW - 1
    assert view["truncated"] is True
    assert view["next_cursor"] == view["view_end"] + 1


def test_window_file_short_file_no_truncation():
    text = _make_text(5)
    view = window_file(text, start_line=None, end_line=None)
    assert view["truncated"] is False
    assert view["view_end"] == 5
    assert view["next_cursor"] is None


def test_window_file_empty_file():
    view = window_file("", start_line=None, end_line=None)
    assert view["total_lines"] == 0
    assert view["content"] == ""
    assert view["truncated"] is False


# ---------------------------------------------------------------------------
# cap_entries
# ---------------------------------------------------------------------------


def test_cap_entries_under_cap_passthrough():
    capped = cap_entries(range(50), max_n=200)
    assert capped["truncated"] is False
    assert capped["total"] == 50
    assert capped["items"] == list(range(50))


def test_cap_entries_over_cap_truncates_with_hint():
    capped = cap_entries(range(500), max_n=200, label="files")
    assert capped["truncated"] is True
    assert capped["total"] == 500
    assert len(capped["items"]) == 200
    assert "200" in capped["hint"]
    assert "500" in capped["hint"]


# ---------------------------------------------------------------------------
# View cursor (RunContext.metadata-backed)
# ---------------------------------------------------------------------------


def test_view_cursor_roundtrip():
    rc = RunContext()
    assert get_view_cursor(rc, "a.py") is None
    set_view_cursor(rc, "a.py", 101)
    assert get_view_cursor(rc, "a.py") == 101
    set_view_cursor(rc, "a.py", None)
    assert get_view_cursor(rc, "a.py") is None


def test_view_cursor_no_run_context_is_noop():
    set_view_cursor(None, "a.py", 10)
    assert get_view_cursor(None, "a.py") is None


# ---------------------------------------------------------------------------
# _read_file end-to-end (via the toolset implementation)
# ---------------------------------------------------------------------------


class _FakeRegistry:
    """Minimal stand-in for AgentToolRegistry that exposes a run context.

    Provides just enough of the AgentToolRegistry surface for _read_file's
    working-set touch path: ``_current_run_context()`` and
    ``settings.shell_exec.cwd_root``.
    """

    def __init__(
        self,
        run_context: RunContext | None = None,
        cwd_root: str | None = None,
    ) -> None:
        self._run_context = run_context
        self.settings = SimpleNamespace(
            shell_exec=SimpleNamespace(cwd_root=cwd_root or str(Path.cwd()))
        )

    def _current_run_context(self):
        return self._run_context


def _write_lines(tmp_path: Path, n: int) -> Path:
    p = tmp_path / "sample.txt"
    p.write_text(_make_text(n))
    return p


def test_read_file_default_window_and_line_numbers(tmp_path: Path):
    p = _write_lines(tmp_path, 500)
    out = code_tools._read_file({"path": str(p)}, _FakeRegistry())
    assert "error" not in out
    assert out["truncated"] is True
    assert out["view_start"] == 1
    assert out["view_end"] == DEFAULT_VIEW_WINDOW
    assert out["total_lines"] == 500
    assert out["line_count"] == DEFAULT_VIEW_WINDOW
    assert out["content"].startswith("  1: line1")
    assert "next_cursor" in out
    assert "hint" in out


def test_read_file_advances_cursor_across_calls(tmp_path: Path):
    p = _write_lines(tmp_path, 500)
    rc = RunContext()
    reg = _FakeRegistry(rc, cwd_root=str(tmp_path))
    first = code_tools._read_file({"path": str(p)}, reg)
    assert first["view_start"] == 1
    second = code_tools._read_file({"path": str(p)}, reg)
    assert second["view_start"] == DEFAULT_VIEW_WINDOW + 1
    assert second["view_end"] == 2 * DEFAULT_VIEW_WINDOW


def test_read_file_explicit_range_no_truncation(tmp_path: Path):
    p = _write_lines(tmp_path, 500)
    out = code_tools._read_file(
        {"path": str(p), "start_line": 1, "end_line": 500},
        _FakeRegistry(),
    )
    assert out["truncated"] is False
    assert out["view_end"] == 500
    assert "next_cursor" not in out
    assert "hint" not in out


def test_read_file_explicit_range_does_not_disturb_cursor(tmp_path: Path):
    p = _write_lines(tmp_path, 500)
    rc = RunContext()
    reg = _FakeRegistry(rc, cwd_root=str(tmp_path))
    code_tools._read_file({"path": str(p)}, reg)  # cursor → 101
    code_tools._read_file(
        {"path": str(p), "start_line": 200, "end_line": 250}, reg
    )  # explicit jump
    third = code_tools._read_file({"path": str(p)}, reg)
    assert third["view_start"] == DEFAULT_VIEW_WINDOW + 1


def test_read_file_short_file_no_truncation(tmp_path: Path):
    p = _write_lines(tmp_path, 10)
    out = code_tools._read_file({"path": str(p)}, _FakeRegistry())
    assert out["truncated"] is False
    assert out["view_end"] == 10


def test_read_file_missing_path():
    out = code_tools._read_file({"path": "/nonexistent/no.txt"}, _FakeRegistry())
    assert "error" in out


# ---------------------------------------------------------------------------
# _list_directory cap
# ---------------------------------------------------------------------------


def test_list_directory_truncates_large_dir(tmp_path: Path, monkeypatch):
    # Stub out brain.code.analyzer.list_directory to return 500 entries.
    fake_entries = [{"name": f"f{i}", "type": "file"} for i in range(500)]

    def _fake_list(path, *, glob_pattern=None):
        return fake_entries

    import brain.code.analyzer as analyzer

    monkeypatch.setattr(analyzer, "list_directory", _fake_list)
    out = code_tools._list_directory({"path": str(tmp_path)})
    assert out["truncated"] is True
    assert out["total"] == 500
    assert len(out["entries"]) == 200
    assert "hint" in out


def test_list_directory_under_cap_passthrough(tmp_path: Path, monkeypatch):
    fake_entries = [{"name": f"f{i}", "type": "file"} for i in range(10)]

    def _fake_list(path, *, glob_pattern=None):
        return fake_entries

    import brain.code.analyzer as analyzer

    monkeypatch.setattr(analyzer, "list_directory", _fake_list)
    out = code_tools._list_directory({"path": str(tmp_path)})
    assert out["truncated"] is False
    assert out["total"] == 10
    assert len(out["entries"]) == 10
    assert "hint" not in out
