#!/usr/bin/env python3
"""Schema migration / diff tool for contracts/runtime/.

Usage:
    python contracts/migrate.py                      # diff HEAD vs HEAD~1
    python contracts/migrate.py --base HEAD~3        # diff against specific git ref
    python contracts/migrate.py --output report.txt  # write report to file
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


CONTRACTS_DIR = Path(__file__).parent / "runtime"
LEGACY_CONTRACTS_DIR = Path(__file__).parent / "contextos"


# ---------------------------------------------------------------------------
# JSON Schema property-path extraction
# ---------------------------------------------------------------------------


def _extract_paths(schema: dict, prefix: str = "") -> dict[str, str]:
    """Recursively extract all property paths and their types from a JSON schema.

    Returns a mapping of dot-separated path → type string.
    """
    result: dict[str, str] = {}
    if not isinstance(schema, dict):
        return result

    type_val = schema.get("type", "unknown")
    if isinstance(type_val, list):
        type_str = "|".join(sorted(type_val))
    else:
        type_str = str(type_val)

    if prefix:
        result[prefix] = type_str

    props = schema.get("properties", {})
    if isinstance(props, dict):
        for key, sub_schema in props.items():
            child_prefix = f"{prefix}.{key}" if prefix else key
            result.update(_extract_paths(sub_schema, child_prefix))

    # Handle $defs / definitions
    for defs_key in ("$defs", "definitions"):
        defs = schema.get(defs_key, {})
        if isinstance(defs, dict):
            for def_name, def_schema in defs.items():
                child_prefix = f"$defs.{def_name}" if not prefix else f"{prefix}.$defs.{def_name}"
                result.update(_extract_paths(def_schema, child_prefix))

    # Handle oneOf / anyOf / allOf items (shallow: just first level properties)
    for combiner in ("oneOf", "anyOf", "allOf"):
        variants = schema.get(combiner, [])
        if isinstance(variants, list):
            for idx, variant in enumerate(variants):
                child_prefix = f"{prefix}.{combiner}[{idx}]" if prefix else f"{combiner}[{idx}]"
                result.update(_extract_paths(variant, child_prefix))

    return result


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _git_show(ref: str, path: Path) -> dict | None:
    """Return parsed JSON of *path* at git *ref*, or None if not available."""
    try:
        repo_root = Path(
            subprocess.check_output(
                ["git", "rev-parse", "--show-toplevel"],
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )
        rel = path.relative_to(repo_root)
    except (subprocess.CalledProcessError, ValueError):
        return None

    try:
        raw = subprocess.check_output(
            ["git", "show", f"{ref}:{rel}"],
            stderr=subprocess.DEVNULL,
        )
        return json.loads(raw.decode("utf-8"))
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return None


def _git_show_schema(ref: str, schema_path: Path) -> dict | None:
    """Load a schema from the current path or the pre-rename legacy path."""
    base_schema = _git_show(ref, schema_path)
    if base_schema is not None:
        return base_schema
    legacy_path = LEGACY_CONTRACTS_DIR / schema_path.name
    return _git_show(ref, legacy_path)


# ---------------------------------------------------------------------------
# Diff logic
# ---------------------------------------------------------------------------


def _diff_schemas(
    base_schema: dict,
    head_schema: dict,
    schema_name: str,
) -> list[str]:
    """Compare two schema dicts and return human-readable diff lines."""
    base_paths = _extract_paths(base_schema)
    head_paths = _extract_paths(head_schema)

    added = sorted(set(head_paths) - set(base_paths))
    removed = sorted(set(base_paths) - set(head_paths))
    changed = sorted(
        path for path in set(base_paths) & set(head_paths) if base_paths[path] != head_paths[path]
    )

    lines: list[str] = []
    if not added and not removed and not changed:
        lines.append("  [no changes]")
        return lines

    for path in added:
        lines.append(f"  + {path}: {head_paths[path]}")
    for path in removed:
        lines.append(f"  - {path}: {base_paths[path]}")
    for path in changed:
        lines.append(f"  ~ {path}: {base_paths[path]} → {head_paths[path]}")

    return lines


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def build_report(base_ref: str) -> str:
    schema_files = sorted(set(CONTRACTS_DIR.glob("*.json")))

    sections: list[str] = [
        "Schema Compatibility Report",
        f"Base ref: {base_ref}  →  HEAD",
        f"Contracts dir: {CONTRACTS_DIR}",
        "=" * 60,
        "",
    ]

    for schema_path in schema_files:
        sections.append(f"## {schema_path.name}")

        try:
            head_schema = json.loads(schema_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            sections.append(f"  ERROR reading HEAD version: {exc}")
            sections.append("")
            continue

        base_schema = _git_show_schema(base_ref, schema_path)
        if base_schema is None:
            sections.append(f"  (no prior version at {base_ref} — new schema)")
            sections.append("")
            continue

        diff_lines = _diff_schemas(base_schema, head_schema, schema_path.name)
        sections.extend(diff_lines)
        sections.append("")

    sections.append("=" * 60)
    sections.append("Legend: + added  - removed  ~ type changed")
    return "\n".join(sections)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Diff JSON schemas in contracts/runtime/ between git refs."
    )
    parser.add_argument(
        "--base",
        default="HEAD~1",
        help="Base git ref to compare against (default: HEAD~1)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Write report to this file instead of stdout",
    )
    args = parser.parse_args()

    report = build_report(args.base)

    if args.output:
        Path(args.output).write_text(report, encoding="utf-8")
        print(f"Report written to {args.output}", file=sys.stderr)
    else:
        print(report)


if __name__ == "__main__":
    main()
