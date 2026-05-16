"""Static analyzer for test-quality smells in SecondBrain.

SecondBrain's CLAUDE.md says: "Tests must verify behavior and intent,
not just make code execute." This module flags pytest test functions
that satisfy the rule mechanically but fail it in spirit — empty
bodies, no assertions, ``xfail`` / ``skip`` without a stated reason.

Each finding is emitted as machine-readable JSON (same shape as
``brain/dev/silent_failures.py``)::

    {"rule_id": "no_assertion",
     "severity": "high",
     "file": "tests/test_foo.py",
     "line": 42,
     "snippet": "def test_bar() -> None:",
     "fix_hint": "..."}

Detected categories:

* ``empty_test``             — body is just ``pass`` / ``...`` / a single
                               docstring; the test asserts nothing
* ``no_assertion``           — body has no ``assert`` statement, no
                               ``pytest.raises`` / ``pytest.warns`` /
                               ``pytest.fail``, no unittest ``self.assert*``
                               call, no helper that looks like
                               ``assert_*`` / ``check_*`` / ``verify_*``,
                               and no ``approx`` comparison
* ``xfail_without_reason``   — ``@pytest.mark.xfail`` with no ``reason=``
* ``skip_without_reason``    — ``@pytest.mark.skip`` /
                               ``@pytest.mark.skipif`` with no ``reason=``

A test can be marked intentional with a ``# test-ok`` comment on the
``def`` line or anywhere in its body — useful for genuine smoke tests
("imports without crashing", "renders without raising") whose entire
purpose is the absence of an exception.

Conventions:

* Only ``test_*`` functions in files matching ``test_*.py`` /
  ``*_test.py`` are scanned.
* ``conftest.py`` is skipped (it holds fixtures, not tests).
* The analyzer is unit-pytest only; it does not understand custom
  collection plugins.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

REPO_ROOT_DEFAULT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE_PATH = REPO_ROOT_DEFAULT / "tools" / "test_quality_baseline.json"

SEVERITY_ORDER: Mapping[str, int] = {"low": 0, "medium": 1, "high": 2}

# Helper-call name patterns that are accepted as "this test asserts".
_ASSERT_HELPER_PREFIXES = ("assert_", "check_", "verify_", "expect_")

# Bare/attribute names that count as an assertion when called.
_ASSERT_HELPER_NAMES = frozenset(
    {
        # pytest
        "fail",
        "raises",
        "warns",
        "deprecated_call",
        "approx",
        # unittest (called via self.assertXxx)
        # — handled separately as attribute lookup with prefix "assert"
        # hamcrest / custom
        "assert_that",
    }
)


@dataclass(frozen=True)
class Finding:
    """A single test-quality suspicion."""

    rule_id: str
    severity: str  # "low" | "medium" | "high"
    file: str  # repo-relative
    line: int
    snippet: str
    fix_hint: str

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "file": self.file,
            "line": self.line,
            "snippet": self.snippet,
            "fix_hint": self.fix_hint,
        }


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------


def _is_test_function(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
        "test_"
    )


def _is_docstring_only(body: Sequence[ast.stmt]) -> bool:
    if len(body) != 1:
        return False
    node = body[0]
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _is_empty_body(body: Sequence[ast.stmt]) -> bool:
    """True if the body is ``pass`` / ``...`` / a lone docstring."""
    if not body:
        return True
    if _is_docstring_only(body):
        return True
    if len(body) == 1:
        node = body[0]
        if isinstance(node, ast.Pass):
            return True
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            if node.value.value is Ellipsis:
                return True
    # Allow a docstring followed by exactly one trivial statement.
    if len(body) == 2 and _is_docstring_only(body[:1]):
        node = body[1]
        if isinstance(node, ast.Pass):
            return True
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            if node.value.value is Ellipsis:
                return True
    return False


def _call_looks_like_assertion(call: ast.Call) -> bool:
    """True if ``call`` looks like an assertion / verification helper."""
    func = call.func
    if isinstance(func, ast.Name):
        if func.id in _ASSERT_HELPER_NAMES:
            return True
        if any(func.id.startswith(prefix) for prefix in _ASSERT_HELPER_PREFIXES):
            return True
        return False
    if isinstance(func, ast.Attribute):
        # Last segment: ``self.assertEqual`` -> "assertEqual";
        # ``pytest.raises`` -> "raises"; ``foo.assert_called_once`` ->
        # "assert_called_once".
        last = func.attr
        if last in _ASSERT_HELPER_NAMES:
            return True
        if last.startswith("assert"):  # unittest-style assertEqual, assertTrue, ...
            return True
        if any(last.startswith(prefix) for prefix in _ASSERT_HELPER_PREFIXES):
            return True
    return False


def _body_asserts(body: Sequence[ast.stmt]) -> bool:
    """True if any node in the body is an assertion or helper call."""
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Assert):
                return True
            if isinstance(node, ast.With):
                # ``with pytest.raises(X):`` style assertions live in
                # the context manager, not the body.
                for item in node.items:
                    if isinstance(item.context_expr, ast.Call) and _call_looks_like_assertion(
                        item.context_expr
                    ):
                        return True
            if isinstance(node, ast.AsyncWith):
                for item in node.items:
                    if isinstance(item.context_expr, ast.Call) and _call_looks_like_assertion(
                        item.context_expr
                    ):
                        return True
            if isinstance(node, ast.Call) and _call_looks_like_assertion(node):
                return True
    return False


def _decorator_calls(decorators: Sequence[ast.expr]) -> list[ast.Call]:
    """Return decorator nodes that are explicit ``Call``s (so we can read kwargs)."""
    return [d for d in decorators if isinstance(d, ast.Call)]


def _decorator_name(decorator: ast.expr) -> str:
    """Return a printable name for a decorator expression."""
    if isinstance(decorator, ast.Call):
        return _decorator_name(decorator.func)
    if isinstance(decorator, ast.Attribute):
        parts: list[str] = []
        node: ast.expr = decorator
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
        return ".".join(reversed(parts))
    if isinstance(decorator, ast.Name):
        return decorator.id
    return ""


def _decorator_has_reason(decorator: ast.Call) -> bool:
    """True if the decorator call carries a ``reason=`` kwarg."""
    for kw in decorator.keywords:
        if kw.arg == "reason":
            # Empty string ("") is still a reason — pytest accepts it
            # and the author has made an explicit choice.
            return True
    return False


def _function_lines(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[int]:
    """All line numbers covered by a function (decorators + signature + body).

    Uses ``end_lineno`` so the entire range is covered — important for
    long signatures that ruff wraps across multiple lines, since the
    ``# test-ok`` marker can land on the closing ``) -> ...:`` line.
    """
    start = min(
        (
            dec.lineno
            for dec in node.decorator_list
            if isinstance(getattr(dec, "lineno", None), int)
        ),
        default=node.lineno,
    )
    end_attr = getattr(node, "end_lineno", None)
    if not isinstance(end_attr, int):
        # Fallback (very old Python): walk every node we can see.
        lines: set[int] = {node.lineno}
        for sub in ast.walk(node):
            line = getattr(sub, "lineno", None)
            if isinstance(line, int):
                lines.add(line)
        return lines
    return set(range(start, end_attr + 1))


def _has_test_ok(node: ast.FunctionDef | ast.AsyncFunctionDef, source_lines: Sequence[str]) -> bool:
    """True if any line in the function carries a ``# test-ok`` marker."""
    for line_no in _function_lines(node):
        if 0 < line_no <= len(source_lines):
            if "# test-ok" in source_lines[line_no - 1]:
                return True
    return False


def _snippet_for(node: ast.AST, source_lines: Sequence[str]) -> str:
    line_no = getattr(node, "lineno", 0)
    if 0 < line_no <= len(source_lines):
        return source_lines[line_no - 1].strip()
    return ""


# ---------------------------------------------------------------------------
# Per-function rule evaluation
# ---------------------------------------------------------------------------


def _decorator_findings(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    file_rel: str,
    source_lines: Sequence[str],
) -> list[Finding]:
    """Flag ``@pytest.mark.xfail`` / ``skip`` without ``reason=``."""
    out: list[Finding] = []
    for dec in _decorator_calls(node.decorator_list):
        name = _decorator_name(dec)
        # We only care about pytest.mark.{xfail,skip,skipif}; treat
        # plain "mark.xfail" the same way for ``import pytest.mark``.
        last = name.rsplit(".", 1)[-1]
        if last in {"xfail", "skip", "skipif"} and "mark" in name:
            if _decorator_has_reason(dec):
                continue
            rule_id = "xfail_without_reason" if last == "xfail" else "skip_without_reason"
            snippet = _snippet_for(dec, source_lines)
            out.append(
                Finding(
                    rule_id=rule_id,
                    severity="medium",
                    file=file_rel,
                    line=dec.lineno,
                    snippet=snippet,
                    fix_hint=(
                        f"Pass reason='<why>' to @pytest.mark.{last} so the "
                        "intent survives the next reader (or annotate the "
                        "test with '# test-ok' if the marker is intentionally "
                        "unexplained)."
                    ),
                )
            )
    return out


def _findings_for_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    file_rel: str,
    source_lines: Sequence[str],
) -> list[Finding]:
    if _has_test_ok(node, source_lines):
        return []
    out: list[Finding] = []
    out.extend(_decorator_findings(node, file_rel=file_rel, source_lines=source_lines))

    if _is_empty_body(node.body):
        out.append(
            Finding(
                rule_id="empty_test",
                severity="high",
                file=file_rel,
                line=node.lineno,
                snippet=_snippet_for(node, source_lines),
                fix_hint=(
                    "Test body is empty (pass / ... / docstring only). Add "
                    "at least one assertion, or annotate the test with "
                    "'# test-ok' if a smoke run is the intended contract."
                ),
            )
        )
        # Empty implies no_assertion; only emit one rule per function.
        return out

    if not _body_asserts(node.body):
        out.append(
            Finding(
                rule_id="no_assertion",
                severity="high",
                file=file_rel,
                line=node.lineno,
                snippet=_snippet_for(node, source_lines),
                fix_hint=(
                    "Test has no assert / pytest.raises / assert_* helper / "
                    "self.assert* call. Add an explicit assertion that "
                    "captures the behavior under test, or mark with "
                    "'# test-ok' if 'runs without raising' is the contract."
                ),
            )
        )
    return out


# ---------------------------------------------------------------------------
# File / tree scanning
# ---------------------------------------------------------------------------


def _is_test_file(path: Path) -> bool:
    name = path.name
    if name == "conftest.py":
        return False
    return name.startswith("test_") or name.endswith("_test.py")


def check_file(file_path: Path, *, repo_root: Path) -> list[Finding]:
    """Return all findings for a single test file."""
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):  # silent-ok: skip unreadable files
        return []
    try:
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError:  # silent-ok: skip files the parser can't handle
        return []
    source_lines = source.splitlines()
    rel = str(file_path.resolve().relative_to(repo_root))
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if _is_test_function(node):
            findings.extend(
                _findings_for_function(
                    node,  # type: ignore[arg-type]
                    file_rel=rel,
                    source_lines=source_lines,
                )
            )
    return findings


def iter_test_files(roots: Iterable[Path]) -> Iterable[Path]:
    """Walk one or more roots, yielding pytest-style test files."""
    skip_segments = {
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".pytest_cache",
        "build",
        "dist",
        ".eggs",
        "node_modules",
    }
    for root in roots:
        for path in Path(root).rglob("*.py"):
            if any(part in skip_segments for part in path.parts):
                continue
            if any(part.endswith(".egg-info") for part in path.parts):
                continue
            if _is_test_file(path):
                yield path


def check_tree(
    *,
    repo_root: Path,
    scan_roots: Sequence[Path],
    min_severity: str = "low",
) -> list[Finding]:
    """Scan multiple roots and return findings >= ``min_severity``."""
    threshold = SEVERITY_ORDER.get(min_severity, 0)
    findings: list[Finding] = []
    for file_path in iter_test_files(scan_roots):
        for finding in check_file(file_path, repo_root=repo_root):
            if SEVERITY_ORDER.get(finding.severity, 0) >= threshold:
                findings.append(finding)
    findings.sort(key=lambda f: (f.file, f.line, f.rule_id))
    return findings


def count_by_rule(findings: Sequence[Finding]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.rule_id] = counts.get(f.rule_id, 0) + 1
    return counts


def load_baseline(path: Path = DEFAULT_BASELINE_PATH) -> dict[str, int]:
    """Return the per-rule baseline map from a baseline JSON file."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    counts = payload.get("counts", {})
    return {str(k): int(v) for k, v in counts.items()}


def regressions_against(
    findings: Sequence[Finding], baseline: Mapping[str, int]
) -> dict[str, tuple[int, int]]:
    actual = count_by_rule(findings)
    return {
        rule: (count, baseline.get(rule, 0))
        for rule, count in actual.items()
        if count > baseline.get(rule, 0)
    }


def _format_human(findings: Sequence[Finding]) -> str:
    if not findings:
        return "ok: no test-quality findings\n"
    counts = count_by_rule(findings)
    summary = ", ".join(f"{rid}={n}" for rid, n in sorted(counts.items()))
    lines = [f"test-quality findings: {len(findings)} ({summary})", ""]
    for f in findings:
        lines.append(f"  [{f.severity}/{f.rule_id}] {f.file}:{f.line}")
        if f.snippet:
            lines.append(f"      {f.snippet}")
        lines.append(f"      fix: {f.fix_hint}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """Argparse CLI used by ``tools/check_test_quality.py``."""
    parser = argparse.ArgumentParser(description="Test-quality linter")
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT_DEFAULT,
        help="Repo root (paths are reported relative to this)",
    )
    parser.add_argument(
        "--scan",
        type=Path,
        action="append",
        default=None,
        help="Source root to scan (repeatable; default: <root>/tests)",
    )
    parser.add_argument(
        "--min-severity",
        choices=("low", "medium", "high"),
        default="medium",
        help="Only report findings at or above this severity (default: medium)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text")
    args = parser.parse_args(argv)

    repo_root = args.root.resolve()
    scan_roots = [r.resolve() for r in (args.scan or [repo_root / "tests"])]
    for path in scan_roots:
        if not path.exists():
            print(f"error: scan root not found: {path}", file=sys.stderr)
            return 2

    findings = check_tree(
        repo_root=repo_root,
        scan_roots=scan_roots,
        min_severity=args.min_severity,
    )

    if args.json:
        print(json.dumps([f.to_dict() for f in findings], indent=2))
    else:
        print(_format_human(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
