"""Argument validation for capability contracts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


_TYPE_MAP: dict[str, tuple[type[Any], ...]] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "array": (list, tuple),
    "object": (dict,),
}


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)


def validate_arguments(
    args: dict[str, Any], constraints: dict[str, Any] | None
) -> ValidationResult:
    """Validate tool arguments against a lightweight constraints contract."""
    cfg = constraints or {}

    required = cfg.get("required")
    if isinstance(required, (list, tuple)):
        for key in required:
            if key not in args:
                return ValidationResult(False, f"Missing required argument: {key}", {"arg": key})

    for arg_name, rule in cfg.items():
        if arg_name in {"required", "$schema", "properties"}:
            continue
        if arg_name not in args:
            if isinstance(rule, dict) and bool(rule.get("required", False)):
                return ValidationResult(
                    False, f"Missing required argument: {arg_name}", {"arg": arg_name}
                )
            continue

        value = args[arg_name]
        if not isinstance(rule, dict):
            continue

        type_name = rule.get("type")
        if isinstance(type_name, str):
            expected = _TYPE_MAP.get(type_name)
            if expected is not None and not isinstance(value, expected):
                return ValidationResult(
                    False,
                    f"Argument {arg_name} has invalid type. Expected {type_name}.",
                    {"arg": arg_name, "expected": type_name},
                )

        pattern = rule.get("pattern")
        if pattern is not None:
            if not isinstance(value, str) or re.fullmatch(str(pattern), value) is None:
                return ValidationResult(
                    False,
                    f"Argument {arg_name} does not match required pattern.",
                    {"arg": arg_name, "pattern": str(pattern)},
                )

        minimum = rule.get("minimum")
        if minimum is not None:
            if not isinstance(value, (int, float)) or value < minimum:
                return ValidationResult(
                    False,
                    f"Argument {arg_name} must be >= {minimum}.",
                    {"arg": arg_name, "minimum": minimum},
                )

        maximum = rule.get("maximum")
        if maximum is not None:
            if not isinstance(value, (int, float)) or value > maximum:
                return ValidationResult(
                    False,
                    f"Argument {arg_name} must be <= {maximum}.",
                    {"arg": arg_name, "maximum": maximum},
                )

        enum = rule.get("enum")
        if isinstance(enum, (list, tuple, set)) and value not in enum:
            return ValidationResult(
                False,
                f"Argument {arg_name} must be one of allowed values.",
                {"arg": arg_name, "allowed": list(enum)},
            )

        allowlist = rule.get("fields_allowlist")
        if allowlist is not None:
            if not isinstance(value, (list, tuple)):
                return ValidationResult(
                    False,
                    f"Argument {arg_name} must be a list for allowlist enforcement.",
                    {"arg": arg_name},
                )
            invalid = [item for item in value if item not in allowlist]
            if invalid:
                return ValidationResult(
                    False,
                    f"Argument {arg_name} contains disallowed values.",
                    {"arg": arg_name, "disallowed": invalid},
                )

    return ValidationResult(True)
