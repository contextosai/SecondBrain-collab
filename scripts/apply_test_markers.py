"""Apply pytest markers to slow test files based on SLOW_TAIL_PLAN.json.

Uses ``ast`` to find the right insertion point — after the module
docstring, ``from __future__`` imports, and other top-level imports.
This handles multi-line ``from foo import (a, b, c)`` blocks correctly.

Idempotent: skips files that already declare the same (or stronger)
marker at module scope, and skips functions that already have an inline
``@pytest.mark.slow`` decorator.

A file already marked ``integration`` is *not* downgraded to ``slow``.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLAN_PATH = REPO / "tests" / "SLOW_TAIL_PLAN.json"


def _module_markers(body: str) -> set[str]:
    """Return the set of marker names attached to a module-level pytestmark.

    Parses via AST so multi-line list literals are handled correctly. A
    line-based scan misses cases like::

        pytestmark = [
            pytest.mark.skipif(...),
            pytest.mark.integration,
        ]

    where the line starting with ``pytestmark`` carries none of the marker
    names.
    """

    try:
        tree = ast.parse(body)
    except SyntaxError:
        return set()
    rx = re.compile(r"pytest\.mark\.(\w+)")
    out: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            continue
        try:
            src = ast.get_source_segment(body, node) or ""
        except Exception:
            src = ""
        out.update(rx.findall(src))
    return out


def _has_pytest_import(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "pytest":
                    return True
    return False


def _ensure_pytest_import(body: str, tree: ast.Module) -> tuple[str, ast.Module]:
    if _has_pytest_import(tree):
        return body, tree
    insert_line = 0
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            insert_line = node.end_lineno or node.lineno
    lines = body.splitlines(keepends=True)
    lines.insert(insert_line, "import pytest\n")
    new_body = "".join(lines)
    return new_body, ast.parse(new_body)


def _find_insertion_line(tree: ast.Module) -> int:
    """Return the (1-based) line number BEFORE which to insert pytestmark."""
    line = 1
    body = list(tree.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        line = max(line, (body[0].end_lineno or body[0].lineno) + 1)
    for node in body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            line = max(line, (node.end_lineno or node.lineno) + 1)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "pytestmark":
                    line = max(line, (node.end_lineno or node.lineno) + 1)
    return line


def _extend_pytestmark(body: str, marker: str) -> str | None:
    """Append ``pytest.mark.<marker>`` to an existing ``pytestmark`` list.

    Locates the assignment via AST so multi-line list literals are handled
    safely. Returns the modified body, the original body if the marker is
    already present, or ``None`` if no ``pytestmark`` assignment was found
    (caller will fall back to adding one).
    """

    try:
        tree = ast.parse(body)
    except SyntaxError:
        return None
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            continue
        value = node.value
        try:
            value_src = ast.get_source_segment(body, value) or ""
        except Exception:
            value_src = ""
        if f"pytest.mark.{marker}" in value_src:
            return body
        # Compute byte offsets for the value expression so we can splice
        # safely regardless of whether the list spans multiple lines.
        lines = body.splitlines(keepends=True)
        line_offsets = [0]
        for ln in lines:
            line_offsets.append(line_offsets[-1] + len(ln))
        start = line_offsets[value.lineno - 1] + value.col_offset
        end_line = value.end_lineno or value.lineno
        end_col = value.end_col_offset or 0
        end = line_offsets[end_line - 1] + end_col
        if isinstance(value, ast.List):
            inner = body[start + 1 : end - 1]
            trimmed = inner.rstrip()
            trailing_ws = inner[len(trimmed) :]
            sep = "" if trimmed.endswith(",") or not trimmed else ","
            new_value_src = f"[{trimmed}{sep} pytest.mark.{marker}{trailing_ws}]"
        else:
            new_value_src = f"[{value_src}, pytest.mark.{marker}]"
        return body[:start] + new_value_src + body[end:]
    return None


def _add_module_marker(path: Path, marker: str) -> str:
    original = path.read_text(encoding="utf-8")
    existing = _module_markers(original)
    if marker in existing:
        return "skipped"
    if marker == "slow" and "integration" in existing:
        return "skipped"
    extended = _extend_pytestmark(original, marker)
    if extended is not None:
        if extended != original:
            path.write_text(extended, encoding="utf-8")
            return "extended"
        return "skipped"
    try:
        tree = ast.parse(original)
    except SyntaxError:
        return "skipped"
    new_body, tree = _ensure_pytest_import(original, tree)
    insert_line = _find_insertion_line(tree)
    lines = new_body.splitlines(keepends=True)
    decl = f"\npytestmark = [pytest.mark.{marker}]\n"
    lines.insert(insert_line - 1 if insert_line >= 1 else 0, decl)
    path.write_text("".join(lines), encoding="utf-8")
    return "added"


def _add_inline_marker(path: Path, test_id: str) -> bool:
    file_part, test_name = test_id.split("::", 1)
    test_name = test_name.split("[", 1)[0]
    body = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(body)
    except SyntaxError:
        return False
    target = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == test_name:
            target = node
            break
    if target is None:
        return False
    for dec in target.decorator_list:
        try:
            src = ast.get_source_segment(body, dec) or ""
        except Exception:
            src = ""
        if "pytest.mark.slow" in src:
            return False
    body, _ = _ensure_pytest_import(body, tree)
    new_tree = ast.parse(body)
    target = None
    for node in ast.walk(new_tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == test_name:
            target = node
            break
    if target is None:
        return False
    line = target.decorator_list[0].lineno if target.decorator_list else target.lineno
    indent_match = re.match(r"^([ \t]*)", body.splitlines()[line - 1])
    indent = indent_match.group(1) if indent_match else ""
    lines = body.splitlines(keepends=True)
    lines.insert(line - 1, f"{indent}@pytest.mark.slow\n")
    path.write_text("".join(lines), encoding="utf-8")
    return True


def main() -> int:
    if not PLAN_PATH.exists():
        print(f"missing plan: {PLAN_PATH}", file=sys.stderr)
        return 2
    plan = json.loads(PLAN_PATH.read_text(encoding="utf-8"))

    counts = {"added": 0, "extended": 0, "skipped": 0, "missing": 0}

    for entry in plan["whole_file_slow"]:
        rel = entry["path"]
        marker = entry["marker"]
        path = REPO / rel
        if not path.exists():
            counts["missing"] += 1
            continue
        try:
            status = _add_module_marker(path, marker)
        except Exception as exc:
            print(f"  ERROR ({rel}): {exc}")
            status = "skipped"
        counts[status] += 1
        if status in ("added", "extended"):
            print(f"[{status:>8} {marker:>11}]  {rel}")

    inline_count = 0
    for entry in plan.get("individual_slow_tests", []):
        rel = entry["id"].split("::", 1)[0]
        path = REPO / rel
        if not path.exists():
            continue
        body = path.read_text(encoding="utf-8")
        if {"slow", "integration"} & _module_markers(body):
            continue
        if _add_inline_marker(path, entry["id"]):
            inline_count += 1

    print(
        f"summary: {counts['added']} added, {counts['extended']} extended, "
        f"{counts['skipped']} skipped, {counts['missing']} missing files; "
        f"{inline_count} inline markers"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
