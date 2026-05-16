"""Tests for tools/check_test_quality.py.

The linter detects four categories of test-quality smell:

* ``empty_test``           — body is just pass / ... / a docstring
* ``no_assertion``         — body has no assert / assertion helper
* ``xfail_without_reason`` — ``@pytest.mark.xfail`` with no ``reason=``
* ``skip_without_reason``  — ``@pytest.mark.skip{,if}`` with no ``reason=``

Contract enforced here:

- positive: each category fires on a minimal synthetic test file
- negative: tests using ``pytest.raises``, ``self.assertEqual``, helper
  calls (``assert_*``, ``check_*``), or the ``# test-ok`` marker do not fire
- file selection: only ``test_*.py`` / ``*_test.py`` files are scanned;
  ``conftest.py`` is skipped
- CLI: exit codes 0 / 1 / 2 and ``--json`` shape
- ratchet: per-rule counts on the real ``tests/`` tree must not rise
  above the baseline in ``tools/test_quality_baseline.json``
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration]


REPO_ROOT = Path(__file__).resolve().parent.parent
LINTER_PATH = REPO_ROOT / "tools" / "check_test_quality.py"


def _import_linter():
    spec = importlib.util.spec_from_file_location("check_test_quality", LINTER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    sys.modules["check_test_quality"] = module
    spec.loader.exec_module(module)
    return module


check_test_quality = _import_linter()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return path


def _scan(tmp_path: Path, *, min_severity: str = "low") -> list:
    return check_test_quality.check_tree(
        repo_root=tmp_path,
        scan_roots=[tmp_path],
        min_severity=min_severity,
    )


def _rule_ids(findings) -> set[str]:
    return {f.rule_id for f in findings}


# ---------------------------------------------------------------------------
# Positive cases
# ---------------------------------------------------------------------------


def test_detects_empty_test_with_pass(tmp_path: Path) -> None:
    _write(tmp_path, "test_a.py", "def test_x():\n    pass\n")
    rules = _rule_ids(_scan(tmp_path))
    assert "empty_test" in rules
    assert "no_assertion" not in rules  # collapsed: only one rule per function


def test_detects_empty_test_with_ellipsis(tmp_path: Path) -> None:
    _write(tmp_path, "test_a.py", "def test_x():\n    ...\n")
    assert "empty_test" in _rule_ids(_scan(tmp_path))


def test_detects_empty_test_with_docstring_only(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        '''
        def test_x():
            """Just a docstring, no assertions."""
        ''',
    )
    assert "empty_test" in _rule_ids(_scan(tmp_path))


def test_detects_no_assertion(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        def test_x():
            value = 1 + 1
            value += 1
        """,
    )
    assert "no_assertion" in _rule_ids(_scan(tmp_path))


def test_detects_xfail_without_reason(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        import pytest

        @pytest.mark.xfail()
        def test_x():
            assert False
        """,
    )
    rules = _rule_ids(_scan(tmp_path))
    assert "xfail_without_reason" in rules


def test_detects_skip_without_reason(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        import pytest

        @pytest.mark.skip()
        def test_x():
            assert True
        """,
    )
    assert "skip_without_reason" in _rule_ids(_scan(tmp_path))


def test_detects_skipif_without_reason(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        import sys
        import pytest

        @pytest.mark.skipif(sys.version_info < (3, 12))
        def test_x():
            assert True
        """,
    )
    assert "skip_without_reason" in _rule_ids(_scan(tmp_path))


def test_detects_async_test_smells(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        async def test_x():
            pass
        """,
    )
    assert "empty_test" in _rule_ids(_scan(tmp_path))


# ---------------------------------------------------------------------------
# Negative cases — these must NOT fire
# ---------------------------------------------------------------------------


def test_assert_statement_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        def test_x():
            assert 1 + 1 == 2
        """,
    )
    assert _scan(tmp_path) == []


def test_pytest_raises_with_block_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        import pytest

        def test_x():
            with pytest.raises(ValueError):
                raise ValueError("boom")
        """,
    )
    assert _scan(tmp_path) == []


def test_unittest_self_assert_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        import unittest

        class Cases(unittest.TestCase):
            def test_x(self):
                self.assertEqual(1 + 1, 2)
        """,
    )
    assert _scan(tmp_path) == []


def test_helper_call_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        def assert_double(x, y):
            assert y == x * 2

        def test_x():
            assert_double(2, 4)
        """,
    )
    assert _scan(tmp_path) == []


def test_pytest_approx_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        import pytest

        def test_x():
            assert 0.1 + 0.2 == pytest.approx(0.3)
        """,
    )
    assert _scan(tmp_path) == []


def test_xfail_with_reason_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        import pytest

        @pytest.mark.xfail(reason="upstream bug XYZ-123")
        def test_x():
            assert False
        """,
    )
    assert _scan(tmp_path) == []


def test_skip_with_reason_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        import pytest

        @pytest.mark.skip(reason="flaky on ARM")
        def test_x():
            assert True
        """,
    )
    assert _scan(tmp_path) == []


def test_test_ok_marker_on_def_line(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        def test_x():  # test-ok: smoke test, no behavior to assert
            import json  # noqa: F401
        """,
    )
    assert _scan(tmp_path) == []


def test_test_ok_marker_inside_body(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        def test_x():
            run_thing()  # test-ok: 'doesn't raise' is the contract
        """,
    )
    assert _scan(tmp_path) == []


def test_conftest_is_skipped(tmp_path: Path) -> None:
    _write(tmp_path, "conftest.py", "def test_x():\n    pass\n")
    assert _scan(tmp_path) == []


def test_non_test_file_is_skipped(tmp_path: Path) -> None:
    _write(tmp_path, "helpers.py", "def test_x():\n    pass\n")
    assert _scan(tmp_path) == []


def test_xunder_test_suffix_is_scanned(tmp_path: Path) -> None:
    _write(tmp_path, "thing_test.py", "def test_x():\n    pass\n")
    assert "empty_test" in _rule_ids(_scan(tmp_path))


def test_non_test_function_in_test_file_is_ignored(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        def helper():
            pass  # helper, not a test

        def test_x():
            assert helper() is None
        """,
    )
    assert _scan(tmp_path) == []


# ---------------------------------------------------------------------------
# Severity threshold
# ---------------------------------------------------------------------------


def test_min_severity_high_excludes_xfail(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "test_a.py",
        """
        import pytest

        @pytest.mark.xfail()
        def test_x():
            assert False
        """,
    )
    assert _scan(tmp_path, min_severity="high") == []
    assert "xfail_without_reason" in _rule_ids(_scan(tmp_path, min_severity="medium"))


# ---------------------------------------------------------------------------
# CLI surface
# ---------------------------------------------------------------------------


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(LINTER_PATH), *args],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )


def test_cli_exit_zero_on_clean_tree(tmp_path: Path) -> None:
    _write(tmp_path, "test_a.py", "def test_x():\n    assert 1\n")
    proc = _run_cli("--root", str(tmp_path), "--scan", str(tmp_path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ok" in proc.stdout


def test_cli_exit_one_on_findings(tmp_path: Path) -> None:
    _write(tmp_path, "test_a.py", "def test_x():\n    pass\n")
    proc = _run_cli("--root", str(tmp_path), "--scan", str(tmp_path))
    assert proc.returncode == 1
    assert "empty_test" in proc.stdout


def test_cli_json_output_shape(tmp_path: Path) -> None:
    _write(tmp_path, "test_a.py", "def test_x():\n    pass\n")
    proc = _run_cli(
        "--root", str(tmp_path), "--scan", str(tmp_path), "--json", "--min-severity", "low"
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert isinstance(payload, list)
    first = payload[0]
    assert set(first) == {"rule_id", "severity", "file", "line", "snippet", "fix_hint"}
    assert first["rule_id"] == "empty_test"
    assert first["severity"] == "high"


def test_cli_exit_two_on_missing_scan_root(tmp_path: Path) -> None:
    proc = _run_cli("--root", str(tmp_path), "--scan", str(tmp_path / "nope"))
    assert proc.returncode == 2
    assert "scan root not found" in proc.stderr


# ---------------------------------------------------------------------------
# Ratchet against recorded baseline on the real tests/ tree
# ---------------------------------------------------------------------------


BASELINE_PATH = REPO_ROOT / "tools" / "test_quality_baseline.json"


def test_real_tests_tree_does_not_regress_against_baseline() -> None:
    """New test smells must not push any rule above its baseline.

    To get the count down, add assertions, give skip/xfail a reason, or
    annotate the test with ``# test-ok: <reason>`` and lower the
    matching entry in ``tools/test_quality_baseline.json``. Never raise
    a baseline entry to silence this test.
    """
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))["counts"]
    findings = check_test_quality.check_tree(
        repo_root=REPO_ROOT,
        scan_roots=[REPO_ROOT / "tests"],
        min_severity="low",
    )
    actual: dict[str, int] = {}
    for f in findings:
        actual[f.rule_id] = actual.get(f.rule_id, 0) + 1

    regressions = {
        rule: (count, baseline.get(rule, 0))
        for rule, count in actual.items()
        if count > baseline.get(rule, 0)
    }
    assert not regressions, (
        "Test-quality regressions detected (rule: actual > baseline):\n  "
        + "\n  ".join(f"{r}: {a} > {b}" for r, (a, b) in regressions.items())
        + "\nRun `python tools/check_test_quality.py --min-severity low` "
        "to see the new findings."
    )
