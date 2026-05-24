"""Tool argument coercion + tool error sanitization.

Two small, defensive utilities for the boundary between LLM-emitted tool
calls and registered tool callables.

``coerce_tool_args``
    Some providers and (especially) smaller / quantized models routinely
    emit JSON values with the wrong primitive types. They send ``"42"``
    where the schema declares ``integer``, ``"true"`` where it declares
    ``boolean``, or a stringified JSON object where it declares ``object``.
    Without coercion these calls fail Pydantic validation or land at the
    tool callable as a ``str`` and explode with a ``TypeError``.

    ``coerce_tool_args`` walks an args dict against a schema (either a
    JSON-Schema-style ``properties`` dict or a SecondBrain
    ``ToolArgSchema`` list) and best-effort converts strings into the
    declared type. Unrecognised types pass through unchanged. The
    function is total — it never raises — and returns a *new* dict.

``sanitize_tool_error``
    Tool failure messages are frequently re-injected verbatim into the
    next model prompt. That creates a prompt-injection foothold: a
    crafted tool error can embed fake ``<tool_call>`` markers, fenced
    code blocks that the model interprets as instructions, or CDATA
    escapes that confuse downstream serializers. ``sanitize_tool_error``
    strips well-known markup spans and clamps message length so the
    error remains informative but inert.

These helpers are stand-alone and have no kernel side effects, so they
are safe to call from adapters (toolspec/MCP), the Runner, and chat
runtime alike.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Iterable, Mapping

logger = logging.getLogger(__name__)


__all__ = [
    "coerce_tool_args",
    "sanitize_tool_error",
    "MAX_TOOL_ERROR_CHARS",
]


# ---------------------------------------------------------------------------
# Argument coercion
# ---------------------------------------------------------------------------


_TRUE_TOKENS = frozenset({"true", "yes", "y", "1", "on"})
_FALSE_TOKENS = frozenset({"false", "no", "n", "0", "off"})

_NULL_TOKENS = frozenset({"null", "none", ""})


def _coerce_one(value: Any, declared_type: str) -> Any:
    """Best-effort coercion of *value* into ``declared_type``.

    Returns ``value`` unchanged when coercion is not safe. Never raises.
    """

    t = (declared_type or "").lower().strip()
    if not t or t == "any":
        return value

    # Already the right shape?
    if t in ("string", "str") and isinstance(value, str):
        return value
    if t in ("integer", "int") and isinstance(value, int) and not isinstance(value, bool):
        return value
    if t in ("number", "float") and isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    if t in ("boolean", "bool") and isinstance(value, bool):
        return value
    if t == "object" and isinstance(value, Mapping):
        return value
    if t == "array" and isinstance(value, (list, tuple)):
        return list(value)

    # String → ?
    if isinstance(value, str):
        stripped = value.strip()
        if t in ("integer", "int"):
            try:
                # accept "42", "+42", "-3", but not "42.5"
                return int(stripped)
            except ValueError:
                try:
                    f = float(stripped)
                    if f.is_integer():
                        return int(f)
                except ValueError:
                    return value
                return value
        if t in ("number", "float"):
            try:
                return float(stripped)
            except ValueError:
                return value
        if t in ("boolean", "bool"):
            low = stripped.lower()
            if low in _TRUE_TOKENS:
                return True
            if low in _FALSE_TOKENS:
                return False
            return value
        if t == "null":
            if stripped.lower() in _NULL_TOKENS:
                return None
            return value
        if t == "object":
            if not stripped:
                return {}
            try:
                parsed = json.loads(stripped)
            except (ValueError, TypeError):
                return value
            return parsed if isinstance(parsed, Mapping) else value
        if t == "array":
            if not stripped:
                return []
            try:
                parsed = json.loads(stripped)
            except (ValueError, TypeError):
                # Common LLM mistake: "a, b, c" instead of ["a","b","c"]
                if "," in stripped:
                    return [piece.strip() for piece in stripped.split(",") if piece.strip()]
                return value
            return parsed if isinstance(parsed, list) else value
        if t in ("string", "str"):
            return stripped

    # int/float coming in where string is expected — stringify
    if t in ("string", "str") and isinstance(value, (int, float, bool)):
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    return value


def _schema_to_type_map(schema: Any) -> dict[str, str]:
    """Normalise *schema* into ``{arg_name: declared_type}``.

    Accepts:
      * JSON-Schema-style dicts with ``{"properties": {name: {"type": ...}}}``
      * a flat ``{name: "type"}`` mapping
      * an iterable of objects exposing ``.name`` and ``.type`` attributes
        (e.g. SecondBrain ``ToolArgSchema``)
    """

    if not schema:
        return {}

    # JSON-Schema-shaped dict
    if isinstance(schema, Mapping):
        if "properties" in schema and isinstance(schema["properties"], Mapping):
            out: dict[str, str] = {}
            for name, prop in schema["properties"].items():
                if isinstance(prop, Mapping):
                    declared = prop.get("type")
                    if isinstance(declared, str):
                        out[str(name)] = declared
                    elif isinstance(declared, list) and declared:
                        # union types — pick first non-null
                        for entry in declared:
                            if isinstance(entry, str) and entry.lower() != "null":
                                out[str(name)] = entry
                                break
            return out
        # flat {name: "type"} fallback
        return {str(k): v for k, v in schema.items() if isinstance(v, str)}

    # iterable of arg schema objects
    if isinstance(schema, Iterable):
        out2: dict[str, str] = {}
        for item in schema:
            name = getattr(item, "name", None)
            typ = getattr(item, "type", None)
            if isinstance(name, str) and isinstance(typ, str):
                out2[name] = typ
        return out2

    return {}


def coerce_tool_args(
    args: Mapping[str, Any] | None,
    schema: Any,
) -> dict[str, Any]:
    """Coerce *args* values to the types declared in *schema*.

    Args:
        args: Tool-call arguments as emitted by the model. ``None`` is
            treated as an empty dict.
        schema: Argument schema. See :func:`_schema_to_type_map` for the
            accepted shapes.

    Returns:
        A new ``dict`` with coerced values. Unknown argument names pass
        through unchanged (the executor / Pydantic layer will reject them
        downstream if they're truly invalid).
    """

    if not args:
        return {}
    type_map = _schema_to_type_map(schema)
    if not type_map:
        return dict(args)

    coerced: dict[str, Any] = {}
    for key, value in args.items():
        declared = type_map.get(key)
        if declared is None:
            coerced[key] = value
            continue
        coerced[key] = _coerce_one(value, declared)
    return coerced


# ---------------------------------------------------------------------------
# Tool error sanitisation
# ---------------------------------------------------------------------------


MAX_TOOL_ERROR_CHARS = 2000

# Strip out structural markup that the downstream model could mis-interpret
# as instructions. Order matters: open/close tag pairs first (so we can drop
# the whole region), then bare tags, then code fences and CDATA wrappers.
_TOOL_CALL_PAIR = re.compile(
    r"<\s*tool_call\b[^>]*>.*?<\s*/\s*tool_call\s*>", re.DOTALL | re.IGNORECASE
)
_TOOL_RESPONSE_PAIR = re.compile(
    r"<\s*tool_response\b[^>]*>.*?<\s*/\s*tool_response\s*>", re.DOTALL | re.IGNORECASE
)
_SYSTEM_PAIR = re.compile(r"<\s*system\b[^>]*>.*?<\s*/\s*system\s*>", re.DOTALL | re.IGNORECASE)
_BARE_TAGS = re.compile(
    r"<\s*/?\s*(?:tool_call|tool_response|system|assistant|user|im_start|im_end)\b[^>]*>",
    re.IGNORECASE,
)
_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.DOTALL)
_TRIPLE_FENCE = re.compile(r"```+")


def sanitize_tool_error(message: Any, *, max_chars: int = MAX_TOOL_ERROR_CHARS) -> str:
    """Return a defanged version of *message* suitable for model re-injection.

    - Coerces non-strings to ``str``.
    - Strips ``<tool_call>...</tool_call>``, ``<tool_response>...</tool_response>``,
      ``<system>...</system>`` regions entirely (content + tags).
    - Strips bare role/protocol tags (``<im_start>``, ``</assistant>``, etc.).
    - Unwraps ``<![CDATA[...]]>`` keeping inner text.
    - Replaces triple-backtick fences with single backticks so the model
      cannot be tricked into closing the assistant code block.
    - Collapses excessive whitespace and clamps to ``max_chars``.

    Empty / null inputs return an empty string. Never raises.
    """

    if message is None:
        return ""
    if not isinstance(message, str):
        try:
            message = str(message)
        except Exception:  # noqa: BLE001  # silent-ok: best-effort sanitiser
            return ""

    text = message
    text = _TOOL_CALL_PAIR.sub(" ", text)
    text = _TOOL_RESPONSE_PAIR.sub(" ", text)
    text = _SYSTEM_PAIR.sub(" ", text)
    text = _BARE_TAGS.sub(" ", text)
    text = _CDATA.sub(lambda m: m.group(1), text)
    text = _TRIPLE_FENCE.sub("`", text)

    # Collapse whitespace runs but preserve newlines (helpful for tracebacks).
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if max_chars > 0 and len(text) > max_chars:
        head = text[: max_chars - 30].rstrip()
        text = f"{head}… [truncated for safety]"
    return text
