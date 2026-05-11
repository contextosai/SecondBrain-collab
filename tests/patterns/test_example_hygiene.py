"""Offline-safety checks for pattern examples and docs."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration]


ROOT = Path(__file__).resolve().parents[2]
SCANNED_PATHS = [
    ROOT / "examples" / "patterns",
    ROOT / "docs" / "reference" / "patterns",
    ROOT / "brain" / "patterns" / "README.md",
    ROOT / "brain" / "patterns" / "__init__.py",
]
BANNED_SNIPPETS = [
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "AnthropicMessagesProvider",
    "OpenAIResponsesProvider",
    'get_provider("anthropic")',
    'get_provider("openai")',
    "requests.get(",
    "openai.chat.completions.create",
    "--provider anthropic",
    "--provider openai",
]


def _iter_files():
    for path in SCANNED_PATHS:
        if path.is_file():
            yield path
            continue
        yield from sorted(
            child for child in path.rglob("*") if child.suffix in {".py", ".md"} and child.is_file()
        )


def test_patterns_examples_do_not_imply_live_provider_or_network_by_default():
    violations = []
    for path in _iter_files():
        text = path.read_text(encoding="utf-8")
        for snippet in BANNED_SNIPPETS:
            if snippet in text:
                violations.append(f"{path.relative_to(ROOT)}: {snippet}")

    assert not violations, "Pattern examples/docs must stay offline-safe:\n" + "\n".join(violations)
