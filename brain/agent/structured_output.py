"""Structured output enforcement for the agent harness.

Forces LLM responses to conform to a given JSON schema, using provider-native
mechanisms where available and falling back to prompt-based extraction + retry.

Provider strategies:
  - Anthropic  : synthetic "output_schema" tool + ``tool_choice: {type: tool}``
  - OpenAI     : ``response_format: {type: json_schema, json_schema: {...}}``
  - Fallback   : system prompt injection + JSON extraction + up to 3 retries

Usage::

    from brain.agent.structured_output import StructuredOutputEngine

    engine = StructuredOutputEngine(provider)
    result = engine.generate(
        messages=[{"role": "user", "content": "Extract action items from: ..."}],
        schema={
            "type": "object",
            "properties": {"items": {"type": "array", "items": {"type": "string"}}},
            "required": ["items"],
        },
        schema_name="action_items",
    )
    if result.ok:
        data = result.data  # validated dict
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

_SCHEMA_SYSTEM_TEMPLATE = (
    "You MUST respond with a single JSON object that conforms exactly to this schema:\n"
    "```json\n{schema}\n```\n"
    "Do NOT include any text outside the JSON object. "
    "Do NOT wrap it in markdown fences in your response."
)

_REPAIR_TEMPLATE = (
    "Your previous response was not valid JSON or did not match the required schema.\n"
    "Validation error: {error}\n"
    "Please try again. Respond ONLY with the JSON object."
)

# Maximum repair attempts before giving up
_MAX_ATTEMPTS = 3


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------


@dataclass
class StructuredOutputResult:
    """Result of a structured generation call."""

    data: dict[str, Any] | None
    raw_text: str
    attempts: int
    ok: bool
    error: str | None = None
    provider_strategy: str = "fallback"


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class StructuredOutputEngine:
    """Wraps any LLMProvider to produce JSON conforming to a schema.

    Selects the best strategy based on the provider name:
    - ``anthropic`` providers use a forced tool call (guaranteed JSON structure).
    - ``openai`` providers use ``response_format: json_schema``.
    - All others fall back to prompt injection + JSON extraction with retries.
    """

    def __init__(self, provider: Any) -> None:
        self._provider = provider

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def generate(
        self,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
        *,
        schema_name: str = "output",
        timeout_s: int = 60,
        tools: list[dict[str, Any]] | None = None,
    ) -> StructuredOutputResult:
        """Generate a response that validates against *schema*.

        Args:
            messages: Conversation history (same format as provider.generate).
            schema: JSON Schema dict describing the required output structure.
            schema_name: Logical name for the schema (used in tool name / error msgs).
            timeout_s: Provider timeout.
            tools: Additional tools the model may call before producing output.
                   Only honoured by the fallback strategy.

        Returns:
            StructuredOutputResult with .data populated on success.
        """
        provider_name = _provider_name(self._provider)

        if "anthropic" in provider_name:
            return self._anthropic_strategy(
                messages, schema, schema_name=schema_name, timeout_s=timeout_s
            )
        if "openai" in provider_name:
            return self._openai_strategy(
                messages, schema, schema_name=schema_name, timeout_s=timeout_s
            )
        return self._fallback_strategy(
            messages, schema, schema_name=schema_name, timeout_s=timeout_s, tools=tools or []
        )

    # ------------------------------------------------------------------
    # Anthropic: forced tool strategy
    # ------------------------------------------------------------------

    def _anthropic_strategy(
        self,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
        *,
        schema_name: str,
        timeout_s: int,
    ) -> StructuredOutputResult:
        """Use a synthetic tool + tool_choice to force structured JSON.

        Anthropic guarantees that when tool_choice selects a specific tool,
        the response will always be a tool_use block with the tool's input
        matching its input_schema. This gives us guaranteed JSON.
        """
        tool_name = f"produce_{_safe_name(schema_name)}"
        synthetic_tool = {
            "type": "function",
            "name": tool_name,
            "description": f"Produce a structured {schema_name} object.",
            "parameters": schema,
        }
        try:
            result = self._provider.generate(
                messages=messages,
                tools=[synthetic_tool],
                tool_choice=f"tool:{tool_name}",
                timeout_s=timeout_s,
            )
            # The model should have called the synthetic tool
            for tc in result.tool_calls:
                if tc.name == tool_name:
                    data = tc.arguments
                    return StructuredOutputResult(
                        data=data,
                        raw_text=json.dumps(data),
                        attempts=1,
                        ok=True,
                        provider_strategy="anthropic_tool",
                    )
            # Fallthrough: tool not called (shouldn't happen, but handle gracefully)
            return self._fallback_strategy(
                messages, schema, schema_name=schema_name, timeout_s=timeout_s
            )
        except Exception as exc:
            logger.debug("Anthropic structured output failed, falling back: %s", exc)
            return self._fallback_strategy(
                messages, schema, schema_name=schema_name, timeout_s=timeout_s
            )

    # ------------------------------------------------------------------
    # OpenAI: response_format strategy
    # ------------------------------------------------------------------

    def _openai_strategy(
        self,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
        *,
        schema_name: str,
        timeout_s: int,
    ) -> StructuredOutputResult:
        """Use response_format json_schema for guaranteed JSON.

        Passes the schema via a provider kwarg; falls back if the provider
        doesn't support it.
        """
        try:
            # Pass schema via generate() extra_kwargs if the provider supports it
            generate_fn = getattr(self._provider, "generate", None)
            if generate_fn is None:
                raise ValueError("Provider has no generate()")

            result = self._provider.generate(
                messages=messages,
                tools=[],
                tool_choice="none",
                timeout_s=timeout_s,
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": _safe_name(schema_name),
                        "schema": schema,
                        "strict": True,
                    },
                },
            )
            if result.text:
                data, error = _parse_json(result.text)
                if data is not None:
                    return StructuredOutputResult(
                        data=data,
                        raw_text=result.text,
                        attempts=1,
                        ok=True,
                        provider_strategy="openai_json_schema",
                    )
        except Exception as exc:
            logger.debug("OpenAI structured output failed, falling back: %s", exc)

        return self._fallback_strategy(
            messages, schema, schema_name=schema_name, timeout_s=timeout_s
        )

    # ------------------------------------------------------------------
    # Fallback: prompt injection + retry
    # ------------------------------------------------------------------

    def _fallback_strategy(
        self,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
        *,
        schema_name: str,
        timeout_s: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> StructuredOutputResult:
        """Inject schema into system prompt; extract and validate JSON from text."""
        schema_str = json.dumps(schema, indent=2)
        schema_instruction = _SCHEMA_SYSTEM_TEMPLATE.format(schema=schema_str)

        working_messages = list(messages)
        # Prepend schema instruction as a system message (before the last user turn)
        working_messages = _inject_before_last_user(working_messages, schema_instruction)

        last_error = ""
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                result = self._provider.generate(
                    messages=working_messages,
                    tools=tools or [],
                    tool_choice="none" if not tools else "auto",
                    timeout_s=timeout_s,
                )
                raw_text = result.text or ""
                data, parse_error = _parse_json(raw_text)

                if data is not None:
                    val_error = _validate_required_keys(data, schema)
                    if val_error is None:
                        return StructuredOutputResult(
                            data=data,
                            raw_text=raw_text,
                            attempts=attempt,
                            ok=True,
                            provider_strategy="fallback_prompt",
                        )
                    last_error = val_error
                else:
                    last_error = parse_error or "Could not parse JSON from response"

                # Inject repair message for next attempt
                if attempt < _MAX_ATTEMPTS:
                    working_messages.append({"role": "assistant", "content": raw_text})
                    working_messages.append(
                        {
                            "role": "user",
                            "content": _REPAIR_TEMPLATE.format(error=last_error),
                        }
                    )
            except Exception as exc:
                last_error = str(exc)
                logger.debug("Structured output attempt %d failed: %s", attempt, exc)

        return StructuredOutputResult(
            data=None,
            raw_text="",
            attempts=_MAX_ATTEMPTS,
            ok=False,
            error=last_error,
            provider_strategy="fallback_prompt",
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _provider_name(provider: Any) -> str:
    name = str(getattr(provider, "name", "") or "")
    # Also check class name
    cls_name = type(provider).__name__.lower()
    combined = (name + " " + cls_name).lower()
    return combined


def _safe_name(name: str) -> str:
    """Make a name safe for use as a tool/schema name."""
    return re.sub(r"[^a-zA-Z0-9_]", "_", name)[:64]


def _parse_json(text: str) -> tuple[dict | None, str | None]:
    """Extract and parse a JSON object from text. Returns (data, error)."""
    text = text.strip()
    if not text:
        return None, "Empty response"

    # Try direct parse first
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data, None
        return None, f"Expected JSON object, got {type(data).__name__}"
    except json.JSONDecodeError:
        pass

    # Try to extract JSON from markdown fences
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence_match:
        try:
            data = json.loads(fence_match.group(1))
            if isinstance(data, dict):
                return data, None
        except json.JSONDecodeError:
            pass

    # Try to find bare JSON object in text
    brace_match = re.search(r"\{.*\}", text, re.DOTALL)
    if brace_match:
        try:
            data = json.loads(brace_match.group(0))
            if isinstance(data, dict):
                return data, None
        except json.JSONDecodeError:
            pass

    return None, "No valid JSON object found in response"


def _validate_required_keys(data: dict, schema: dict) -> str | None:
    """Check that required fields from the schema are present. Returns error or None."""
    required = schema.get("required", [])
    missing = [k for k in required if k not in data]
    if missing:
        return f"Missing required fields: {missing}"
    # Check property types for simple scalar types
    props = schema.get("properties", {})
    for key, prop_schema in props.items():
        if key not in data:
            continue
        expected_type = prop_schema.get("type")
        val = data[key]
        if expected_type == "array" and not isinstance(val, list):
            return f"Field '{key}' must be an array, got {type(val).__name__}"
        if expected_type == "string" and not isinstance(val, str):
            return f"Field '{key}' must be a string, got {type(val).__name__}"
        if expected_type in ("integer", "number") and not isinstance(val, (int, float)):
            return f"Field '{key}' must be a number, got {type(val).__name__}"
        if expected_type == "boolean" and not isinstance(val, bool):
            return f"Field '{key}' must be a boolean, got {type(val).__name__}"
    return None


def _inject_before_last_user(
    messages: list[dict[str, Any]], instruction: str
) -> list[dict[str, Any]]:
    """Insert a system message immediately before the last user turn."""
    # Find last user message index
    last_user_idx = None
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            last_user_idx = i
            break

    schema_msg = {"role": "system", "content": instruction}
    if last_user_idx is None:
        return [schema_msg] + messages

    result = list(messages)
    result.insert(last_user_idx, schema_msg)
    return result
