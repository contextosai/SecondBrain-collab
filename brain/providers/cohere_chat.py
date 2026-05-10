"""Cohere v2 chat provider adapter."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import uuid
from typing import Any, Iterator

from brain.errors import ProviderError, ProviderUnavailableError, RateLimitError

from .base import LLMProvider, ProviderResult, StreamEvent, ToolCall
from .cost import estimate_cost_usd
from .provider_registry import ProviderSpec


class CohereChatProvider(LLMProvider):
    """Cohere-backed chat provider with tool calling."""

    def __init__(self, spec: ProviderSpec, model: str | None = None) -> None:
        self.spec = spec
        self.model = (
            model
            or (os.environ.get(spec.model_env, "").strip() if spec.model_env else "")
            or (spec.default_model or "")
        ).strip()
        self.api_key = os.environ.get(spec.api_key_env, "").strip() if spec.api_key_env else ""
        self.api_base = (
            os.environ.get(spec.api_base_env, "").strip() if spec.api_base_env else ""
        ) or (spec.default_api_base or "")
        self.api_base = self.api_base.rstrip("/")

    @property
    def name(self) -> str:
        return f"{self.spec.name}:{self.model or 'unconfigured'}"

    def _ensure_ready(self) -> None:
        if not self.model:
            raise ProviderError("SB_COHERE_MODEL is not set.", provider="cohere")
        if not self.api_key:
            raise ProviderError("COHERE_API_KEY is not set.", provider="cohere")
        if not self.api_base:
            raise ProviderError("SB_COHERE_API_BASE is not set.", provider="cohere")

    def _request(self, payload: dict[str, Any], *, timeout_s: int):
        request = urllib.request.Request(
            url=f"{self.api_base}/v2/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        return urllib.request.urlopen(request, timeout=timeout_s)

    @staticmethod
    def _convert_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for msg in messages:
            role = str(msg.get("role", "")).strip()
            if role in {"system", "user", "assistant"}:
                converted.append({"role": role, "content": str(msg.get("content", ""))})
                continue
            if role == "assistant_tool_calls":
                tool_calls: list[dict[str, Any]] = []
                for tc in msg.get("tool_calls", []) or []:
                    name = str(tc.get("name", "")).strip()
                    if not name:
                        continue
                    tool_calls.append(
                        {
                            "id": str(tc.get("id", "")).strip() or f"call_{uuid.uuid4().hex[:12]}",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(tc.get("arguments", {})),
                            },
                        }
                    )
                converted.append({"role": "assistant", "tool_calls": tool_calls})
                continue
            if role == "tool":
                converted.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(msg.get("tool_call_id", "")),
                        "content": str(msg.get("content", "")),
                    }
                )
        return converted

    @staticmethod
    def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for tool in tools:
            if tool.get("type") != "function":
                continue
            name = str(tool.get("name", "")).strip()
            if not name:
                continue
            converted.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": str(tool.get("description", "")) or None,
                        "parameters": tool.get("parameters")
                        or {"type": "object", "properties": {}},
                    },
                }
            )
        return converted

    @staticmethod
    def _tool_choice(tool_choice: str) -> str | None:
        if tool_choice == "none":
            return "NONE"
        if tool_choice == "required" or tool_choice.startswith("tool:"):
            return "REQUIRED"
        if tool_choice == "auto":
            return "AUTO"
        return None

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str,
        *,
        stream: bool,
        response_schema: dict[str, Any] | None,
        thinking_budget_tokens: int,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._convert_messages(messages),
            "stream": stream,
        }
        if tools:
            payload["tools"] = self._convert_tools(tools)
            choice = self._tool_choice(tool_choice)
            if choice is not None:
                payload["tool_choice"] = choice
        elif tool_choice == "none":
            payload["tool_choice"] = "NONE"
        if response_schema is not None:
            payload["response_format"] = {"type": "json_object", "schema": response_schema}
        if thinking_budget_tokens > 0:
            payload["thinking"] = {"type": "enabled", "token_budget": thinking_budget_tokens}
        return payload

    @staticmethod
    def _extract_text_and_tools(message: dict[str, Any]) -> tuple[str, str, list[ToolCall]]:
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        content = message.get("content")
        if isinstance(content, str):
            if content:
                text_parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and block.get("text"):
                    text_parts.append(str(block["text"]))
                elif block.get("type") == "thinking" and block.get("thinking"):
                    thinking_parts.append(str(block["thinking"]))
        tool_calls: list[ToolCall] = []
        for tool_call in message.get("tool_calls") or []:
            if not isinstance(tool_call, dict):
                continue
            function = tool_call.get("function") or {}
            name = str(function.get("name", "")).strip()
            if not name:
                continue
            raw_args = function.get("arguments") or "{}"
            try:
                arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                arguments = {"_raw": str(raw_args)}
            tool_calls.append(
                ToolCall(
                    id=str(tool_call.get("id", "")).strip() or f"call_{uuid.uuid4().hex[:12]}",
                    name=name,
                    arguments=arguments if isinstance(arguments, dict) else {"value": arguments},
                )
            )
        return "\n".join(text_parts).strip(), "\n".join(thinking_parts).strip(), tool_calls

    @staticmethod
    def _usage_counts(payload: dict[str, Any]) -> tuple[int, int]:
        usage = payload.get("usage") or {}
        tokens = usage.get("billed_units") or usage.get("tokens") or {}
        return int(tokens.get("input_tokens", 0) or 0), int(tokens.get("output_tokens", 0) or 0)

    @staticmethod
    def _raise_http_error(exc: urllib.error.HTTPError) -> None:
        provider = "cohere"
        body = exc.read().decode("utf-8", errors="replace")
        message = body or exc.reason or f"HTTP {exc.code}"
        try:
            payload = json.loads(body) if body else {}
            if isinstance(payload, dict):
                message = str(payload.get("message") or message)
        except Exception:  # noqa: BLE001
            pass
        if exc.code == 429:
            raise RateLimitError(message=message, provider=provider) from exc
        if exc.code >= 500:
            raise ProviderUnavailableError(message, provider=provider) from exc
        raise ProviderError(message, provider=provider, status_code=exc.code) from exc

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
        response_schema: dict[str, Any] | None = None,
        thinking_budget_tokens: int = 0,
        **kwargs: Any,
    ) -> ProviderResult:
        _ = (stream, kwargs)
        self._ensure_ready()
        payload = self._build_payload(
            messages,
            tools,
            tool_choice,
            stream=False,
            response_schema=response_schema,
            thinking_budget_tokens=thinking_budget_tokens,
        )
        try:
            with self._request(payload, timeout_s=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            self._raise_http_error(exc)
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider="cohere") from exc
        message = body.get("message") or {}
        text, thinking_text, tool_calls = self._extract_text_and_tools(message)
        input_tokens, output_tokens = self._usage_counts(body)
        return ProviderResult(
            text=text,
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thinking_text=thinking_text,
            cost_usd=estimate_cost_usd(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            ),
            usage_available=bool(body.get("usage")),
        )

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
    ) -> Iterator[StreamEvent]:
        self._ensure_ready()
        payload = self._build_payload(
            messages,
            tools,
            tool_choice,
            stream=True,
            response_schema=None,
            thinking_budget_tokens=0,
        )
        pending: dict[int, dict[str, str]] = {}
        input_tokens = 0
        output_tokens = 0
        try:
            with self._request(payload, timeout_s=timeout_s) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str:
                        continue
                    try:
                        event = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    event_type = str(event.get("type", "")).strip()
                    delta = (
                        ((event.get("delta") or {}).get("message") or {})
                        if event.get("delta")
                        else {}
                    )
                    if event_type == "content-delta":
                        content = delta.get("content") or {}
                        if isinstance(content, dict):
                            text = content.get("text")
                            if text:
                                yield StreamEvent(type="text_delta", text=str(text))
                    elif event_type == "tool-call-start":
                        index = int(event.get("index", 0) or 0)
                        tool = delta.get("tool_calls") or {}
                        function = tool.get("function") or {}
                        pending[index] = {
                            "id": str(tool.get("id", "")).strip(),
                            "name": str(function.get("name", "")).strip(),
                            "arguments": str(function.get("arguments", "") or ""),
                        }
                    elif event_type == "tool-call-delta":
                        index = int(event.get("index", 0) or 0)
                        tool = delta.get("tool_calls") or {}
                        function = tool.get("function") or {}
                        entry = pending.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        if tool.get("id"):
                            entry["id"] = str(tool.get("id", "")).strip()
                        if function.get("name"):
                            entry["name"] = str(function.get("name", "")).strip()
                        if function.get("arguments"):
                            entry["arguments"] += str(function.get("arguments", ""))
                    elif event_type == "tool-call-end":
                        index = int(event.get("index", 0) or 0)
                        entry = pending.pop(index, None)
                        if entry and entry["name"]:
                            try:
                                arguments = json.loads(entry["arguments"] or "{}")
                            except json.JSONDecodeError:
                                arguments = {"_raw": entry["arguments"]}
                            yield StreamEvent(
                                type="tool_call_start",
                                tool_call=ToolCall(
                                    id=entry["id"] or f"call_{uuid.uuid4().hex[:12]}",
                                    name=entry["name"],
                                    arguments=arguments
                                    if isinstance(arguments, dict)
                                    else {"value": arguments},
                                ),
                            )
                    elif event_type == "message-end":
                        usage = (event.get("delta") or {}).get("usage") or {}
                        tokens = usage.get("billed_units") or usage.get("tokens") or {}
                        input_tokens = int(tokens.get("input_tokens", input_tokens) or input_tokens)
                        output_tokens = int(
                            tokens.get("output_tokens", output_tokens) or output_tokens
                        )
        except urllib.error.HTTPError as exc:
            self._raise_http_error(exc)
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider="cohere") from exc
        yield StreamEvent(
            type="done",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=estimate_cost_usd(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            ),
            usage_available=bool(input_tokens or output_tokens),
        )
