from __future__ import annotations

from io import StringIO
from unittest.mock import MagicMock

from rich.console import Console

from brain.interactive_prompt import prompt_confirm, prompt_multiline, prompt_text


def _console() -> Console:
    return Console(file=StringIO(), force_terminal=False, color_system=None)


def test_prompt_text_fallback_required_reprompts(monkeypatch):
    monkeypatch.setattr("brain.interactive_prompt._can_use_prompt_toolkit", lambda: False)
    console = _console()
    answers = iter(["", "valid"])
    console.input = MagicMock(side_effect=lambda prompt="": next(answers))

    value = prompt_text(
        console=console,
        prompt="Value",
        required=True,
        history_name="test",
    )
    assert value == "valid"


def test_prompt_confirm_fallback_rejects_invalid_then_accepts(monkeypatch):
    monkeypatch.setattr("brain.interactive_prompt._can_use_prompt_toolkit", lambda: False)
    console = _console()
    answers = iter(["maybe", "y"])
    console.input = MagicMock(side_effect=lambda prompt="": next(answers))

    allowed = prompt_confirm(
        console=console,
        prompt="Proceed?",
        default=False,
        history_name="test",
    )
    assert allowed is True


def test_prompt_multiline_fallback_skip_token(monkeypatch):
    monkeypatch.setattr("brain.interactive_prompt._can_use_prompt_toolkit", lambda: False)
    console = _console()
    console.input = MagicMock(side_effect=lambda prompt="": "skip")

    value = prompt_multiline(
        console=console,
        prompt="Describe",
        skip_token="skip",
        history_name="test",
    )
    assert value == "skip"
