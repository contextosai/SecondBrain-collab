"""Structured output utilities: JSON parsing with retry, stream event taxonomy,
and a shared print_result helper used by all CLI commands."""

from __future__ import annotations

import json
from enum import Enum
from typing import Any

from pydantic import BaseModel


class StreamEventType(str, Enum):
    SESSION_START = "session_start"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    TEXT_DELTA = "text_delta"
    THINKING_DELTA = "thinking_delta"
    PERMISSION_DENIAL = "permission_denial"
    BUDGET_EXCEEDED = "budget_exceeded"
    SESSION_END = "session_end"
    ERROR = "error"


class StreamEvent(BaseModel):
    type: StreamEventType
    data: dict[str, Any] = {}
    session_id: str = ""

    def to_ndjson(self) -> str:
        return json.dumps({"type": self.type, "session_id": self.session_id, **self.data})


def parse_with_retry(
    text: str,
    *,
    schema: type[BaseModel] | None = None,
    provider: Any = None,  # LLMProvider — used for correction call
    max_retries: int = 2,
    system_prompt: str = "Return valid JSON only.",
) -> dict[str, Any]:
    """Parse text as JSON, retrying with an LLM correction call on parse failure.

    If provider is None or all retries fail, raises ValueError with the last error.

    Steps:
    1. Try json.loads(text)
    2. If schema is provided, validate with schema.model_validate(data)
    3. On failure, if provider is not None: call provider.generate with a
       correction message asking it to fix the JSON
    4. Retry up to max_retries times
    5. If all fail, raise ValueError
    """
    last_err: Exception | None = None
    current = text

    for attempt in range(max_retries + 1):
        try:
            # Strip markdown code fences if present
            cleaned = current.strip()
            if cleaned.startswith("```"):
                lines = cleaned.split("\n")
                # Remove first and last fence lines
                cleaned = "\n".join(
                    line
                    for i, line in enumerate(lines)
                    if not (i == 0 and line.startswith("```"))
                    and not (i == len(lines) - 1 and line.strip() == "```")
                )
            data = json.loads(cleaned)
            if schema is not None:
                data = schema.model_validate(data).model_dump()
            return data
        except Exception as exc:
            last_err = exc
            if provider is None or attempt >= max_retries:
                break
            # Correction call
            try:
                correction_messages = [
                    {
                        "role": "user",
                        "content": (
                            f"The following text should be valid JSON but has an error: "
                            f"{exc}\n\nText:\n{current}\n\n"
                            "Please output the corrected JSON only, with no explanation."
                        ),
                    }
                ]
                result = provider.generate(correction_messages, [], tool_choice="none")
                # Extract text from result
                if hasattr(result, "text"):
                    current = result.text
                elif hasattr(result, "content"):
                    c = result.content
                    current = c if isinstance(c, str) else json.dumps(c)
            except Exception:
                break

    raise ValueError(f"Failed to parse JSON after {max_retries + 1} attempts: {last_err}")


def print_result(
    obj: Any,
    *,
    json_mode: bool = False,
    console: Any = None,
) -> None:
    """Shared helper: print obj as JSON (json_mode=True) or rich-formatted.

    obj can be a dict, Pydantic model, dataclass, list, or string.
    All CLI commands should use this instead of ad-hoc json.dumps().
    """
    from rich.console import Console as _Console

    _console = console
    if _console is None:
        try:
            from brain.cli._factory import console as _c

            _console = _c
        except ImportError:
            _console = _Console()

    if json_mode:
        if hasattr(obj, "model_dump"):
            data = obj.model_dump()
        elif hasattr(obj, "to_dict"):
            data = obj.to_dict()
        elif hasattr(obj, "__dataclass_fields__"):
            import dataclasses

            data = dataclasses.asdict(obj)
        else:
            data = obj
        import typer

        typer.echo(json.dumps(data, indent=2, default=str))
    else:
        if isinstance(obj, str):
            _console.print(obj)
        elif hasattr(obj, "model_dump"):
            from rich.pretty import Pretty

            _console.print(Pretty(obj.model_dump()))
        elif hasattr(obj, "__dataclass_fields__"):
            import dataclasses

            from rich.pretty import Pretty

            _console.print(Pretty(dataclasses.asdict(obj)))
        else:
            from rich.pretty import Pretty

            _console.print(Pretty(obj))
