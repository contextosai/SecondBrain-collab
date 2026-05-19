"""Provider-neutral helpers for serialising :class:`RunItem` transcripts.

Provider message shapes diverge enough that adapter code keeps
re-implementing the same translations: turn user/assistant items into
Anthropic ``messages`` blocks, into OpenAI ``messages`` objects, parse
provider responses back into a kernel-side :class:`ModelReply`. This
module gives small reference helpers each adapter can use as a
starting point.

The helpers are intentionally lossy in known, documented ways:

* **Anthropic** distinguishes assistant text and tool-use content
  blocks within a single message. The serialiser groups consecutive
  same-role items into one block list per role transition.
* **OpenAI Chat Completions** uses one message object per turn with
  ``tool_calls`` on assistant messages and ``tool`` role messages for
  outputs. The serialiser maps ToolCallItem→assistant tool_calls and
  ToolOutputItem→tool role.
* Both serialisers skip :class:`HandoffItem` and :class:`GuardrailItem`
  (bookkeeping items the model doesn't need to see).

The parsers go the other way — given a raw provider response dict,
extract content, tool calls, usage, and finish reason into a
:class:`ModelReply`. Adapters can subclass or wrap these to layer in
provider-specific quirks (cache hits, vendor-specific finish reasons,
reasoning blocks).

Example::

    from brain.kernel.message_serializer import items_to_anthropic_messages

    msgs = items_to_anthropic_messages(items)
    response = await anthropic.messages.create(model=..., messages=msgs)
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from brain.kernel.items import (
    MessageItem,
    RunItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
)
from brain.kernel.runner import ModelReply, ModelToolCall
from brain.kernel.usage import Usage

__all__ = [
    "items_to_anthropic_messages",
    "items_to_openai_messages",
    "parse_anthropic_response_to_reply",
    "parse_openai_response_to_reply",
]


# ---------------------------------------------------------------------------
# Anthropic
# ---------------------------------------------------------------------------


def items_to_anthropic_messages(items: list[RunItem]) -> list[dict[str, Any]]:
    """Convert a kernel transcript into Anthropic-style messages.

    Returns a list of ``{"role": "user"|"assistant", "content": [...]}``
    objects. System messages are *not* included — Anthropic takes them
    as a separate top-level ``system`` parameter; pull them out
    yourself via :func:`brain.kernel.items.filter_items`.
    """
    out: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, UserMessageItem):
            out.append({"role": "user", "content": [{"type": "text", "text": item.content}]})
        elif isinstance(item, MessageItem):
            if item.role == "system":
                continue  # carried separately at the API boundary
            out.append({"role": "assistant", "content": [{"type": "text", "text": item.content}]})
        elif isinstance(item, ToolCallItem):
            out.append(
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": item.call_id or "",
                            "name": item.tool_name,
                            "input": dict(item.arguments),
                        }
                    ],
                }
            )
        elif isinstance(item, ToolOutputItem):
            content_block = {
                "type": "tool_result",
                "tool_use_id": item.call_id or "",
                "content": _coerce_tool_output(item.output),
            }
            if not item.success:
                content_block["is_error"] = True
                content_block["content"] = item.error or "tool failed"
            out.append({"role": "user", "content": [content_block]})
        # HandoffItem / GuardrailItem / ReasoningItem skipped.
    return out


def parse_anthropic_response_to_reply(response: Mapping[str, Any]) -> ModelReply:
    """Parse an Anthropic ``messages.create`` response into a :class:`ModelReply`."""
    content_parts: list[str] = []
    tool_calls: list[ModelToolCall] = []
    for block in response.get("content", []) or []:
        block_type = block.get("type")
        if block_type == "text":
            content_parts.append(block.get("text", ""))
        elif block_type == "tool_use":
            tool_calls.append(
                ModelToolCall(
                    name=block.get("name", ""),
                    arguments=dict(block.get("input") or {}),
                    call_id=block.get("id"),
                )
            )

    usage_data = response.get("usage") or {}
    usage = Usage.from_call(
        input_tokens=int(usage_data.get("input_tokens", 0)),
        output_tokens=int(usage_data.get("output_tokens", 0)),
        cached_input_tokens=int(
            usage_data.get("cache_read_input_tokens", 0) or usage_data.get("cached_input_tokens", 0)
        ),
    )

    stop_reason = response.get("stop_reason") or ""
    finish_reason = _anthropic_finish_reason(stop_reason, has_tool_calls=bool(tool_calls))
    refusal = response.get("refusal")  # rare; not all Anthropic models emit it

    return ModelReply(
        content="".join(content_parts),
        tool_calls=tool_calls,
        usage=usage,
        finish_reason=finish_reason,
        refusal=refusal,
    )


def _anthropic_finish_reason(stop_reason: str, *, has_tool_calls: bool):
    if stop_reason == "tool_use" or has_tool_calls:
        return "tool_calls"
    if stop_reason == "max_tokens":
        return "length"
    if stop_reason == "refusal":
        return "refusal"
    return "stop"


# ---------------------------------------------------------------------------
# OpenAI Chat Completions
# ---------------------------------------------------------------------------


def items_to_openai_messages(items: list[RunItem]) -> list[dict[str, Any]]:
    """Convert a kernel transcript into OpenAI Chat-Completions messages."""
    out: list[dict[str, Any]] = []
    pending_tool_calls: list[dict[str, Any]] = []

    def _flush_assistant_tool_calls() -> None:
        nonlocal pending_tool_calls
        if pending_tool_calls:
            out.append({"role": "assistant", "tool_calls": pending_tool_calls, "content": None})
            pending_tool_calls = []

    for item in items:
        if isinstance(item, UserMessageItem):
            _flush_assistant_tool_calls()
            out.append({"role": "user", "content": item.content})
        elif isinstance(item, MessageItem):
            _flush_assistant_tool_calls()
            out.append({"role": item.role, "content": item.content})
        elif isinstance(item, ToolCallItem):
            pending_tool_calls.append(
                {
                    "id": item.call_id or "",
                    "type": "function",
                    "function": {
                        "name": item.tool_name,
                        "arguments": json.dumps(dict(item.arguments)),
                    },
                }
            )
        elif isinstance(item, ToolOutputItem):
            _flush_assistant_tool_calls()
            content = item.error if not item.success else _coerce_tool_output(item.output)
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False)
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": item.call_id or "",
                    "content": content,
                }
            )
        # HandoffItem / GuardrailItem / ReasoningItem skipped.
    _flush_assistant_tool_calls()
    return out


def parse_openai_response_to_reply(response: Mapping[str, Any]) -> ModelReply:
    """Parse an OpenAI Chat-Completions response into a :class:`ModelReply`."""
    choices = response.get("choices") or []
    choice = choices[0] if choices else {}
    message = choice.get("message") or {}
    content = message.get("content") or ""
    tool_calls_raw = message.get("tool_calls") or []
    tool_calls: list[ModelToolCall] = []
    for call in tool_calls_raw:
        fn = call.get("function") or {}
        args_raw = fn.get("arguments", "")
        try:
            args = json.loads(args_raw) if args_raw else {}
        except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            args = {"_raw": args_raw}
        tool_calls.append(
            ModelToolCall(
                name=fn.get("name", ""),
                arguments=dict(args) if isinstance(args, dict) else {"value": args},
                call_id=call.get("id"),
            )
        )

    usage_data = response.get("usage") or {}
    usage = Usage.from_call(
        input_tokens=int(usage_data.get("prompt_tokens", 0)),
        output_tokens=int(usage_data.get("completion_tokens", 0)),
        cached_input_tokens=int(
            (usage_data.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        ),
        reasoning_tokens=int(
            (usage_data.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
        ),
    )

    raw_finish = choice.get("finish_reason") or "stop"
    finish_reason = _openai_finish_reason(raw_finish, has_tool_calls=bool(tool_calls))
    refusal = message.get("refusal")

    return ModelReply(
        content=content,
        tool_calls=tool_calls,
        usage=usage,
        finish_reason=finish_reason,
        refusal=refusal,
    )


def _openai_finish_reason(raw: str, *, has_tool_calls: bool):
    if raw == "tool_calls" or has_tool_calls:
        return "tool_calls"
    if raw in {"length", "max_tokens"}:
        return "length"
    if raw == "content_filter":
        return "refusal"
    return "stop"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _coerce_tool_output(value: Any) -> Any:
    """Normalise tool output for transport: keep strings, JSON-stringify other types."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except TypeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return str(value)
