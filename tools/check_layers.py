"""Mechanical layer-boundary linter for SecondBrain.

Reads ``tools/layer_rules.toml`` for forbidden import edges, walks a source
tree, parses imports via ``ast``, and reports any violations as machine-
readable JSON. Designed to give agent-friendly output:

    {"rule_id": "...", "source": "...", "target": "...",
     "file": "brain/serve/foo.py", "line": 12, "fix_hint": "..."}

Exit codes:
    0   no violations
    1   one or more violations
    2   configuration / I/O error

CLI usage:
    python tools/check_layers.py [--rules tools/layer_rules.toml]
                                 [--root .] [--json]
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

try:  # 3.11+
    import tomllib  # type: ignore[import]
except ModuleNotFoundError:  # pragma: no cover - 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]


REPO_ROOT_DEFAULT = Path(__file__).resolve().parent.parent
RULES_PATH_DEFAULT = REPO_ROOT_DEFAULT / "tools" / "layer_rules.toml"


@dataclass(frozen=True)
class Rule:
    """A single forbidden-import edge declaration."""

    id: str
    description: str
    source: str
    targets: tuple[str, ...]
    fix_hint: str


@dataclass(frozen=True)
class Exception_:
    """A documented existing violation; new ones will still fail."""

    rule_id: str
    file: str  # repo-relative path, e.g. "brain/serve/payloads.py"
    target: str  # the imported module that's currently grandfathered in
    note: str  # short rationale + cleanup intent


@dataclass(frozen=True)
class Violation:
    """An import that crossed a forbidden edge."""

    rule_id: str
    source: str
    target: str
    file: str
    line: int
    fix_hint: str
    description: str

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "source": self.source,
            "target": self.target,
            "file": self.file,
            "line": self.line,
            "fix_hint": self.fix_hint,
            "description": self.description,
        }


def load_rules(path: Path) -> list[Rule]:
    """Parse the TOML rule file into structured Rule objects."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    rules: list[Rule] = []
    for entry in raw.get("rule", []):
        rules.append(
            Rule(
                id=str(entry["id"]),
                description=str(entry.get("description", "")),
                source=str(entry["source"]),
                targets=tuple(str(t) for t in entry["targets"]),
                fix_hint=str(entry.get("fix_hint", "")),
            )
        )
    return rules


def load_exceptions(path: Path) -> list[Exception_]:
    """Parse the [[exception]] entries from the same TOML file."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    out: list[Exception_] = []
    for entry in raw.get("exception", []):
        out.append(
            Exception_(
                rule_id=str(entry["rule_id"]),
                file=str(entry["file"]),
                target=str(entry["target"]),
                note=str(entry.get("note", "")),
            )
        )
    return out


def _is_excepted(violation: "Violation", exceptions: Sequence[Exception_]) -> bool:
    for exc in exceptions:
        if (
            exc.rule_id == violation.rule_id
            and exc.file == violation.file
            and exc.target == violation.target
        ):
            return True
    return False


def _module_for_file(repo_root: Path, file_path: Path) -> str:
    """Return the dotted module name for a Python file under *repo_root*."""
    rel = file_path.resolve().relative_to(repo_root)
    parts = list(rel.parts)
    if parts[-1] == "__init__.py":
        parts = parts[:-1]
    elif parts[-1].endswith(".py"):
        parts[-1] = parts[-1][:-3]
    return ".".join(parts)


def _imports_from_file(file_path: Path) -> list[tuple[str, int]]:
    """Yield (imported_module, lineno) tuples for a Python file."""
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    except (SyntaxError, OSError, UnicodeDecodeError):
        return []
    imports: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((alias.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                # Relative imports are within-package — out of scope for layer rules.
                continue
            if node.module:
                imports.append((node.module, node.lineno))
    return imports


def _module_in_package(module: str, package: str) -> bool:
    """True if *module* is *package* or any dotted descendant."""
    return module == package or module.startswith(package + ".")


def check_file(
    file_path: Path,
    *,
    repo_root: Path,
    rules: Sequence[Rule],
) -> list[Violation]:
    """Return any violations for a single file."""
    module_name = _module_for_file(repo_root, file_path)
    relevant = [r for r in rules if _module_in_package(module_name, r.source)]
    if not relevant:
        return []
    rel_path = str(file_path.resolve().relative_to(repo_root))
    out: list[Violation] = []
    for imported, line in _imports_from_file(file_path):
        for rule in relevant:
            for target in rule.targets:
                if _module_in_package(imported, target):
                    out.append(
                        Violation(
                            rule_id=rule.id,
                            source=module_name,
                            target=imported,
                            file=rel_path,
                            line=line,
                            fix_hint=rule.fix_hint,
                            description=rule.description,
                        )
                    )
    return out


def iter_python_files(roots: Iterable[Path]) -> Iterable[Path]:
    """Walk one or more roots, yielding every .py file (skipping caches/venvs)."""
    skip_segments = {"__pycache__", ".venv", "venv", ".tox", ".pytest_cache", "build", "dist"}
    for root in roots:
        for path in Path(root).rglob("*.py"):
            if any(part in skip_segments for part in path.parts):
                continue
            yield path


def check_tree(
    *,
    repo_root: Path,
    scan_roots: Sequence[Path],
    rules: Sequence[Rule],
    exceptions: Sequence[Exception_] = (),
) -> list[Violation]:
    """Scan multiple source roots, returning all unexcepted violations."""
    violations: list[Violation] = []
    for file_path in iter_python_files(scan_roots):
        for v in check_file(file_path, repo_root=repo_root, rules=rules):
            if not _is_excepted(v, exceptions):
                violations.append(v)
    return violations


def _format_human(violations: Sequence[Violation]) -> str:
    if not violations:
        return "ok: no layer-boundary violations"
    lines = [f"layer violations: {len(violations)}", ""]
    for v in violations:
        lines.append(f"  [{v.rule_id}] {v.file}:{v.line}")
        lines.append(f"      {v.source} → {v.target}")
        if v.description:
            lines.append(f"      reason: {v.description}")
        if v.fix_hint:
            lines.append(f"      fix:    {v.fix_hint}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Layer-boundary linter")
    parser.add_argument(
        "--rules",
        type=Path,
        default=RULES_PATH_DEFAULT,
        help="Path to layer_rules.toml",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT_DEFAULT,
        help="Repo root (modules are resolved relative to this)",
    )
    parser.add_argument(
        "--scan",
        type=Path,
        action="append",
        default=None,
        help="Source root to scan (repeatable; default: <root>/brain)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text")
    args = parser.parse_args(argv)

    repo_root = args.root.resolve()
    if not args.rules.is_file():
        print(f"error: rules file not found: {args.rules}", file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
        exceptions = load_exceptions(args.rules)
    except (KeyError, tomllib.TOMLDecodeError) as exc:
        print(f"error: invalid rules file: {exc}", file=sys.stderr)
        return 2

    scan_roots = [r.resolve() for r in (args.scan or [repo_root / "brain"])]
    violations = check_tree(
        repo_root=repo_root,
        scan_roots=scan_roots,
        rules=rules,
        exceptions=exceptions,
    )

    if args.json:
        print(json.dumps([v.to_dict() for v in violations], indent=2))
    else:
        print(_format_human(violations))
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
