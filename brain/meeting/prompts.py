"""System prompt accessors for the LLM-directed MeetingCopilotAgent."""

from __future__ import annotations

from brain.prompts import PromptStore

PROMPT_ID = "meeting.copilot.system"
_STORE = PromptStore(allow_overrides=False)


def get_system_prompt(*, prompt_store: PromptStore | None = None) -> str:
    return (prompt_store or _STORE).resolve(PROMPT_ID).text


SYSTEM_PROMPT = get_system_prompt()
