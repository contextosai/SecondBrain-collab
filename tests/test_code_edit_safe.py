"""Tests for the edit-time Python syntax check on _edit_file/_write_file.

Covered by the harness comparison plan in docs/harness/.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from brain.agent.toolsets import code as code_tools
from brain.kernel import RunContext


class _FakeRegistry:
    def __init__(self, run_context: RunContext | None = None, cwd_root: str = "/tmp") -> None:
        self._run_context = run_context
        self.settings = SimpleNamespace(shell_exec=SimpleNamespace(cwd_root=cwd_root))

    def _current_run_context(self):
        return self._run_context


# ---------------------------------------------------------------------------
# _post_edit_syntax_check (unit)
# ---------------------------------------------------------------------------


def test_post_edit_check_passes_on_valid_python(tmp_path: Path):
    p = tmp_path / "ok.py"
    p.write_text("def foo():\n    return 1\n")
    assert code_tools._post_edit_syntax_check(p) is None


def test_post_edit_check_fails_on_broken_python(tmp_path: Path):
    p = tmp_path / "bad.py"
    p.write_text("def foo(:\n    pass\n")
    err = code_tools._post_edit_syntax_check(p)
    assert err is not None
    assert err["file_type"] == "python"
    assert "SyntaxError" in err["error"]
    assert err["line"] >= 1
    assert "hint" in err


def test_post_edit_check_skips_non_python(tmp_path: Path):
    p = tmp_path / "notes.md"
    p.write_text("# heading\n\n( unbalanced")
    assert code_tools._post_edit_syntax_check(p) is None


# ---------------------------------------------------------------------------
# _edit_file integration
# ---------------------------------------------------------------------------


def test_edit_file_reverts_broken_python(tmp_path: Path):
    p = tmp_path / "src.py"
    original = "def foo():\n    return 1\n"
    p.write_text(original)
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._edit_file(
        {
            "path": str(p),
            "old_string": "def foo():",
            "new_string": "def foo(:",
        },
        reg,
    )
    assert out["ok"] is False
    assert out["reverted"] is True
    assert out["file_type"] == "python"
    assert "SyntaxError" in out["error"]
    # File on disk was restored.
    assert p.read_text() == original


def test_edit_file_keeps_valid_edit(tmp_path: Path):
    p = tmp_path / "src.py"
    p.write_text("def foo():\n    return 1\n")
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._edit_file(
        {
            "path": str(p),
            "old_string": "return 1",
            "new_string": "return 2",
        },
        reg,
    )
    assert out["ok"] is True
    assert "reverted" not in out
    assert "return 2" in p.read_text()


def test_edit_file_insert_mode_runs_check(tmp_path: Path):
    p = tmp_path / "src.py"
    original = "def foo():\n    return 1\n"
    p.write_text(original)
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._edit_file(
        {
            "path": str(p),
            "new_string": "broken syntax (",
            "insert_line": 1,
        },
        reg,
    )
    assert out["ok"] is False
    assert out["reverted"] is True
    assert p.read_text() == original


def test_edit_file_bypass_skips_check(tmp_path: Path):
    p = tmp_path / "src.py"
    p.write_text("def foo():\n    return 1\n")
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._edit_file(
        {
            "path": str(p),
            "old_string": "def foo():",
            "new_string": "def foo(:",
            "bypass_syntax_check": True,
        },
        reg,
    )
    assert out["ok"] is True
    # File on disk holds the broken text now (bypassed deliberately).
    assert "def foo(:" in p.read_text()


def test_edit_file_non_python_unaffected(tmp_path: Path):
    p = tmp_path / "notes.md"
    p.write_text("hello\n")
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._edit_file({"path": str(p), "old_string": "hello", "new_string": "world"}, reg)
    assert out["ok"] is True
    assert p.read_text() == "world\n"


# ---------------------------------------------------------------------------
# _write_file integration
# ---------------------------------------------------------------------------


def test_write_file_reverts_broken_python_overwrite(tmp_path: Path):
    p = tmp_path / "out.py"
    original = "x = 1\n"
    p.write_text(original)
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._write_file({"path": str(p), "content": "def bad(:\n    pass\n"}, reg)
    assert out["ok"] is False
    assert out["reverted"] is True
    assert p.read_text() == original


def test_write_file_unlinks_freshly_created_broken_file(tmp_path: Path):
    p = tmp_path / "fresh.py"
    assert not p.exists()
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._write_file({"path": str(p), "content": "def bad(:\n", "mode": "create"}, reg)
    assert out["ok"] is False
    assert out["reverted"] is True
    # Fresh file should not be left behind.
    assert not p.exists()


def test_write_file_valid_python_succeeds(tmp_path: Path):
    p = tmp_path / "out.py"
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._write_file({"path": str(p), "content": "x = 1\n", "mode": "create"}, reg)
    assert out["ok"] is True
    assert p.read_text() == "x = 1\n"


def test_write_file_non_python_skips_check(tmp_path: Path):
    p = tmp_path / "out.md"
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._write_file({"path": str(p), "content": "# hello\n", "mode": "create"}, reg)
    assert out["ok"] is True
    assert p.read_text() == "# hello\n"


def test_write_file_bypass_lets_broken_python_through(tmp_path: Path):
    p = tmp_path / "out.py"
    reg = _FakeRegistry(cwd_root=str(tmp_path))

    out = code_tools._write_file(
        {
            "path": str(p),
            "content": "def bad(:\n",
            "mode": "create",
            "bypass_syntax_check": True,
        },
        reg,
    )
    assert out["ok"] is True
    assert p.exists()
    assert "def bad(:" in p.read_text()
