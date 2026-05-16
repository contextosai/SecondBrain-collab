"""Tests for tools/check_silent_failures.py.

The linter detects three categories of silent-failure pattern:

* empty handler (``except: pass``)
* bare catchall (``except:`` or ``except BaseException:``)
* swallowed error with no telemetry and no re-raise

The contract enforced here:

- positive: each category fires on a minimal synthetic source file
- negative: handlers that log, re-raise, or carry ``# silent-ok`` do not fire
- CLI: exit codes 0/1/2 and ``--json`` output shape
- ratchet: per-rule counts on the real ``brain/`` tree must not rise above
  the recorded baseline in ``tools/silent_failures_baseline.json``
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
LINTER_PATH = REPO_ROOT / "tools" / "check_silent_failures.py"


def _import_linter():
    spec = importlib.util.spec_from_file_location("check_silent_failures", LINTER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    sys.modules["check_silent_failures"] = module
    spec.loader.exec_module(module)
    return module


check_silent_failures = _import_linter()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return path


def _scan(tmp_path: Path, *, min_severity: str = "low") -> list:
    return check_silent_failures.check_tree(
        repo_root=tmp_path,
        scan_roots=[tmp_path],
        min_severity=min_severity,
    )


def _rule_ids(findings) -> set[str]:
    return {f.rule_id for f in findings}


# ---------------------------------------------------------------------------
# Positive cases — each rule fires
# ---------------------------------------------------------------------------


def test_detects_empty_handler_with_pass(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except Exception:
                pass
        """,
    )
    findings = _scan(tmp_path)
    assert "empty_handler" in _rule_ids(findings)
    assert all(f.severity == "high" for f in findings if f.rule_id == "empty_handler")


def test_detects_empty_handler_with_ellipsis(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except ValueError:
                ...
        """,
    )
    assert "empty_handler" in _rule_ids(_scan(tmp_path))


def test_detects_bare_catchall(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        import logging
        log = logging.getLogger(__name__)

        def f():
            try:
                risky()
            except:  # noqa: E722
                log.error("boom")
        """,
    )
    rules = _rule_ids(_scan(tmp_path))
    assert "bare_catchall" in rules
    # Body logs, so no_log_no_raise must NOT fire.
    assert "no_log_no_raise" not in rules


def test_detects_base_exception_catchall(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except BaseException:
                raise
        """,
    )
    rules = _rule_ids(_scan(tmp_path))
    assert "bare_catchall" in rules
    # Body re-raises, so no_log_no_raise must NOT fire.
    assert "no_log_no_raise" not in rules


def test_detects_no_log_no_raise(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except ValueError:
                return None
        """,
    )
    findings = _scan(tmp_path)
    assert "no_log_no_raise" in _rule_ids(findings)
    assert all(f.severity == "medium" for f in findings if f.rule_id == "no_log_no_raise")


# ---------------------------------------------------------------------------
# Negative cases — these must NOT fire
# ---------------------------------------------------------------------------


def test_handler_that_reraises_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except ValueError as exc:
                raise RuntimeError("wrap") from exc
        """,
    )
    assert _scan(tmp_path) == []


def test_handler_that_logs_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        import logging
        logger = logging.getLogger(__name__)

        def f():
            try:
                risky()
            except ValueError:
                logger.exception("oh no")
                return None
        """,
    )
    assert _scan(tmp_path) == []


def test_handler_that_emits_event_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        def f(event_log):
            try:
                risky()
            except ValueError:
                event_log.record_event("risky_failed", {})
                return None
        """,
    )
    assert _scan(tmp_path) == []


def test_silent_ok_marker_suppresses_finding(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except Exception:  # silent-ok: best-effort cleanup
                pass
        """,
    )
    assert _scan(tmp_path) == []


def test_noqa_ble001_suppresses_bare_catchall(tmp_path: Path) -> None:
    """SB's existing ``# noqa: BLE001`` convention suppresses bare_catchall."""
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except BaseException as exc:  # noqa: BLE001 — isolation is intentional
                handle(exc)
                raise
        """,
    )
    assert _scan(tmp_path) == []


def test_noqa_ble001_does_not_suppress_empty_handler(tmp_path: Path) -> None:
    """Empty body is a separate concern; BLE001 should not silence it."""
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except BaseException:  # noqa: BLE001 — intentional
                pass
        """,
    )
    rules = _rule_ids(_scan(tmp_path))
    assert "bare_catchall" not in rules
    assert "empty_handler" in rules


def test_silent_ok_marker_inside_body(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except ValueError:
                return None  # silent-ok: caller handles
        """,
    )
    assert _scan(tmp_path) == []


def test_print_to_stderr_counts_as_telemetry(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        import sys

        def f():
            try:
                risky()
            except ValueError:
                print("oops", file=sys.stderr)
                return None
        """,
    )
    assert _scan(tmp_path) == []


def test_nested_raise_satisfies_reraise_check(tmp_path: Path) -> None:
    """A ``raise`` inside an ``if`` branch still counts as visible."""
    _write(
        tmp_path,
        "a.py",
        """
        def f(strict):
            try:
                risky()
            except ValueError:
                if strict:
                    raise
                return None
        """,
    )
    # The handler can fall through to ``return None`` without raising,
    # but the AST contains a Raise so we trust the author. Tracking
    # path-sensitive flow is out of scope.
    assert _scan(tmp_path) == []


# ---------------------------------------------------------------------------
# Severity threshold
# ---------------------------------------------------------------------------


def test_min_severity_filters_medium(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.py",
        """
        def f():
            try:
                risky()
            except ValueError:
                return None
        """,
    )
    high_only = _scan(tmp_path, min_severity="high")
    assert high_only == []
    medium_or_higher = _scan(tmp_path, min_severity="medium")
    assert "no_log_no_raise" in _rule_ids(medium_or_higher)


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
    _write(
        tmp_path,
        "ok.py",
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
    proc = _run_cli("--root", str(tmp_path), "--scan", str(tmp_path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ok" in proc.stdout


def test_cli_exit_one_on_findings(tmp_path: Path) -> None:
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
    proc = _run_cli("--root", str(tmp_path), "--scan", str(tmp_path))
    assert proc.returncode == 1
    assert "empty_handler" in proc.stdout


def test_cli_json_output_shape(tmp_path: Path) -> None:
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
    proc = _run_cli(
        "--root", str(tmp_path), "--scan", str(tmp_path), "--json", "--min-severity", "low"
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert isinstance(payload, list)
    assert payload
    first = payload[0]
    assert set(first) == {"rule_id", "severity", "file", "line", "snippet", "fix_hint"}
    assert first["rule_id"] == "empty_handler"
    assert first["severity"] == "high"


def test_cli_exit_two_on_missing_scan_root(tmp_path: Path) -> None:
    proc = _run_cli("--root", str(tmp_path), "--scan", str(tmp_path / "nope"))
    assert proc.returncode == 2
    assert "scan root not found" in proc.stderr


# ---------------------------------------------------------------------------
# Ratchet against recorded baseline on the real repo
# ---------------------------------------------------------------------------


BASELINE_PATH = REPO_ROOT / "tools" / "silent_failures_baseline.json"


def test_real_brain_tree_does_not_regress_against_baseline() -> None:
    """New silent-failure handlers must not push any rule above its baseline.

    To get the count down, fix offending handlers (add a logger call, raise
    a typed error, or annotate with ``# silent-ok: <reason>``) and lower
    the matching entry in ``tools/silent_failures_baseline.json``. Never
    raise a baseline entry to silence this test.
    """
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))["counts"]
    findings = check_silent_failures.check_tree(
        repo_root=REPO_ROOT,
        scan_roots=[REPO_ROOT / "brain"],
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
        "Silent-failure regressions detected (rule: actual > baseline):\n  "
        + "\n  ".join(f"{r}: {a} > {b}" for r, (a, b) in regressions.items())
        + "\nRun `python tools/check_silent_failures.py --min-severity low` "
        "to see the new findings."
    )
