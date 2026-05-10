"""Helpers for prompt include expansion."""

from __future__ import annotations

from .models import PromptIncludeSpec, PromptMessageSpec, PromptSpec


def include_is_enabled(include: PromptIncludeSpec, variables: dict[str, object]) -> bool:
    if not include.when:
        return True
    return bool(variables.get(include.when))


def make_message_from_text(role: str, text: str) -> PromptMessageSpec:
    return PromptMessageSpec(role=role, content=text)


def prompt_to_debug_text(spec: PromptSpec) -> str:
    if spec.text is not None:
        return spec.text
    return "\n\n".join(f"[{msg.role}]\n{msg.content}" for msg in spec.messages)
