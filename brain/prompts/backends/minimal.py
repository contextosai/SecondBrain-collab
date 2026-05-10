"""Minimal safe prompt backend."""

from __future__ import annotations

import json
import re
from typing import Any

from .base import BasePromptBackend

_VAR_PATTERN = re.compile(r"{{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*}}")


class MinimalPromptBackend(BasePromptBackend):
    name = "minimal"

    def render_text(self, template: str, variables: dict[str, Any]) -> str:
        def repl(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in variables:
                raise KeyError(key)
            return _stringify_value(variables[key])

        return _VAR_PATTERN.sub(repl, template)


def variables_used_in_text(template: str) -> list[str]:
    found: list[str] = []
    for match in _VAR_PATTERN.finditer(template):
        key = match.group(1)
        if key not in found:
            found.append(key)
    return found


def _stringify_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value)
    return json.dumps(value, ensure_ascii=True, sort_keys=True)
