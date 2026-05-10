"""Shared interactive prompt helpers with prompt_toolkit enhancements.

These helpers provide richer pre-submit validation and multiline/editor input
flows while preserving a safe fallback to ``console.input`` in non-TTY
environments (tests, redirected stdin, CI).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

from rich.console import Console

try:  # pragma: no cover - exercised in integration/interactive usage
    from prompt_toolkit import PromptSession
    from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
    from prompt_toolkit.enums import EditingMode
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.validation import ValidationError, Validator

    _HAS_PROMPT_TOOLKIT = True
except ImportError:  # pragma: no cover
    _HAS_PROMPT_TOOLKIT = False


ValidationFn = Callable[[str], str | None]


def _can_use_prompt_toolkit() -> bool:
    return _HAS_PROMPT_TOOLKIT and sys.stdin.isatty()


def _history_path(name: str) -> Path:
    base = Path.home() / ".config" / "secondbrain"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{name}_history"


def _validate_value(
    value: str,
    *,
    required: bool,
    strip_value: bool,
    validator: ValidationFn | None,
) -> str | None:
    normalized = value.strip() if strip_value else value
    if required and not normalized:
        return "A value is required."
    if validator is None:
        return None
    return validator(normalized)


class _CallbackValidator(Validator):
    def __init__(
        self,
        *,
        required: bool,
        strip_value: bool,
        validator: ValidationFn | None,
    ) -> None:
        self._required = required
        self._strip_value = strip_value
        self._validator = validator

    def validate(self, document) -> None:
        message = _validate_value(
            document.text,
            required=self._required,
            strip_value=self._strip_value,
            validator=self._validator,
        )
        if message:
            raise ValidationError(message=message, cursor_position=len(document.text))


def prompt_text(
    *,
    console: Console,
    prompt: str,
    default: str | None = None,
    required: bool = False,
    validator: ValidationFn | None = None,
    history_name: str = "cli",
    strip_value: bool = True,
    allow_editor: bool = True,
) -> str:
    """Prompt for a single-line value with inline validation when possible."""

    if _can_use_prompt_toolkit():
        session = PromptSession(
            history=FileHistory(str(_history_path(history_name))),
            auto_suggest=AutoSuggestFromHistory(),
            editing_mode=EditingMode.EMACS,
        )
        result = session.prompt(
            f"{prompt}: ",
            default=default or "",
            validator=_CallbackValidator(
                required=required,
                strip_value=strip_value,
                validator=validator,
            ),
            validate_while_typing=True,
            complete_while_typing=False,
            enable_open_in_editor=allow_editor,
        )
        return result.strip() if strip_value else result

    while True:
        value = (
            console.input(f"{prompt}: ").strip() if strip_value else console.input(f"{prompt}: ")
        )
        if not value and default is not None:
            value = default
        message = _validate_value(
            value,
            required=required,
            strip_value=strip_value,
            validator=validator,
        )
        if message:
            console.print(f"[yellow]{message}[/yellow]")
            continue
        return value


def prompt_multiline(
    *,
    console: Console,
    prompt: str,
    default: str | None = None,
    required: bool = False,
    validator: ValidationFn | None = None,
    history_name: str = "cli_multiline",
    allow_editor: bool = True,
    skip_token: str | None = None,
) -> str:
    """Prompt for multi-line input with submit/edit affordances."""

    if _can_use_prompt_toolkit():
        key_bindings = KeyBindings()

        @key_bindings.add("escape", "enter")
        def _submit_multiline(event) -> None:
            event.current_buffer.validate_and_handle()

        session = PromptSession(
            history=FileHistory(str(_history_path(history_name))),
            auto_suggest=AutoSuggestFromHistory(),
            editing_mode=EditingMode.EMACS,
            key_bindings=key_bindings,
        )
        result = session.prompt(
            f"{prompt}\n> ",
            default=default or "",
            multiline=True,
            prompt_continuation=lambda width, line_number, is_soft_wrap: "... ",
            validator=_CallbackValidator(
                required=required,
                strip_value=False,
                validator=validator,
            ),
            validate_while_typing=True,
            complete_while_typing=False,
            enable_open_in_editor=allow_editor,
            bottom_toolbar=(
                "Enter newline | Alt+Enter submit | Ctrl-X Ctrl-E open editor"
                if allow_editor
                else "Enter newline | Alt+Enter submit"
            ),
        )
        return result

    console.print(f"{prompt}")
    console.print("[dim]Enter blank line to finish multi-line input.[/dim]")
    lines: list[str] = []
    while True:
        line = console.input("  ")
        if skip_token and line.strip().lower() == skip_token.lower() and not lines:
            return line.strip()
        if line == "":
            break
        lines.append(line.rstrip())
    if not lines and default is not None:
        lines = [default]
    result = "\n".join(lines)
    while True:
        message = _validate_value(
            result,
            required=required,
            strip_value=False,
            validator=validator,
        )
        if message:
            console.print(f"[yellow]{message}[/yellow]")
            lines = []
            while True:
                line = console.input("  ")
                if skip_token and line.strip().lower() == skip_token.lower() and not lines:
                    return line.strip()
                if line == "":
                    break
                lines.append(line.rstrip())
            result = "\n".join(lines)
            continue
        return result


def prompt_confirm(
    *,
    console: Console,
    prompt: str,
    default: bool = False,
    history_name: str = "confirm",
) -> bool:
    """Prompt for yes/no with strict pre-submit validation."""

    choices = {"y", "yes", "n", "no"}

    def _confirm_validator(value: str) -> str | None:
        lowered = value.lower()
        if lowered == "":
            return None
        if lowered in choices:
            return None
        return "Enter y/yes or n/no."

    suffix = "[Y/n]" if default else "[y/N]"
    raw = prompt_text(
        console=console,
        prompt=f"{prompt} {suffix}",
        default="",
        required=False,
        validator=_confirm_validator,
        history_name=history_name,
        strip_value=True,
    ).lower()
    if raw == "":
        return default
    return raw in {"y", "yes"}
