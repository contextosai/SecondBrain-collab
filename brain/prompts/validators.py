"""Validation helpers for prompt rendering inputs."""

from __future__ import annotations

from typing import Any

from .models import PromptVariableSpec


def apply_defaults(
    variables: dict[str, Any] | None,
    variable_specs: list[PromptVariableSpec],
    prompt_defaults: dict[str, Any],
) -> dict[str, Any]:
    resolved = dict(prompt_defaults)
    for spec in variable_specs:
        if spec.default is not None and spec.name not in resolved:
            resolved[spec.name] = spec.default
    if variables:
        resolved.update(variables)
    return resolved


def validate_variables(
    variables: dict[str, Any],
    variable_specs: list[PromptVariableSpec],
) -> tuple[dict[str, Any], list[str]]:
    validated: dict[str, Any] = {}
    missing: list[str] = []
    spec_by_name = {spec.name: spec for spec in variable_specs}

    for spec in variable_specs:
        if spec.name not in variables:
            if spec.required:
                missing.append(spec.name)
            continue
        value = _coerce_value(variables[spec.name], spec.type)
        if spec.max_length is not None and len(_string_length(value)) > spec.max_length:
            raise ValueError(f"Variable {spec.name!r} exceeds max_length={spec.max_length}")
        if spec.allowed_values and value not in spec.allowed_values:
            raise ValueError(
                f"Variable {spec.name!r} must be one of {spec.allowed_values!r}; got {value!r}"
            )
        validated[spec.name] = value

    for key, value in variables.items():
        if key not in spec_by_name:
            validated[key] = value
    return validated, missing


def _coerce_value(value: Any, kind: str) -> Any:
    if kind == "str":
        return str(value)
    if kind == "int":
        return int(value)
    if kind == "float":
        return float(value)
    if kind == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "1", "yes", "on"}:
                return True
            if lowered in {"false", "0", "no", "off"}:
                return False
        raise ValueError(f"Cannot coerce {value!r} to bool")
    if kind == "json":
        return value
    if kind.startswith("list[") and kind.endswith("]"):
        if not isinstance(value, list):
            raise ValueError(f"Expected list for {kind}, got {type(value).__name__}")
        inner = kind[5:-1]
        return [_coerce_value(item, inner) for item in value]
    return value


def _string_length(value: Any) -> int:
    if value is None:
        return 0
    return len(str(value))
