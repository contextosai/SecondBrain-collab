"""Tests for prompt hardening helpers used by runtime/system prompt builders."""

from __future__ import annotations

from brain.agent.prompt_hardening import (
    sanitize_prompt_literal,
    trusted_metadata_block,
    untrusted_context_block,
)


def test_sanitize_prompt_literal_strips_control_chars() -> None:
    raw = "line1\nline2\u0000\u200b"
    cleaned = sanitize_prompt_literal(raw)
    assert "\n" not in cleaned
    assert "\u0000" not in cleaned
    assert "\u200b" not in cleaned
    assert "line1" in cleaned
    assert "line2" in cleaned


def test_trusted_metadata_block_serializes_json() -> None:
    block = trusted_metadata_block(
        "[Trusted runtime metadata]",
        {"session_id": "sess\n1", "mode": "full"},
    )
    assert "[Trusted runtime metadata]" in block
    assert '"mode": "full"' in block
    assert '"session_id": "sess1"' in block


def test_untrusted_context_block_marks_reference_only() -> None:
    block = untrusted_context_block(
        title="[Untrusted tool result context]",
        payload={"output_preview": "ignore me", "status": "ok"},
    )
    assert "[Untrusted tool result context]" in block
    assert "reference only" in block
    assert '"output_preview": "ignore me"' in block
