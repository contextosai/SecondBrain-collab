"""Prompt templates for optional memory extraction/synthesis."""

from __future__ import annotations

from brain.prompts import PromptStore

_STORE = PromptStore(allow_overrides=False)


def extraction_prompt(turn_text: str) -> str:
    rendered = _STORE.render(
        "memory.extractor.messages",
        variables={"turn_payload_json": turn_text},
    )
    if rendered.rendered_messages:
        return rendered.rendered_messages[-1]["content"]
    return rendered.rendered_text or ""


def extraction_messages(turn_text: str) -> tuple[dict[str, str], ...]:
    rendered = _STORE.render(
        "memory.extractor.messages",
        variables={"turn_payload_json": turn_text},
    )
    return rendered.rendered_messages
