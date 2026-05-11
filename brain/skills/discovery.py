"""Local skill-pack discovery for workspace and optional CODEX_HOME roots."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class SkillToolBinding:
    """Runtime-bindable skill tool alias metadata."""

    name: str
    use: str
    description: str = ""
    defaults: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "use": self.use,
            "description": self.description,
            "defaults": dict(self.defaults),
        }


@dataclass
class SkillRecord:
    """Discovered skill metadata."""

    name: str
    source_dir: Path
    description: str = ""
    tools: list[str] = field(default_factory=list)
    tool_bindings: list[SkillToolBinding] = field(default_factory=list)
    has_skill_md: bool = False
    has_skill_yaml: bool = False
    valid: bool = True
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source_dir": str(self.source_dir),
            "description": self.description,
            "tools": list(self.tools),
            "tool_bindings": [binding.to_dict() for binding in self.tool_bindings],
            "has_skill_md": self.has_skill_md,
            "has_skill_yaml": self.has_skill_yaml,
            "valid": self.valid,
            "errors": list(self.errors),
        }


def _parse_skill_md(skill_md: Path) -> tuple[str, str]:
    """Return (name_hint, description_hint) from a SKILL.md file."""
    try:
        text = skill_md.read_text(encoding="utf-8")
    except Exception:
        return "", ""
    lines = [line.strip() for line in text.splitlines()]
    name_hint = ""
    description_hint = ""
    for idx, line in enumerate(lines):
        if not line:
            continue
        if line.startswith("#"):
            name_hint = line.lstrip("#").strip()
            # Search first non-empty non-heading line after title.
            for tail in lines[idx + 1 :]:
                if tail and not tail.startswith("#"):
                    description_hint = tail
                    break
            break
        description_hint = line
        break
    return name_hint, description_hint


def _parse_skill_yaml(
    skill_yaml: Path,
) -> tuple[str, str, list[str], list[SkillToolBinding], list[str]]:
    """Return (name, description, tool_names, runtime_bindings, errors)."""
    try:
        payload = yaml.safe_load(skill_yaml.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        return "", "", [], [], [f"Invalid YAML: {exc}"]
    if not isinstance(payload, dict):
        return "", "", [], [], ["Invalid YAML: expected mapping/object"]
    name = str(payload.get("name", "")).strip()
    description = str(payload.get("description", "")).strip()
    raw_tools = payload.get("tools", [])
    if raw_tools is None:
        raw_tools = []
    tools: list[str] = []
    bindings: list[SkillToolBinding] = []
    errors: list[str] = []
    if isinstance(raw_tools, list):
        for item in raw_tools:
            if isinstance(item, str):
                tool_name = item.strip()
                if tool_name:
                    tools.append(tool_name)
                continue
            if isinstance(item, dict):
                tool_name = str(item.get("name", "")).strip()
                tool_use = str(item.get("use", "")).strip()
                if not tool_name:
                    errors.append("Invalid YAML: tool mapping missing 'name'")
                    continue
                if not tool_use:
                    errors.append(f"Invalid YAML: tool '{tool_name}' missing 'use'")
                    continue
                defaults = item.get("defaults") or {}
                if not isinstance(defaults, dict):
                    errors.append(f"Invalid YAML: tool '{tool_name}' defaults must be a mapping")
                    continue
                tools.append(tool_name)
                bindings.append(
                    SkillToolBinding(
                        name=tool_name,
                        use=tool_use,
                        description=str(item.get("description", "")).strip(),
                        defaults=defaults,
                    )
                )
                continue
            errors.append("Invalid YAML: tools items must be strings or objects")
    else:
        errors.append("Invalid YAML: 'tools' must be a list")
    return name, description, tools, bindings, errors


def resolve_skill_roots(
    roots: list[Path] | None,
    *,
    include_codex_home: bool = False,
    include_plugins: bool = True,
    cwd: Path | None = None,
) -> list[Path]:
    """Resolve/dedupe runtime skill roots preserving first occurrence order.

    When ``include_plugins=True`` (default), also includes roots registered by
    installed packages via the ``brain.skills`` entry-point group.
    """
    selected: list[Path] = []
    if roots:
        selected.extend(roots)
    else:
        selected.append((cwd or Path.cwd()) / "skills")

    if include_plugins:
        try:
            from brain.skills.entrypoints import get_plugin_skill_roots

            selected.extend(get_plugin_skill_roots())
        except Exception:  # noqa: BLE001
            pass

    if include_codex_home:
        codex_home = os.environ.get("CODEX_HOME")
        if codex_home:
            selected.append(Path(codex_home) / "skills")

    deduped: list[Path] = []
    seen: set[Path] = set()
    for root in selected:
        resolved = root.expanduser().resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        deduped.append(resolved)
    return deduped


def _parse_workflow_skill_md(md_path: Path) -> tuple[str, str]:
    """Return (name, description) from a workflow skill markdown file.

    Handles YAML frontmatter (name/description keys) and falls back to
    heading-based parsing for files without frontmatter.
    """
    try:
        text = md_path.read_text(encoding="utf-8")
    except Exception:
        return md_path.stem, ""

    # YAML frontmatter
    if text.startswith("---"):
        try:
            end = text.index("---", 3)
            frontmatter_text = text[3:end].strip()
            fm = yaml.safe_load(frontmatter_text) or {}
            if isinstance(fm, dict):
                name = str(fm.get("name", md_path.stem)).strip() or md_path.stem
                description = str(fm.get("description", "")).strip()
                return name, description
        except Exception:
            pass

    # Fall back to heading-based parsing
    return _parse_skill_md(md_path)


def load_workflow_skills(workflow_dir: Path | None = None) -> list[SkillRecord]:
    """Load workflow skill markdown files from brain/skills/workflow/."""
    base = workflow_dir or (Path(__file__).parent / "workflow")
    if not base.is_dir():
        return []
    skills = []
    for md_path in sorted(base.glob("*.md")):
        name_hint, desc_hint = _parse_workflow_skill_md(md_path)
        skills.append(
            SkillRecord(
                name=name_hint or md_path.stem,
                source_dir=base,
                description=desc_hint,
                has_skill_md=True,
            )
        )
    return skills


def discover_skills(roots: list[Path]) -> list[SkillRecord]:
    """Discover skill packs from provided root directories."""
    discovered: list[SkillRecord] = []
    seen_dirs: set[Path] = set()

    for root in roots:
        root = root.expanduser().resolve()
        if not root.exists() or not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            skill_md = child / "SKILL.md"
            skill_yaml = child / "skill.yaml"
            if not skill_md.exists() and not skill_yaml.exists():
                continue
            if child in seen_dirs:
                continue
            seen_dirs.add(child)

            has_skill_md = skill_md.exists()
            has_skill_yaml = skill_yaml.exists()
            yaml_name = ""
            yaml_desc = ""
            yaml_tools: list[str] = []
            yaml_bindings: list[SkillToolBinding] = []
            errors: list[str] = []
            if has_skill_yaml:
                yaml_name, yaml_desc, yaml_tools, yaml_bindings, yaml_errors = _parse_skill_yaml(
                    skill_yaml
                )
                errors.extend(yaml_errors)

            md_name = ""
            md_desc = ""
            if has_skill_md:
                md_name, md_desc = _parse_skill_md(skill_md)

            name = yaml_name or md_name or child.name
            description = yaml_desc or md_desc or ""
            valid = len(errors) == 0
            record = SkillRecord(
                name=name,
                source_dir=child,
                description=description,
                tools=yaml_tools,
                tool_bindings=yaml_bindings,
                has_skill_md=has_skill_md,
                has_skill_yaml=has_skill_yaml,
                valid=valid,
                errors=errors,
            )
            discovered.append(record)

    return discovered
