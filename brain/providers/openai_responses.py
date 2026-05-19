"""OpenAI provider using Responses API style tool calling."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any, Iterator

from .base import LLMProvider, ProviderResult, StreamEvent, ToolCall
from .cost import estimate_cost_usd
from .openai_config import (
    OpenAIClientConfig,
    create_openai_client,
    resolve_openai_client_config,
)
from .provider_registry import DEFAULT_OPENAI_MODEL


def _usage_value(obj: Any, key: str, default: int = 0) -> int:
    if obj is None:
        return default
    value = obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)
    try:
        return int(value or 0)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return default


def _openai_cache_read_tokens(usage: Any) -> int:
    details = None
    if usage is not None:
        details = getattr(usage, "input_tokens_details", None)
        if details is None:
            details = getattr(usage, "prompt_tokens_details", None)
        if details is None and isinstance(usage, dict):
            details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details")
    return _usage_value(details, "cached_tokens", 0)


class OpenAIResponsesProvider(LLMProvider):
    """OpenAI-backed provider with function-calling support."""

    def __init__(self, model: str | None = None):
        self.model = model or os.environ.get("SB_OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
        self.client_config = resolve_openai_client_config()
        self.api_key = self.client_config.api_key
        self.api_base = self.client_config.base_url

    @property
    def name(self) -> str:
        return f"openai:{self.model}"

    def _client_config(self) -> OpenAIClientConfig:
        config = getattr(self, "client_config", None)
        if isinstance(config, OpenAIClientConfig):
            return config
        return resolve_openai_client_config(
            api_key=getattr(self, "api_key", None),
            base_url=getattr(self, "api_base", None),
        )

    def _client(self, *, timeout_s: int):
        return create_openai_client(config=self._client_config(), timeout_s=timeout_s)

    def _to_responses_input(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role")
            if role in {"system", "user"}:
                converted.append(
                    {
                        "role": role,
                        "content": [{"type": "input_text", "text": msg.get("content", "")}],
                    }
                )
            elif role == "assistant":
                converted.append(
                    {
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": msg.get("content", "")}],
                    }
                )
            elif role == "assistant_tool_calls":
                for tc in msg.get("tool_calls", []):
                    converted.append(
                        {
                            "type": "function_call",
                            "call_id": tc["id"],
                            "name": tc["name"],
                            "arguments": json.dumps(tc.get("arguments", {})),
                        }
                    )
            elif role == "tool":
                converted.append(
                    {
                        "type": "function_call_output",
                        "call_id": msg["tool_call_id"],
                        "output": msg.get("content", ""),
                    }
                )
        return converted

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
        **kwargs: Any,
    ) -> ProviderResult:
        """Generate via the OpenAI Responses API.

        Accepts the same per-call kwargs as the base provider so kernel
        callers can thread :class:`AgentDefinition.model_settings`
        through without provider-specific glue. The Responses API
        consumes ``max_output_tokens``, ``temperature``, ``top_p``,
        ``seed`` — others are silently ignored so unrelated bridge
        kwargs (``thinking_budget_tokens``, ``response_schema``) do
        not raise.
        """
        if not self._client_config().api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is not set. Set OPENAI_API_KEY (and optional SB_OPENAI_MODEL)."
            )

        client = self._client(timeout_s=timeout_s)
        create_kwargs: dict[str, Any] = {
            "model": self.model,
            "input": self._to_responses_input(messages),
            "stream": stream,
        }
        # max_tokens (chat-style) maps to max_output_tokens for Responses.
        if "max_tokens" in kwargs and kwargs["max_tokens"] is not None:
            create_kwargs["max_output_tokens"] = int(kwargs["max_tokens"])
        for key in ("temperature", "top_p", "seed"):
            if key in kwargs and kwargs[key] is not None:
                create_kwargs[key] = kwargs[key]
        # response_schema → text.format pass-through (only when explicitly set).
        if kwargs.get("response_schema") is not None:
            create_kwargs["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "structured_output",
                    "schema": kwargs["response_schema"],
                }
            }
        # `thinking_budget_tokens` and any other unknown extras are
        # intentionally ignored — the bridge passes them generically.
        if tools:
            create_kwargs["tools"] = tools
            create_kwargs["tool_choice"] = tool_choice
        response = client.responses.create(**create_kwargs)

        output_items = getattr(response, "output", None) or []
        tool_calls: list[ToolCall] = []
        text_parts: list[str] = []

        for item in output_items:
            item_type = getattr(item, "type", None) or (
                item.get("type") if isinstance(item, dict) else None
            )
            if item_type == "function_call":
                call_id = getattr(item, "call_id", None) or item.get("call_id")
                name = getattr(item, "name", None) or item.get("name")
                args_raw = getattr(item, "arguments", None) or item.get("arguments") or "{}"
                try:
                    arguments = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
                except (
                    json.JSONDecodeError
                ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                    arguments = {"_raw": str(args_raw)}
                tool_calls.append(
                    ToolCall(
                        id=call_id or f"call_{uuid.uuid4().hex[:12]}",
                        name=name or "",
                        arguments=arguments
                        if isinstance(arguments, dict)
                        else {"value": arguments},
                    )
                )
            elif item_type == "message":
                content = getattr(item, "content", None) or item.get("content") or []
                for part in content:
                    p_type = getattr(part, "type", None) or (
                        part.get("type") if isinstance(part, dict) else None
                    )
                    if p_type in {"output_text", "text"}:
                        text = getattr(part, "text", None) or (
                            part.get("text") if isinstance(part, dict) else ""
                        )
                        if text:
                            text_parts.append(text)

        text = "\n".join(p for p in text_parts if p).strip()
        usage = getattr(response, "usage", None)
        input_tokens = _usage_value(usage, "input_tokens", 0)
        output_tokens = _usage_value(usage, "output_tokens", 0)
        cache_read_tokens = _openai_cache_read_tokens(usage)
        return ProviderResult(
            text=text,
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cost_usd=estimate_cost_usd(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
            ),
            usage_available=usage is not None,
        )

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
        **kwargs: Any,
    ) -> Iterator[StreamEvent]:
        """Stream responses using the OpenAI Responses API."""
        if not self._client_config().api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is not set. Set OPENAI_API_KEY (and optional SB_OPENAI_MODEL)."
            )

        client = self._client(timeout_s=timeout_s)
        create_kwargs: dict[str, Any] = {
            "model": self.model,
            "input": self._to_responses_input(messages),
            "stream": True,
        }
        if "max_tokens" in kwargs and kwargs["max_tokens"] is not None:
            create_kwargs["max_output_tokens"] = int(kwargs["max_tokens"])
        for key in ("temperature", "top_p", "seed"):
            if key in kwargs and kwargs[key] is not None:
                create_kwargs[key] = kwargs[key]
        if tools:
            create_kwargs["tools"] = tools
            create_kwargs["tool_choice"] = tool_choice
        stream = client.responses.create(**create_kwargs)

        # Accumulate tool calls from stream events
        pending_tool_calls: dict[str, dict[str, Any]] = {}
        input_tokens: int = 0
        output_tokens: int = 0
        cache_read_tokens: int = 0
        usage_available = False

        for event in stream:
            event_type = getattr(event, "type", None)

            if event_type == "response.output_text.delta":
                delta = getattr(event, "delta", "")
                if delta:
                    yield StreamEvent(type="text_delta", text=delta)

            elif event_type == "response.function_call_arguments.delta":
                item_id = getattr(event, "item_id", None)
                if item_id:
                    if item_id not in pending_tool_calls:
                        pending_tool_calls[item_id] = {"id": item_id, "name": "", "args": ""}
                    pending_tool_calls[item_id]["args"] += getattr(event, "delta", "")

            elif event_type == "response.output_item.added":
                item = getattr(event, "item", None)
                if item:
                    item_type = getattr(item, "type", None)
                    item_id = getattr(item, "id", None)
                    if item_type == "function_call" and item_id:
                        name = getattr(item, "name", "")
                        call_id = getattr(item, "call_id", item_id)
                        pending_tool_calls[item_id] = {
                            "id": call_id,
                            "name": name,
                            "args": "",
                        }

            elif event_type == "response.output_item.done":
                item = getattr(event, "item", None)
                if item:
                    item_type = getattr(item, "type", None)
                    item_id = getattr(item, "id", None)
                    if item_type == "function_call" and item_id and item_id in pending_tool_calls:
                        tc_data = pending_tool_calls.pop(item_id)
                        args_raw = getattr(item, "arguments", None) or tc_data["args"]
                        try:
                            arguments = (
                                json.loads(args_raw) if isinstance(args_raw, str) else args_raw
                            )
                        except (
                            json.JSONDecodeError
                        ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                            arguments = {"_raw": str(args_raw)}
                        tc = ToolCall(
                            id=tc_data["id"] or f"call_{uuid.uuid4().hex[:12]}",
                            name=tc_data["name"] or getattr(item, "name", ""),
                            arguments=arguments
                            if isinstance(arguments, dict)
                            else {"value": arguments},
                        )
                        yield StreamEvent(type="tool_call_start", tool_call=tc)

            elif event_type == "response.completed":
                response_obj = getattr(event, "response", None)
                if response_obj is not None:
                    usage = getattr(response_obj, "usage", None)
                    if usage is not None:
                        usage_available = True
                        input_tokens = _usage_value(usage, "input_tokens", 0)
                        output_tokens = _usage_value(usage, "output_tokens", 0)
                        cache_read_tokens = _openai_cache_read_tokens(usage)

        yield StreamEvent(
            type="done",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cost_usd=estimate_cost_usd(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
            ),
            usage_available=usage_available,
        )
