"""Strict validation for SKILL.md skill folders."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import yaml


class SkillValidationSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


@dataclass
class SkillValidationError:
    """Structured validation error with actionable message."""

    rule: str
    message: str
    severity: SkillValidationSeverity = SkillValidationSeverity.ERROR
    path: Path | None = None

    def __str__(self) -> str:
        prefix = f"[{self.severity.value}]"
        loc = f" ({self.path})" if self.path else ""
        return f"{prefix} {self.rule}: {self.message}{loc}"


_KEBAB_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_RESERVED_PREFIXES = ("claude", "anthropic")
_ANGLE_BRACKET_RE = re.compile(r"[<>]")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?$")
_TRUST_LEVELS = {"local", "reviewed", "trusted", "experimental", "deprecated"}
_SAFETY_CLASSES = {"read_only", "standard", "write", "network", "privileged", "destructive"}
_TRIGGER_TOKENS = re.compile(
    r"\b(use when|use this|trigger|invoke|run this|activate)\b",
    re.IGNORECASE,
)
_RULE_FILE_SUFFIXES = {".md", ".txt"}


def _is_kebab_case(name: str) -> bool:
    return bool(_KEBAB_RE.match(name))


def _check_angle_brackets(value: Any, field_name: str) -> list[SkillValidationError]:
    errors: list[SkillValidationError] = []
    text = str(value)
    if _ANGLE_BRACKET_RE.search(text):
        errors.append(
            SkillValidationError(
                rule="no-angle-brackets",
                message=f"Frontmatter field '{field_name}' must not contain '<' or '>'",
            )
        )
    return errors


def _check_frontmatter_values_recursive(
    data: dict[str, Any],
    prefix: str = "",
) -> list[SkillValidationError]:
    errors: list[SkillValidationError] = []
    for key, value in data.items():
        field_path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, str):
            errors.extend(_check_angle_brackets(value, field_path))
        elif isinstance(value, dict):
            errors.extend(_check_frontmatter_values_recursive(value, field_path))
        elif isinstance(value, list):
            for i, item in enumerate(value):
                if isinstance(item, str):
                    errors.extend(_check_angle_brackets(item, f"{field_path}[{i}]"))
    return errors


def _frontmatter_value(data: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in data:
            return data[name]
    return None


def _check_list_field(
    data: dict[str, Any],
    *names: str,
    path: Path,
) -> list[SkillValidationError]:
    value = _frontmatter_value(data, *names)
    if value is None:
        return []
    if isinstance(value, list):
        return []
    return [
        SkillValidationError(
            rule="field-type",
            message=f"Frontmatter field '{names[0]}' must be a list",
            path=path,
        )
    ]


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _check_rules_folder(folder: Path) -> list[SkillValidationError]:
    errors: list[SkillValidationError] = []
    rules_dir = folder / "rules"
    if not rules_dir.exists():
        return errors
    if not rules_dir.is_dir():
        return [
            SkillValidationError(
                rule="rules-directory",
                message="rules must be a directory when present",
                path=rules_dir,
            )
        ]

    try:
        skill_root = folder.resolve()
    except OSError:
        skill_root = folder

    for candidate in sorted(rules_dir.rglob("*")):
        if candidate.is_dir():
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            errors.append(
                SkillValidationError(
                    rule="rules-readable",
                    message="Rule file could not be resolved",
                    path=candidate,
                )
            )
            continue
        if not _is_within(resolved, skill_root):
            errors.append(
                SkillValidationError(
                    rule="rules-path-boundary",
                    message="Rule files must stay inside the skill folder",
                    path=candidate,
                )
            )
            continue
        if candidate.suffix.lower() not in _RULE_FILE_SUFFIXES:
            errors.append(
                SkillValidationError(
                    rule="rules-file-type",
                    message="Rule files should be markdown or plain text",
                    severity=SkillValidationSeverity.WARNING,
                    path=candidate,
                )
            )
    return errors


def parse_frontmatter_raw(
    skill_md_path: Path,
) -> tuple[dict[str, Any] | None, list[SkillValidationError]]:
    """Parse YAML frontmatter from a SKILL.md file.

    Returns (frontmatter_dict_or_None, errors).
    """
    errors: list[SkillValidationError] = []
    try:
        text = skill_md_path.read_text(encoding="utf-8")
    except Exception as exc:
        errors.append(
            SkillValidationError(
                rule="readable",
                message=f"Cannot read SKILL.md: {exc}",
                path=skill_md_path,
            )
        )
        return None, errors

    if not text.startswith("---"):
        errors.append(
            SkillValidationError(
                rule="frontmatter-delimiters",
                message="SKILL.md must start with YAML frontmatter delimited by '---'",
                path=skill_md_path,
            )
        )
        return None, errors

    try:
        end_idx = text.index("---", 3)
    except ValueError:
        errors.append(
            SkillValidationError(
                rule="frontmatter-delimiters",
                message="Missing closing '---' for YAML frontmatter",
                path=skill_md_path,
            )
        )
        return None, errors

    raw_yaml = text[3:end_idx].strip()
    try:
        fm = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        errors.append(
            SkillValidationError(
                rule="yaml-parse",
                message=f"Invalid YAML in frontmatter: {exc}",
                path=skill_md_path,
            )
        )
        return None, errors

    if not isinstance(fm, dict):
        errors.append(
            SkillValidationError(
                rule="frontmatter-type",
                message="Frontmatter must be a YAML mapping, got " + type(fm).__name__,
                path=skill_md_path,
            )
        )
        return None, errors

    return fm, errors


def validate_skill_folder(
    folder: Path,
    *,
    strict: bool = False,
) -> list[SkillValidationError]:
    """Validate a skill folder against all rules.

    Returns a list of validation errors (empty = valid).
    """
    errors: list[SkillValidationError] = []

    # Rule: folder must exist and be a directory
    if not folder.is_dir():
        errors.append(
            SkillValidationError(
                rule="is-directory",
                message=f"Skill path is not a directory: {folder}",
                path=folder,
            )
        )
        return errors

    # Rule: folder name must be kebab-case
    folder_name = folder.name
    if not _is_kebab_case(folder_name):
        errors.append(
            SkillValidationError(
                rule="folder-kebab-case",
                message=f"Folder name '{folder_name}' must be kebab-case (e.g. my-skill)",
                path=folder,
            )
        )

    # Rule: reserved name prefixes
    lower_name = folder_name.lower()
    for prefix in _RESERVED_PREFIXES:
        if lower_name.startswith(prefix):
            errors.append(
                SkillValidationError(
                    rule="reserved-name",
                    message=f"Skill name must not start with reserved prefix '{prefix}'",
                    path=folder,
                )
            )

    # Rule: SKILL.md must exist (case-sensitive)
    skill_md = folder / "SKILL.md"
    if not skill_md.exists():
        errors.append(
            SkillValidationError(
                rule="skill-md-required",
                message="Skill folder must contain a SKILL.md file (case-sensitive)",
                path=folder,
            )
        )
        return errors

    # Rule: no README.md in skill folder
    readme = folder / "README.md"
    if readme.exists():
        errors.append(
            SkillValidationError(
                rule="no-readme",
                message="Skill folder must not contain README.md (use SKILL.md instead)",
                path=folder,
                severity=SkillValidationSeverity.ERROR
                if strict
                else SkillValidationSeverity.WARNING,
            )
        )

    errors.extend(_check_rules_folder(folder))

    # Parse frontmatter
    fm_dict, parse_errors = parse_frontmatter_raw(skill_md)
    errors.extend(parse_errors)
    if fm_dict is None:
        return errors

    # Rule: required fields
    for req_field in ("name", "description"):
        if req_field not in fm_dict or not str(fm_dict[req_field]).strip():
            errors.append(
                SkillValidationError(
                    rule="required-field",
                    message=f"Frontmatter must include non-empty '{req_field}'",
                    path=skill_md,
                )
            )

    fm_name = str(fm_dict.get("name", "")).strip()

    # Rule: frontmatter name must be kebab-case
    if fm_name and not _is_kebab_case(fm_name):
        errors.append(
            SkillValidationError(
                rule="name-kebab-case",
                message=f"Frontmatter 'name' value '{fm_name}' must be kebab-case",
                path=skill_md,
            )
        )

    # Rule: frontmatter name must match folder name
    if fm_name and fm_name != folder_name:
        errors.append(
            SkillValidationError(
                rule="name-matches-folder",
                message=f"Frontmatter name '{fm_name}' must match folder name '{folder_name}'",
                path=skill_md,
            )
        )

    # Rule: reserved name in frontmatter
    if fm_name:
        for prefix in _RESERVED_PREFIXES:
            if fm_name.lower().startswith(prefix):
                errors.append(
                    SkillValidationError(
                        rule="reserved-name",
                        message=f"Frontmatter 'name' must not start with reserved prefix '{prefix}'",  # noqa: E501
                        path=skill_md,
                    )
                )

    # Rule: description max length
    fm_desc = str(fm_dict.get("description", ""))
    if len(fm_desc) > 1024:
        errors.append(
            SkillValidationError(
                rule="description-length",
                message=f"Description length {len(fm_desc)} exceeds max 1024 characters",
                path=skill_md,
            )
        )

    # Rule: no angle brackets in any frontmatter value
    errors.extend(_check_frontmatter_values_recursive(fm_dict))

    # Rule: governance metadata fields have predictable types and values
    errors.extend(_check_list_field(fm_dict, "allowed_tools", "allowed-tools", path=skill_md))
    errors.extend(_check_list_field(fm_dict, "required_tools", "required-tools", path=skill_md))
    errors.extend(_check_list_field(fm_dict, "examples", path=skill_md))
    errors.extend(_check_list_field(fm_dict, "tests", path=skill_md))

    performance = _frontmatter_value(fm_dict, "performance", "performance-stats")
    if performance is not None and not isinstance(performance, dict):
        errors.append(
            SkillValidationError(
                rule="field-type",
                message="Frontmatter field 'performance' must be a mapping",
                path=skill_md,
            )
        )

    trust_level = str(_frontmatter_value(fm_dict, "trust_level", "trust-level") or "local")
    if trust_level not in _TRUST_LEVELS:
        errors.append(
            SkillValidationError(
                rule="trust-level",
                message=f"trust_level must be one of {sorted(_TRUST_LEVELS)}",
                path=skill_md,
            )
        )

    safety_class = str(_frontmatter_value(fm_dict, "safety_class", "safety-class") or "standard")
    if safety_class not in _SAFETY_CLASSES:
        errors.append(
            SkillValidationError(
                rule="safety-class",
                message=f"safety_class must be one of {sorted(_SAFETY_CLASSES)}",
                path=skill_md,
            )
        )

    version = str(fm_dict.get("version", "") or "")
    if version and not _SEMVER_RE.match(version):
        errors.append(
            SkillValidationError(
                rule="version-format",
                message="version should use semver, for example 1.0.0",
                path=skill_md,
                severity=SkillValidationSeverity.WARNING,
            )
        )

    # Strict mode: description should contain trigger phrasing
    if strict and fm_desc:
        triggers = fm_dict.get("triggers", [])
        trigger_values = (
            [str(item).strip() for item in triggers if str(item).strip()]
            if isinstance(triggers, list)
            else []
        )
        if not _TRIGGER_TOKENS.search(fm_desc):
            if not trigger_values:
                errors.append(
                    SkillValidationError(
                        rule="description-trigger-hint",
                        message="Description should contain 'use when' / trigger phrasing, "
                        "or provide explicit 'triggers' list in frontmatter",
                        path=skill_md,
                        severity=SkillValidationSeverity.WARNING,
                    )
                )
        if len(trigger_values) < 2 or any(
            value.lower().startswith(("todo", "tbd")) or "TODO" in value for value in trigger_values
        ):
            errors.append(
                SkillValidationError(
                    rule="strict-trigger-guidance",
                    message="Strict skills should declare at least two concrete trigger phrases "
                    "without TODO placeholders",
                    path=skill_md,
                    severity=SkillValidationSeverity.WARNING,
                )
            )
        for field_name in ("version", "examples", "tests", "required_tools", "performance"):
            if field_name == "required_tools":
                present = _frontmatter_value(fm_dict, "required_tools", "required-tools")
            else:
                present = _frontmatter_value(fm_dict, field_name)
            if field_name == "version":
                field_declared = bool(str(present or "").strip())
            else:
                field_declared = present is not None
            if field_declared:
                continue
            errors.append(
                SkillValidationError(
                    rule=f"strict-{field_name}",
                    message=f"Strict skills should declare '{field_name}' for procedural memory governance",  # noqa: E501
                    path=skill_md,
                    severity=SkillValidationSeverity.WARNING,
                )
            )

    return errors
