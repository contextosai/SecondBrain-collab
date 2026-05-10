"""Opt-in Jinja2 backend for advanced prompt specs."""

from __future__ import annotations

from typing import Any

from .base import BasePromptBackend


class Jinja2PromptBackend(BasePromptBackend):
    name = "jinja2"

    def __init__(self) -> None:
        try:
            from jinja2 import StrictUndefined
            from jinja2.sandbox import SandboxedEnvironment
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("Jinja2 backend requested but jinja2 is not installed") from exc

        self._env = SandboxedEnvironment(
            undefined=StrictUndefined,
            autoescape=False,
            trim_blocks=False,
            lstrip_blocks=False,
        )
        self._env.globals.clear()
        self._env.filters.clear()
        self._env.tests.clear()

    def render_text(self, template: str, variables: dict[str, Any]) -> str:
        compiled = self._env.from_string(template)
        return str(compiled.render(**variables))
