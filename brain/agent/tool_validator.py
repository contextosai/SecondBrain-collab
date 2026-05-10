"""Tool argument validator with self-repair support.

Before a tool call is executed the harness calls ``ToolArgValidator.validate()``.
On schema mismatch it returns a structured error that the harness injects back
into the message stream so the LLM can self-correct its arguments.

Validation rules (applied in order):
1. Required args present (from ToolSpec.args_schema)
2. Type coercion for obvious mismatches (str→int/float/bool)
3. Unknown / extra arg detection (warn only, not a hard failure)

The repair loop in AgentHarness caps retries at ``MAX_REPAIR_ATTEMPTS = 2``.

Usage::

    validator = ToolArgValidator(tool_registry)
    result = validator.validate(tool_call, spec)
    if not result.ok:
        # inject result.repair_message back into the message stream
        messages.append({"role": "tool", "tool_call_id": tc.id,
                         "content": result.repair_message})
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# Maximum self-repair rounds per tool call in a single turn
MAX_REPAIR_ATTEMPTS = 2

# String values that map to True/False for boolean coercion
_TRUE_VALUES = {"true", "1", "yes", "on"}
_FALSE_VALUES = {"false", "0", "no", "off"}


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass
class ValidationResult:
    """Outcome of validating a tool call's arguments."""

    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    coerced_args: dict[str, Any] | None = None  # args after coercion; None if unchanged

    @property
    def repair_message(self) -> str:
        """Tool-result payload to inject when validation fails."""
        lines = [
            "Tool call argument validation failed. Please correct your arguments and retry.",
            "",
            "Errors:",
        ]
        for err in self.errors:
            lines.append(f"  - {err}")
        if self.warnings:
            lines.append("")
            lines.append("Warnings (non-fatal):")
            for warn in self.warnings:
                lines.append(f"  - {warn}")
        return "\n".join(lines)

    @property
    def as_tool_result(self) -> dict[str, Any]:
        return {
            "error": "argument_validation_failed",
            "details": self.errors,
            "warnings": self.warnings,
            "hint": "Correct the listed argument errors and retry the tool call.",
        }


@dataclass(frozen=True)
class _SchemaArg:
    """Minimal arg descriptor adapted from provider-facing JSON Schema."""

    name: str
    type: str = "string"
    required: bool = True
    default: Any = None


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


class ToolArgValidator:
    """Validates ToolCall arguments against a ToolSpec before execution.

    Instantiate once and call ``validate()`` per tool call.
    """

    def __init__(self, registry: Any | None = None) -> None:
        """
        Args:
            registry: ToolRegistry or AgentToolRegistry instance (optional).
                      If provided, specs are looked up by tool name as fallback.
        """
        self._registry = registry

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def validate(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        spec: Any | None = None,
    ) -> ValidationResult:
        """Validate *arguments* for *tool_name* against *spec*.

        If *spec* is None, tries to look it up from the registry. If still
        unavailable, returns ok=True (unknown tools are not blocked).

        Returns:
            ValidationResult with ok=True if arguments are valid.
            When ok=False the caller should inject .as_tool_result into
            the message stream and let the LLM self-correct.
        """
        if spec is None:
            spec = self._lookup_spec(tool_name)

        if spec is None:
            # Unknown tool — cannot validate, pass through
            return ValidationResult(ok=True)

        args_schema = getattr(spec, "args_schema", None) or []
        if not args_schema:
            args_schema = _args_schema_from_parameters(getattr(spec, "parameters", None))
        if not args_schema:
            # Tool has no declared schema — treat as valid
            return ValidationResult(ok=True)

        errors: list[str] = []
        warnings: list[str] = []
        coerced = dict(arguments)

        for arg_def in args_schema:
            name = getattr(arg_def, "name", None)
            if not name:
                continue

            required = getattr(arg_def, "required", True)
            expected_type = getattr(arg_def, "type", "string") or "string"
            default = getattr(arg_def, "default", None)

            # --- Presence check ---
            if name not in coerced or coerced[name] is None:
                if required and default is None:
                    errors.append(f"Missing required argument '{name}' (expected {expected_type})")
                    continue
                if default is not None and name not in coerced:
                    coerced[name] = default
                continue

            val = coerced[name]

            # --- Type coercion / check ---
            coerced_val, type_error = _coerce(val, expected_type, name)
            if type_error:
                errors.append(type_error)
            elif coerced_val is not val:
                coerced[name] = coerced_val
                logger.debug("Coerced arg '%s': %r → %r", name, val, coerced_val)

        # --- Unknown args warning ---
        known_names = {getattr(a, "name", None) for a in args_schema if getattr(a, "name", None)}
        for arg_name in arguments:
            if arg_name not in known_names:
                warnings.append(f"Unknown argument '{arg_name}' — will be ignored by the tool")

        ok = len(errors) == 0
        return ValidationResult(
            ok=ok,
            errors=errors,
            warnings=warnings,
            coerced_args=coerced if coerced != arguments else None,
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _lookup_spec(self, tool_name: str) -> Any | None:
        if self._registry is None:
            return None
        # AgentToolRegistry has .tools dict
        tools_dict = getattr(self._registry, "tools", None)
        if isinstance(tools_dict, dict):
            return tools_dict.get(tool_name)
        # ToolRegistry has .get(tool_id)
        get_fn = getattr(self._registry, "get", None)
        if callable(get_fn):
            return get_fn(tool_name)
        return None


# ---------------------------------------------------------------------------
# Type coercion helpers
# ---------------------------------------------------------------------------


def _args_schema_from_parameters(parameters: Any) -> list[_SchemaArg]:
    """Adapt FunctionToolSpec.parameters JSON Schema to validator arg records."""
    if not isinstance(parameters, dict):
        return []
    properties = parameters.get("properties")
    if not isinstance(properties, dict):
        return []
    raw_required = parameters.get("required") or []
    required = {str(item) for item in raw_required} if isinstance(raw_required, list) else set()
    args: list[_SchemaArg] = []
    for raw_name, raw_config in properties.items():
        name = str(raw_name)
        config = raw_config if isinstance(raw_config, dict) else {}
        raw_type = config.get("type") or "string"
        if isinstance(raw_type, list):
            raw_type = next((item for item in raw_type if item != "null"), "string")
        args.append(
            _SchemaArg(
                name=name,
                type=str(raw_type or "string"),
                required=name in required,
                default=config.get("default"),
            )
        )
    return args


def _coerce(val: Any, expected_type: str, name: str) -> tuple[Any, str | None]:
    """Attempt to coerce *val* to *expected_type*.

    Returns (coerced_value, error_message). error_message is None on success.
    """
    t = expected_type.lower().strip()

    if t in ("string", "str"):
        if not isinstance(val, str):
            return str(val), None  # coerce to string silently
        return val, None

    if t in ("integer", "int"):
        if isinstance(val, int) and not isinstance(val, bool):
            return val, None
        if isinstance(val, float) and val == int(val):
            return int(val), None
        if isinstance(val, str):
            try:
                return int(val), None
            except ValueError:
                pass
        return val, f"Argument '{name}' must be an integer, got {type(val).__name__} ({val!r})"

    if t in ("number", "float"):
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val), None
        if isinstance(val, str):
            try:
                return float(val), None
            except ValueError:
                pass
        return val, f"Argument '{name}' must be a number, got {type(val).__name__} ({val!r})"

    if t in ("boolean", "bool"):
        if isinstance(val, bool):
            return val, None
        if isinstance(val, str):
            if val.lower() in _TRUE_VALUES:
                return True, None
            if val.lower() in _FALSE_VALUES:
                return False, None
        if isinstance(val, int):
            return bool(val), None
        return val, f"Argument '{name}' must be a boolean, got {type(val).__name__} ({val!r})"

    if t in ("array", "list"):
        if isinstance(val, list):
            return val, None
        if isinstance(val, str):
            # Try JSON parse
            import json

            try:
                parsed = json.loads(val)
                if isinstance(parsed, list):
                    return parsed, None
            except (json.JSONDecodeError, ValueError):
                pass
        return val, f"Argument '{name}' must be an array, got {type(val).__name__}"

    if t in ("object", "dict"):
        if isinstance(val, dict):
            return val, None
        if isinstance(val, str):
            import json

            try:
                parsed = json.loads(val)
                if isinstance(parsed, dict):
                    return parsed, None
            except (json.JSONDecodeError, ValueError):
                pass
        return val, f"Argument '{name}' must be an object/dict, got {type(val).__name__}"

    # Unknown type — pass through
    return val, None
