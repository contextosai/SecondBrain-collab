"""Versioned default prompt templates loaded from bundled prompt specs."""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib import resources

from .loader import load_prompt_specs


@dataclass(frozen=True)
class PromptDefinition:
    prompt_id: str
    version: str
    text: str
    tags: tuple[str, ...] = field(default_factory=tuple)


AGENT_PROFILE_PROMPT_IDS: dict[str, str] = {
    "default": "agent.profile.default",
    "coder": "agent.profile.coder",
    "execution": "agent.profile.execution",
    "researcher": "agent.profile.researcher",
    "workflow": "agent.profile.workflow",
    "pm": "agent.profile.pm",
    "travel": "agent.profile.travel",
}

MEETING_ADK_PROMPT_IDS: dict[str, str] = {
    "extractor_instruction": "meeting.adk.extractor.instruction",
    "verifier_instruction": "meeting.adk.verifier.instruction",
    "planner_instruction": "meeting.adk.planner.instruction",
    "notifier_instruction": "meeting.adk.notifier.instruction",
}


def _load_default_prompts() -> dict[str, PromptDefinition]:
    specs_root = resources.files("brain.prompts") / "specs"
    definitions: dict[str, PromptDefinition] = {}
    for spec, _source in load_prompt_specs(specs_root):
        if spec.text is None:
            continue
        if (
            spec.id not in AGENT_PROFILE_PROMPT_IDS.values()
            and spec.id not in MEETING_ADK_PROMPT_IDS.values()
        ):
            continue
        current = definitions.get(spec.id)
        if current is not None and _version_key(current.version) >= _version_key(spec.version):
            continue
        definitions[spec.id] = PromptDefinition(
            prompt_id=spec.id,
            version=spec.version,
            text=spec.text,
            tags=tuple(spec.tags),
        )
    return definitions


def _version_key(version: str) -> tuple[int, ...]:
    cleaned = version.lower().lstrip("v")
    parts: list[int] = []
    for token in cleaned.replace("-", ".").split("."):
        if token.isdigit():
            parts.append(int(token))
    return tuple(parts or [0])


DEFAULT_PROMPTS: dict[str, PromptDefinition] = _load_default_prompts()
