"""Anthropic provider using Messages API with tool-calling support."""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
import uuid
from typing import Any, Iterator

from brain.errors import ProviderError, ProviderUnavailableError, RateLimitError

from .base import LLMProvider, ProviderResult, StreamEvent, ToolCall
from .cost import estimate_cost_usd
from .provider_registry import DEFAULT_ANTHROPIC_MODEL

logger = logging.getLogger(__name__)


def _resolve_cache_ttl() -> str:
    """Read the Anthropic cache TTL from env. Defaults to ``"5m"``.

    Set ``SB_ANTHROPIC_CACHE_TTL=1h`` for long-running workflows where
    multiple requests share a prompt prefix but are spaced more than 5
    minutes apart. The 1h tier costs 2x base input on write (vs 1.25x for
    5m); break-even vs reading-uncached is ~10 reads, so only use it for
    sessions that genuinely span minutes-to-an-hour.
    """
    raw = os.environ.get("SB_ANTHROPIC_CACHE_TTL", "").strip().lower()
    return "1h" if raw in {"1h", "1hour", "60m", "3600s"} else "5m"


class AnthropicMessagesProvider(LLMProvider):
    """Anthropic-backed provider with tool-calling support."""

    def __init__(self, model: str | None = None):
        self.model = model or os.environ.get("SB_ANTHROPIC_MODEL", DEFAULT_ANTHROPIC_MODEL)
        self.api_key = os.environ.get("ANTHROPIC_API_KEY")
        self.api_base = os.environ.get("SB_ANTHROPIC_API_BASE", "https://api.anthropic.com").rstrip(
            "/"
        )
        self.api_version = os.environ.get("ANTHROPIC_API_VERSION", "2023-06-01")
        self.max_tokens = int(os.environ.get("SB_ANTHROPIC_MAX_TOKENS", "2048"))
        self.cache_ttl = _resolve_cache_ttl()

    @property
    def name(self) -> str:
        return f"anthropic:{self.model}"

    def _ensure_api_key(self) -> None:
        if not self.api_key:
            raise ProviderError(
                "ANTHROPIC_API_KEY is not set. Set ANTHROPIC_API_KEY (and optional SB_ANTHROPIC_MODEL).",  # noqa: E501
                provider="anthropic",
            )

    @staticmethod
    def _cache_control(ttl: str = "5m") -> dict[str, Any]:
        block: dict[str, Any] = {"type": "ephemeral"}
        if ttl == "1h":
            block["ttl"] = "1h"
        return block

    @staticmethod
    def _to_tools(tools: list[dict[str, Any]], *, cache_ttl: str = "5m") -> list[dict[str, Any]]:
        resolved: list[dict[str, Any]] = []
        for tool in tools:
            if tool.get("type") != "function":
                continue
            name = str(tool.get("name", "")).strip()
            if not name:
                continue
            resolved.append(
                {
                    "name": name,
                    "description": str(tool.get("description", "")),
                    "input_schema": tool.get("parameters") or {"type": "object", "properties": {}},
                }
            )
        if resolved:
            # Cache breakpoint on the last tool caches the entire tools prefix
            # (tools sit before system+messages, so this cache covers all tool defs).
            resolved[-1]["cache_control"] = AnthropicMessagesProvider._cache_control(cache_ttl)
        return resolved

    @staticmethod
    def _to_anthropic_messages(
        messages: list[dict[str, Any]],
        *,
        cache_ttl: str = "5m",
    ) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
        """Convert internal messages to Anthropic format.

        Returns (system_blocks, user/assistant messages). Places cache_control
        breakpoints on (1) the last *stable* system block — covers the static
        system prefix without including dynamic per-turn content that would bust
        the cache, and (2) the last tool_result block — covers the agentic-loop
        prefix so the next turn re-reads everything up to that point from cache.

        Stable-vs-dynamic system content is signalled by ``cache_stable=True``
        on the message dict. Callers that mix a static system prompt with
        per-turn metadata (today's date, session id, retrieved context) should
        mark only the static portion as stable. If no message is marked, the
        last system block carries the breakpoint as a fallback.
        """
        system_blocks: list[dict[str, Any]] = []
        last_stable_idx: int | None = None
        converted: list[dict[str, Any]] = []

        for msg in messages:
            role = msg.get("role")
            if role == "system":
                text = str(msg.get("content", "")).strip()
                if text:
                    system_blocks.append({"type": "text", "text": text})
                    if msg.get("cache_stable"):
                        last_stable_idx = len(system_blocks) - 1
                continue

            if role == "user":
                text = str(msg.get("content", "")).strip()
                if text:
                    converted.append(
                        {
                            "role": "user",
                            "content": [{"type": "text", "text": text}],
                        }
                    )
                continue

            if role == "assistant":
                text = str(msg.get("content", "")).strip()
                if text:
                    converted.append(
                        {
                            "role": "assistant",
                            "content": [{"type": "text", "text": text}],
                        }
                    )
                continue

            if role == "assistant_tool_calls":
                blocks: list[dict[str, Any]] = []
                for tc in msg.get("tool_calls", []) or []:
                    name = str(tc.get("name", "")).strip()
                    if not name:
                        continue
                    tool_id = str(tc.get("id", "")).strip() or f"toolu_{uuid.uuid4().hex[:12]}"
                    tool_input = tc.get("arguments") or {}
                    if not isinstance(tool_input, dict):
                        tool_input = {"value": tool_input}
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tool_id,
                            "name": name,
                            "input": tool_input,
                        }
                    )
                if blocks:
                    converted.append({"role": "assistant", "content": blocks})
                continue

            if role == "tool":
                tool_id = str(msg.get("tool_call_id", "")).strip()
                if not tool_id:
                    continue
                content = str(msg.get("content", ""))
                converted.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": tool_id,
                                "content": content,
                            }
                        ],
                    }
                )

        if system_blocks:
            # Prefer the last block explicitly marked stable; otherwise fall
            # back to the last block (covers legacy callers that send a single
            # static system prompt without flags).
            breakpoint_idx = (
                last_stable_idx if last_stable_idx is not None else len(system_blocks) - 1
            )
            system_blocks[breakpoint_idx]["cache_control"] = (
                AnthropicMessagesProvider._cache_control(cache_ttl)
            )

        # Breakpoint on the LAST tool_result extends the cached prefix across
        # turns of an agentic loop. Stays within the 4-breakpoint per-request
        # limit (tools + system + last-tool-result = 3).
        last_tool_result: dict[str, Any] | None = None
        for msg in converted:
            if msg.get("role") != "user":
                continue
            for block in msg.get("content", []) or []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    last_tool_result = block
        if last_tool_result is not None:
            last_tool_result["cache_control"] = AnthropicMessagesProvider._cache_control(cache_ttl)

        return system_blocks or None, converted

    @staticmethod
    def _parse_response(payload: dict[str, Any]) -> ProviderResult:
        blocks = payload.get("content") or []
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[ToolCall] = []

        for block in blocks:
            block_type = block.get("type")
            if block_type == "text":
                text = str(block.get("text", "")).strip()
                if text:
                    text_parts.append(text)
            elif block_type == "thinking":
                thinking = str(block.get("thinking", "")).strip()
                if thinking:
                    thinking_parts.append(thinking)
            elif block_type == "tool_use":
                tool_id = str(block.get("id", "")).strip() or f"toolu_{uuid.uuid4().hex[:12]}"
                name = str(block.get("name", "")).strip()
                tool_input = block.get("input") or {}
                if not isinstance(tool_input, dict):
                    tool_input = {"value": tool_input}
                tool_calls.append(
                    ToolCall(
                        id=tool_id,
                        name=name,
                        arguments=tool_input,
                    )
                )

        usage = payload.get("usage") or {}
        return ProviderResult(
            text="\n".join(text_parts).strip(),
            tool_calls=tool_calls,
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            cache_read_tokens=int(usage.get("cache_read_input_tokens", 0)),
            cache_creation_tokens=int(usage.get("cache_creation_input_tokens", 0)),
            thinking_text="\n".join(thinking_parts).strip(),
        )

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
        thinking_budget_tokens: int = 0,
        response_schema: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        if stream:
            logger.warning(
                "generate() called with stream=True; use generate_stream() instead. "
                "Falling back to non-streaming generation."
            )
        self._ensure_api_key()

        system_blocks, converted_messages = self._to_anthropic_messages(
            messages, cache_ttl=self.cache_ttl
        )

        # Per-call kwargs (typically from `AgentDefinition.model_settings`)
        # override the instance/env defaults. Anthropic accepts:
        # max_tokens (required), temperature, top_p, top_k, stop_sequences,
        # metadata, user (no seed — pre-empted by API). Each is only added
        # to the payload when the caller explicitly set it, so older
        # callers that pass nothing see exactly the previous behaviour.
        effective_max_tokens = int(kwargs.get("max_tokens", self.max_tokens))
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": effective_max_tokens,
            "messages": converted_messages,
        }
        for opt_key, payload_key in (
            ("temperature", "temperature"),
            ("top_p", "top_p"),
            ("top_k", "top_k"),
        ):
            if opt_key in kwargs and kwargs[opt_key] is not None:
                payload[payload_key] = kwargs[opt_key]
        stop = kwargs.get("stop")
        if stop is not None:
            payload["stop_sequences"] = list(stop) if not isinstance(stop, str) else [stop]
        if system_blocks:
            # Pass as a list of content blocks to enable cache_control per block.
            payload["system"] = system_blocks

        # Structured output via forced tool: inject a synthetic output tool and
        # force the model to call it, guaranteeing a JSON payload.
        resolved_tools = self._to_tools(tools, cache_ttl=self.cache_ttl)
        if response_schema is not None:
            output_tool_name = "__structured_output__"
            output_tool = {
                "name": output_tool_name,
                "description": "Produce a structured JSON response conforming to the required schema.",  # noqa: E501
                "input_schema": response_schema,
            }
            resolved_tools = [output_tool] + resolved_tools
            payload["tools"] = resolved_tools
            payload["tool_choice"] = {"type": "tool", "name": output_tool_name}
        elif resolved_tools:
            payload["tools"] = resolved_tools
            # Handle "tool:<name>" for per-tool forced choice
            if tool_choice.startswith("tool:"):
                payload["tool_choice"] = {"type": "tool", "name": tool_choice[5:]}
            else:
                payload["tool_choice"] = {"type": "none" if tool_choice == "none" else "auto"}

        # Build comma-separated anthropic-beta list. All three betas can be
        # active at once; earlier versions of this provider clobbered
        # prompt-caching when thinking was enabled, silently disabling
        # cache_control. The extended-cache-ttl beta is required for 1h
        # cache writes.
        betas = ["prompt-caching-2024-07-31"]
        if thinking_budget_tokens > 0:
            payload["thinking"] = {"type": "enabled", "budget_tokens": thinking_budget_tokens}
            betas.append("interleaved-thinking-2025-05-14")
        if self.cache_ttl == "1h":
            betas.append("extended-cache-ttl-2025-04-11")

        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key or "",
            "anthropic-version": self.api_version,
            "anthropic-beta": ",".join(betas),
        }

        url = f"{self.api_base}/v1/messages"
        request = urllib.request.Request(
            url=url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                body = json.loads(response.read().decode("utf-8"))
            result = self._parse_response(body)
            result.cost_usd = estimate_cost_usd(
                self.model,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cache_read_tokens=result.cache_read_tokens,
                cache_write_tokens=result.cache_creation_tokens,
                cache_write_ttl=self.cache_ttl,
            )
            return result
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            raw = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
            message = raw or str(exc)
            if status == 429:
                raise RateLimitError(message, provider="anthropic") from exc
            if status >= 500:
                raise ProviderUnavailableError(message, provider="anthropic") from exc
            # Billing/credit exhaustion → treat as provider unavailable so chain tries next provider
            if status == 400 and any(
                phrase in message.lower()
                for phrase in (
                    "credit balance",
                    "billing",
                    "payment",
                    "upgrade",
                    "purchase credits",
                )
            ):
                raise ProviderUnavailableError(message, provider="anthropic") from exc
            raise ProviderError(message, provider="anthropic", status_code=status) from exc
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider="anthropic") from exc

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
        **kwargs: Any,
    ) -> Iterator[StreamEvent]:
        """Stream via Anthropic SSE API.

        Accepts the same per-call kwargs as :meth:`generate` (max_tokens,
        temperature, top_p, top_k, stop) so kernel-side
        :class:`AgentDefinition.model_settings` flow through streaming
        runs too.
        """
        self._ensure_api_key()

        system_blocks, converted = self._to_anthropic_messages(messages, cache_ttl=self.cache_ttl)
        resolved_tools = self._to_tools(tools, cache_ttl=self.cache_ttl)

        effective_max_tokens = int(kwargs.get("max_tokens", self.max_tokens))
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": effective_max_tokens,
            "messages": converted,
            "stream": True,
        }
        for opt_key, payload_key in (
            ("temperature", "temperature"),
            ("top_p", "top_p"),
            ("top_k", "top_k"),
        ):
            if opt_key in kwargs and kwargs[opt_key] is not None:
                payload[payload_key] = kwargs[opt_key]
        stop = kwargs.get("stop")
        if stop is not None:
            payload["stop_sequences"] = list(stop) if not isinstance(stop, str) else [stop]
        if system_blocks:
            payload["system"] = system_blocks
        if resolved_tools:
            payload["tools"] = resolved_tools
            payload["tool_choice"] = {"type": "none" if tool_choice == "none" else "auto"}

        stream_betas = ["prompt-caching-2024-07-31"]
        if self.cache_ttl == "1h":
            stream_betas.append("extended-cache-ttl-2025-04-11")

        req = urllib.request.Request(
            f"{self.api_base}/v1/messages",
            data=json.dumps(payload).encode(),
            headers={
                "x-api-key": self.api_key or "",
                "anthropic-version": self.api_version,
                "content-type": "application/json",
                "accept": "text/event-stream",
                "anthropic-beta": ",".join(stream_betas),
            },
            method="POST",
        )

        pending_tool_id: str | None = None
        pending_tool_name: str | None = None
        pending_tool_args: str = ""
        input_tokens: int = 0
        output_tokens: int = 0
        cache_read_tokens: int = 0
        cache_creation_tokens: int = 0
        usage_available = False

        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8").rstrip("\n")
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str in ("", "[DONE]"):
                        continue
                    try:
                        event = json.loads(data_str)
                    except (
                        json.JSONDecodeError
                    ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                        continue

                    etype = event.get("type", "")

                    if etype == "message_start":
                        usage = event.get("message", {}).get("usage", {})
                        usage_available = bool(usage)
                        input_tokens = int(usage.get("input_tokens", 0) or 0)
                        cache_read_tokens = int(usage.get("cache_read_input_tokens", 0) or 0)
                        cache_creation_tokens = int(
                            usage.get("cache_creation_input_tokens", 0) or 0
                        )

                    elif etype == "message_delta":
                        usage = event.get("usage", {})
                        usage_available = usage_available or bool(usage)
                        output_tokens = int(usage.get("output_tokens", 0) or 0)

                    elif etype == "content_block_start":
                        block = event.get("content_block", {})
                        if block.get("type") == "tool_use":
                            pending_tool_id = block.get("id", "")
                            pending_tool_name = block.get("name", "")
                            pending_tool_args = ""

                    elif etype == "content_block_delta":
                        delta = event.get("delta", {})
                        dtype = delta.get("type", "")
                        if dtype == "text_delta":
                            yield StreamEvent(type="text_delta", text=delta.get("text", ""))
                        elif dtype == "input_json_delta":
                            pending_tool_args += delta.get("partial_json", "")

                    elif etype == "error":
                        # Anthropic can embed errors in the SSE stream body
                        # (e.g. context window exceeded, content policy, overload).
                        # Surface them as provider errors so ProviderChain can
                        # failover instead of silently returning empty output.
                        err = event.get("error", {})
                        err_type = err.get("type", "")
                        err_msg = err.get("message", str(event))
                        if err_type == "overloaded_error":
                            raise ProviderUnavailableError(err_msg, provider="anthropic")
                        raise ProviderError(err_msg, provider="anthropic")

                    elif etype == "content_block_stop":
                        if pending_tool_id:
                            try:
                                args = json.loads(pending_tool_args) if pending_tool_args else {}
                            except (
                                json.JSONDecodeError
                            ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                                args = {}
                            yield StreamEvent(
                                type="tool_call_start",
                                tool_call=ToolCall(
                                    id=pending_tool_id,
                                    name=pending_tool_name or "",
                                    arguments=args,
                                ),
                            )
                            pending_tool_id = None
                            pending_tool_name = None
                            pending_tool_args = ""
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            raw = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
            message = raw or str(exc)
            if status == 429:
                raise RateLimitError(message, provider="anthropic") from exc
            if status >= 500:
                raise ProviderUnavailableError(message, provider="anthropic") from exc
            if status == 400 and any(
                phrase in message.lower()
                for phrase in (
                    "credit balance",
                    "billing",
                    "payment",
                    "upgrade",
                    "purchase credits",
                )
            ):
                raise ProviderUnavailableError(message, provider="anthropic") from exc
            raise ProviderError(message, provider="anthropic", status_code=status) from exc
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider="anthropic") from exc

        yield StreamEvent(
            type="done",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cost_usd=estimate_cost_usd(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_write_tokens=cache_creation_tokens,
                cache_write_ttl=self.cache_ttl,
            ),
            usage_available=usage_available,
        )
