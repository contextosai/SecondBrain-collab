"""Generate the active skill reference page from SKILL.md frontmatter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from brain.skills.loader import scan_skill_roots
from brain.skills.models import SkillManifest


DEFAULT_SKILLS_REFERENCE = Path("docs/reference/skills.md")

HEADER = """# Skills Reference

_Auto-generated; do not hand-edit. Regenerate with `sb skills docs-write`._

SecondBrain skills are filesystem-backed `SKILL.md` bundles used as procedural
memory. The registry routes by frontmatter first, then loads body text and
linked `rules/` files only when a skill is selected.

"""


def build_skills_reference(manifests: Iterable[SkillManifest]) -> str:
    """Return a markdown reference page for *manifests*."""
    rows = sorted(manifests, key=lambda manifest: manifest.name)
    lines: list[str] = [HEADER]
    if not rows:
        lines.append("No skills were discovered.\n")
        return "".join(lines)

    lines.append("| Skill | Version | Trust | Safety | Description |\n")
    lines.append("| --- | --- | --- | --- | --- |\n")
    for manifest in rows:
        fm = manifest.frontmatter
        lines.append(
            "| "
            f"`{manifest.name}` | "
            f"{_cell(fm.version)} | "
            f"{_cell(fm.trust_level)} | "
            f"{_cell(fm.safety_class)} | "
            f"{_cell(manifest.description)} |\n"
        )

    for manifest in rows:
        fm = manifest.frontmatter
        lines.append(f"\n## `{manifest.name}`\n\n")
        lines.append(f"{manifest.description.strip()}\n\n")
        lines.append("| Field | Value |\n")
        lines.append("| --- | --- |\n")
        lines.append(f"| Version | `{_cell(fm.version)}` |\n")
        lines.append(f"| Trust level | `{_cell(fm.trust_level)}` |\n")
        lines.append(f"| Safety class | `{_cell(fm.safety_class)}` |\n")
        lines.append(f"| Required tools | {_inline_list(manifest.required_tools)} |\n")
        lines.append(f"| Triggers | {_inline_list(fm.triggers)} |\n")
        lines.append(f"| Negative triggers | {_inline_list(fm.negative_triggers)} |\n")
        lines.append(f"| Examples | {_inline_records(fm.examples)} |\n")
        lines.append(f"| Tests | {_inline_records(fm.tests)} |\n")
        if fm.performance:
            lines.append(f"| Performance | `{_json_compact(fm.performance)}` |\n")
        lines.append(f"| Path | `{_display_path(manifest.path)}` |\n")

    lines.append("\n")
    return "".join(lines)


def write_skills_reference(
    roots: Iterable[Path],
    *,
    output: Path = DEFAULT_SKILLS_REFERENCE,
) -> Path:
    """Scan *roots* and write the generated skills reference to *output*."""
    output = Path(output)
    manifests = scan_skill_roots([Path(root) for root in roots])
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(build_skills_reference(manifests), encoding="utf-8")
    return output


def _cell(value: Any) -> str:
    text = str(value or "").replace("\n", " ").strip()
    return text.replace("|", "\\|") or "-"


def _inline_list(values: Iterable[str]) -> str:
    rows = [f"`{_cell(value)}`" for value in values if str(value or "").strip()]
    return ", ".join(rows) if rows else "-"


def _inline_records(values: Iterable[dict[str, Any]]) -> str:
    rows: list[str] = []
    for value in values:
        if not isinstance(value, dict):
            rows.append(f"`{_cell(value)}`")
            continue
        if "command" in value:
            rows.append(f"`{_cell(value['command'])}`")
        elif "input" in value and "expected" in value:
            rows.append(f"{_cell(value['input'])} -> {_cell(value['expected'])}")
        elif "description" in value:
            rows.append(_cell(value["description"]))
        else:
            rows.append(f"`{_json_compact(value)}`")
    return "<br>".join(rows) if rows else "-"


def _json_compact(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()
