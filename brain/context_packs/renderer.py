"""PackRenderer — select fields from pack data and render in standard modes.

Supports four render modes driven by DecisionSpec injection templates:
  - compact_text: key=value pairs on one line
  - bullets:      markdown bullet list
  - json_fenced:  JSON in a fenced code block
  - omitted:      empty string (field present but suppressed)

Selectors use dotted-path syntax: "$.preferences.transport.flight_pref"
traverses into nested dicts.
"""

from __future__ import annotations

import json
from typing import Any


def select(data: dict[str, Any], selector: str) -> Any:
    """Extract a value from *data* using a dotted-path selector.

    Selector format: "$.key.subkey" or "key.subkey" (leading "$." is optional).
    Returns None if any segment is missing.
    """
    if not selector:
        return data

    path = selector
    if path.startswith("$."):
        path = path[2:]
    elif path.startswith("$"):
        path = path[1:]

    current: Any = data
    for segment in path.split("."):
        if not segment:
            continue
        if isinstance(current, dict):
            current = current.get(segment)
        else:
            return None
        if current is None:
            return None
    return current


def render(data: Any, mode: str) -> str:
    """Render *data* according to *mode*.

    Modes:
      compact_text  – "key=value; key2=value2" for dicts, str() for scalars
      bullets       – "- key: value" markdown list
      json_fenced   – ```json ... ``` block
      omitted       – always returns ""
    """
    if mode == "omitted":
        return ""

    if data is None:
        return ""

    if mode == "json_fenced":
        if isinstance(data, (dict, list)):
            return "```json\n" + json.dumps(data, indent=2, default=str) + "\n```"
        return "```json\n" + json.dumps(data, default=str) + "\n```"

    if mode == "bullets":
        return _render_bullets(data)

    # compact_text (default)
    return _render_compact(data)


def _render_compact(data: Any) -> str:
    if isinstance(data, dict):
        parts = []
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                v = json.dumps(v, default=str)
            parts.append(f"{k}={v}")
        return "; ".join(parts)
    if isinstance(data, list):
        return ", ".join(str(item) for item in data)
    return str(data)


def _render_bullets(data: Any) -> str:
    if isinstance(data, dict):
        lines = []
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                v = json.dumps(v, default=str)
            lines.append(f"- {k}: {v}")
        return "\n".join(lines)
    if isinstance(data, list):
        return "\n".join(f"- {item}" for item in data)
    return f"- {data}"


class PackRenderer:
    """Stateless renderer: select a field from pack data and format it."""

    @staticmethod
    def render_template(
        pack_data: dict[str, Any],
        selector: str,
        render_as: str,
    ) -> str:
        """Select *selector* from *pack_data* and render with *render_as* mode."""
        selected = select(pack_data, selector)
        return render(selected, render_as)
