"""Static analyzer for silent-failure patterns in SecondBrain.

SecondBrain's CLAUDE.md mandates "fail visibly". This module flags
``except`` handlers that swallow errors without telemetry or a re-raise.

Each finding is emitted as machine-readable JSON (matching the shape used
by ``tools/check_layers.py``) so it can be consumed by agents or CI::

    {"rule_id": "empty_handler",
     "severity": "high",
     "file": "brain/foo/bar.py",
     "line": 42,
     "snippet": "except Exception:",
     "fix_hint": "..."}

Detected categories (low-noise on purpose — three rules, not twenty):

* ``empty_handler``     — body is just ``pass`` or ``...``
* ``bare_catchall``     — bare ``except:`` or ``except BaseException:``
                          (swallows KeyboardInterrupt / SystemExit)
* ``no_log_no_raise``   — handler body has no telemetry call (logger /
                          warnings / event log / notifier) and never
                          re-raises; quietly returns or falls through

A handler can be marked intentional with a ``# silent-ok`` comment on
the ``except`` line or anywhere in the handler body. A bare-catchall
specifically can also be suppressed with ``# noqa: BLE001`` on the
``except`` line — that is SB's established convention for "broad except
is deliberate" and the linter respects it.

Entry points:

* :func:`check_tree` — programmatic API used by the CLI wrapper and tests
* :func:`load_baseline` / :func:`count_by_rule` — helpers for ratchet logic
* :func:`main` — argparse-driven CLI, re-exported via
  ``tools/check_silent_failures.py``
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
DEFAULT_BASELINE_PATH = REPO_ROOT_DEFAULT / "tools" / "silent_failures_baseline.json"

SEVERITY_ORDER: Mapping[str, int] = {"low": 0, "medium": 1, "high": 2}

# Attribute / function names that count as "this handler did something
# visible". Matched against the *last segment* of the call's attribute or
# the bare function name (e.g. ``logger.warning`` → "warning";
# ``record_event(...)`` → "record_event").
_TELEMETRY_NAMES = frozenset(
    {
        # logging
        "debug",
        "info",
        "warning",
        "warn",
        "error",
        "exception",
        "critical",
        "log",
        # stdlib warnings
        "warn_explicit",
        # observability / events
        "emit",
        "record",
        "record_event",
        "publish",
        "report",
        "alert",
        "notify",
        "audit",
        "trace",
        # user-visible
        "print",
        "echo",
    }
)

# Bare function/attribute names whose mere presence inside a handler
# also counts as visibility (assignment to a local that is clearly an
# event payload still needs an emit; we don't try to infer that).
_TELEMETRY_PREFIXES = ("log", "logger", "logging", "warnings", "console", "notifier")


@dataclass(frozen=True)
class Finding:
    """A single silent-failure suspicion."""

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


def _handler_type_name(handler: ast.ExceptHandler) -> str:
    """Return a printable representation of the caught exception type."""
    if handler.type is None:
        return "BaseException"  # bare except
    try:
        return ast.unparse(handler.type)
    except AttributeError:  # pragma: no cover - py<3.9 # silent-ok: best-effort fallback
        return "<expr>"


def _is_bare_catchall(handler: ast.ExceptHandler) -> bool:
    """True if this handler catches ``BaseException`` (or is bare)."""
    if handler.type is None:
        return True
    type_src = _handler_type_name(handler)
    return type_src.strip() in {"BaseException", "(BaseException,)"}


def _is_empty_body(body: Sequence[ast.stmt]) -> bool:
    """True if the handler body is just ``pass`` or a single ``...``."""
    if len(body) != 1:
        return False
    node = body[0]
    if isinstance(node, ast.Pass):
        return True
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
        return node.value.value is Ellipsis
    return False


def _body_reraises(body: Sequence[ast.stmt]) -> bool:
    """True if any statement in the handler (recursively) is ``raise``."""
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Raise):
                return True
    return False


def _call_emits_telemetry(call: ast.Call) -> bool:
    """True if ``call`` looks like a logging / event / notifier call."""
    func = call.func
    if isinstance(func, ast.Name):
        if func.id in _TELEMETRY_NAMES:
            return True
        if any(func.id.startswith(prefix) for prefix in _TELEMETRY_PREFIXES):
            return True
        return False
    if isinstance(func, ast.Attribute):
        # last segment, e.g. ``foo.bar.warning`` -> "warning"
        if func.attr in _TELEMETRY_NAMES:
            return True
        # leftmost name, e.g. ``logger.bind(...).info(...)`` -> "logger"
        node = func.value
        while isinstance(node, ast.Attribute):
            node = node.value
        if isinstance(node, ast.Name):
            name = node.id
            if any(name == p or name.startswith(p + "_") for p in _TELEMETRY_PREFIXES):
                return True
            if name in _TELEMETRY_NAMES:
                return True
    return False


def _body_emits_telemetry(body: Sequence[ast.stmt]) -> bool:
    """True if any call inside ``body`` looks like telemetry."""
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call) and _call_emits_telemetry(node):
                return True
    return False


def _handler_lines(handler: ast.ExceptHandler) -> set[int]:
    """All line numbers covered by an except handler (header + body)."""
    lines = {handler.lineno}
    for stmt in handler.body:
        for node in ast.walk(stmt):
            line = getattr(node, "lineno", None)
            if isinstance(line, int):
                lines.add(line)
    return lines


def _has_silent_ok(handler: ast.ExceptHandler, source_lines: Sequence[str]) -> bool:
    """True if any line in the handler carries a ``# silent-ok`` marker."""
    for line_no in _handler_lines(handler):
        # source_lines is 0-indexed; line_no is 1-indexed
        if 0 < line_no <= len(source_lines):
            if "# silent-ok" in source_lines[line_no - 1]:
                return True
    return False


def _has_intentional_broad_marker(handler: ast.ExceptHandler, source_lines: Sequence[str]) -> bool:
    """True if the except line carries ``# noqa: BLE001``.

    SB authors already use ``# noqa: BLE001`` as the project-wide
    convention for "this broad catch is deliberate" (see
    ``brain/kernel/events.py`` for the canonical example). Honor it as a
    suppressor for ``bare_catchall`` so the linter doesn't ask for a
    second annotation on top of the first.
    """
    line_no = handler.lineno
    if 0 < line_no <= len(source_lines):
        line = source_lines[line_no - 1]
        if "noqa" in line and "BLE001" in line:
            return True
    return False


def _snippet_for(handler: ast.ExceptHandler, source_lines: Sequence[str]) -> str:
    line_no = handler.lineno
    if 0 < line_no <= len(source_lines):
        return source_lines[line_no - 1].strip()
    return f"except {_handler_type_name(handler)}:"


def _findings_for_handler(
    handler: ast.ExceptHandler,
    *,
    file_rel: str,
    source_lines: Sequence[str],
) -> list[Finding]:
    """Return all findings produced by a single ``except`` handler."""
    if _has_silent_ok(handler, source_lines):
        return []
    snippet = _snippet_for(handler, source_lines)
    out: list[Finding] = []

    if _is_empty_body(handler.body):
        out.append(
            Finding(
                rule_id="empty_handler",
                severity="high",
                file=file_rel,
                line=handler.lineno,
                snippet=snippet,
                fix_hint=(
                    "Log via the module logger, raise a typed error, or "
                    "annotate the handler with '# silent-ok' if dropping "
                    "the exception is deliberate."
                ),
            )
        )
        # Empty body is by definition silent; no point also emitting
        # no_log_no_raise for the same handler.
        return out

    if _is_bare_catchall(handler) and not _has_intentional_broad_marker(handler, source_lines):
        out.append(
            Finding(
                rule_id="bare_catchall",
                severity="high",
                file=file_rel,
                line=handler.lineno,
                snippet=snippet,
                fix_hint=(
                    "Catch a specific exception (or 'Exception' rather "
                    "than 'BaseException') so KeyboardInterrupt / "
                    "SystemExit are not swallowed."
                ),
            )
        )

    reraises = _body_reraises(handler.body)
    emits = _body_emits_telemetry(handler.body)
    if not reraises and not emits:
        out.append(
            Finding(
                rule_id="no_log_no_raise",
                severity="medium",
                file=file_rel,
                line=handler.lineno,
                snippet=snippet,
                fix_hint=(
                    "Handler does not re-raise and emits no telemetry. "
                    "Add a logger call, raise a typed error, or mark "
                    "with '# silent-ok' if the swallow is intentional."
                ),
            )
        )
    return out


def check_file(file_path: Path, *, repo_root: Path) -> list[Finding]:
    """Return all findings for a single Python source file."""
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
        if isinstance(node, ast.ExceptHandler):
            findings.extend(_findings_for_handler(node, file_rel=rel, source_lines=source_lines))
    return findings


def iter_python_files(roots: Iterable[Path]) -> Iterable[Path]:
    """Walk one or more roots, yielding every .py file (skipping caches)."""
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
    for file_path in iter_python_files(scan_roots):
        for finding in check_file(file_path, repo_root=repo_root):
            if SEVERITY_ORDER.get(finding.severity, 0) >= threshold:
                findings.append(finding)
    findings.sort(key=lambda f: (f.file, f.line, f.rule_id))
    return findings


def count_by_rule(findings: Sequence[Finding]) -> dict[str, int]:
    """Return per-rule counts for a list of findings."""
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
    """Return ``{rule: (actual, baseline)}`` for rules that exceed baseline."""
    actual = count_by_rule(findings)
    return {
        rule: (count, baseline.get(rule, 0))
        for rule, count in actual.items()
        if count > baseline.get(rule, 0)
    }


def _format_human(findings: Sequence[Finding]) -> str:
    if not findings:
        return "ok: no silent-failure findings\n"
    counts = count_by_rule(findings)
    summary = ", ".join(f"{rid}={n}" for rid, n in sorted(counts.items()))
    lines = [f"silent-failure findings: {len(findings)} ({summary})", ""]
    for f in findings:
        lines.append(f"  [{f.severity}/{f.rule_id}] {f.file}:{f.line}")
        if f.snippet:
            lines.append(f"      {f.snippet}")
        lines.append(f"      fix: {f.fix_hint}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """Argparse CLI used by ``tools/check_silent_failures.py``."""
    parser = argparse.ArgumentParser(description="Silent-failure linter")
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
        help="Source root to scan (repeatable; default: <root>/brain)",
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
    scan_roots = [r.resolve() for r in (args.scan or [repo_root / "brain"])]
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
