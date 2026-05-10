"""Gemini provider using the Generative Language REST API.

Supports:
  - Text generation and multi-turn conversation
  - Function / tool calling (functionDeclarations)
  - Structured output via generationConfig.responseSchema
  - Thinking budget (Gemini 2.5+ thinkingConfig.thinkingBudget)
  - Streaming via streamGenerateContent SSE
  - Prompt caching token accounting (cachedContentTokenCount)

Configuration env vars:
  GOOGLE_API_KEY          API key (required)
  SB_GEMINI_MODEL         Model ID override (default: gemini-3.1-pro-preview)
  SB_GEMINI_API_BASE      API base URL override
  SB_GEMINI_MAX_TOKENS    max_output_tokens override (default: 2048)
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Iterator

from brain.errors import ProviderError, ProviderUnavailableError, RateLimitError

from .base import LLMProvider, ProviderResult, StreamEvent, ToolCall
from .cost import estimate_cost_usd
from .provider_registry import DEFAULT_GEMINI_MODEL

_DEFAULT_MODEL = DEFAULT_GEMINI_MODEL
_DEFAULT_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_DEFAULT_MAX_TOKENS = 2048

# Finish reasons that indicate the response was filtered / errored rather than
# completed normally.  Results with these reasons are marked degraded.
_ERROR_FINISH_REASONS = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "MALFORMED_FUNCTION_CALL",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "UNEXPECTED_TOOL_CALL",
    }
)

# Special thinking-budget value meaning "let the model decide".
DYNAMIC_THINKING_BUDGET = -1

# Per-model thinking budget bounds (tokens).  Only models listed here have
# their budgets validated; unknown models are passed through unchecked.
# Source: https://ai.google.dev/gemini-api/docs/thinking#set-budget
_THINKING_BUDGET_RANGES: dict[str, tuple[int, int]] = {
    "gemini-2.5-flash-lite": (512, 24576),
    "gemini-2.5-pro": (128, 32768),
    "gemini-2.5-flash": (0, 24576),
}


def _usage_counts(usage: dict[str, Any]) -> tuple[int, int, int]:
    """Return prompt, billable output, and cache-read token counts."""
    input_tokens = int(usage.get("promptTokenCount", 0) or 0)
    candidate_tokens = int(usage.get("candidatesTokenCount", 0) or 0)
    thinking_tokens = int(usage.get("thoughtsTokenCount", 0) or 0)
    output_tokens = candidate_tokens + thinking_tokens
    total_tokens = int(usage.get("totalTokenCount", 0) or 0)
    if output_tokens == 0 and total_tokens > input_tokens:
        output_tokens = total_tokens - input_tokens
    cache_read_tokens = int(usage.get("cachedContentTokenCount", 0) or 0)
    return input_tokens, output_tokens, cache_read_tokens


class GeminiProvider(LLMProvider):
    """Gemini-backed provider with tool-calling and structured-output support."""

    def __init__(self, model: str | None = None) -> None:
        self.model = model or os.environ.get("SB_GEMINI_MODEL", _DEFAULT_MODEL)
        self.api_key = os.environ.get("GOOGLE_API_KEY")
        self.api_base = os.environ.get("SB_GEMINI_API_BASE", _DEFAULT_API_BASE).rstrip("/")
        self.max_tokens = int(os.environ.get("SB_GEMINI_MAX_TOKENS", _DEFAULT_MAX_TOKENS))

    # ------------------------------------------------------------------
    # LLMProvider.name
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return f"gemini:{self.model}"

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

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
        self._ensure_api_key()
        payload = self._build_payload(
            messages,
            tools,
            tool_choice,
            response_schema=response_schema,
            thinking_budget_tokens=thinking_budget_tokens,
        )
        url = self._endpoint_url("generateContent")
        req = self._make_request(url, payload)

        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            self._raise_http_error(exc)
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider="gemini") from exc

        return self._parse_body(body)

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
    ) -> Iterator[StreamEvent]:
        """Stream via streamGenerateContent SSE endpoint."""
        self._ensure_api_key()
        payload = self._build_payload(messages, tools, tool_choice)
        url = self._endpoint_url("streamGenerateContent", alt="sse")
        req = self._make_request(url, payload)

        input_tokens: int = 0
        output_tokens: int = 0
        cache_read_tokens: int = 0
        usage_available = False
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8").rstrip("\n")
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str:
                        continue
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue

                    usage = chunk.get("usageMetadata") or {}
                    if usage:
                        usage_available = True
                        input_tokens, output_tokens, cache_read_tokens = _usage_counts(usage)

                    for candidate in chunk.get("candidates") or []:
                        parts = ((candidate or {}).get("content") or {}).get("parts") or []
                        for event in self._events_from_parts(parts):
                            yield event

        except urllib.error.HTTPError as exc:
            self._raise_http_error(exc)
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider="gemini") from exc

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

    # ------------------------------------------------------------------
    # Payload construction
    # ------------------------------------------------------------------

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str,
        *,
        response_schema: dict[str, Any] | None = None,
        thinking_budget_tokens: int = 0,
    ) -> dict[str, Any]:
        system_parts, contents = self._convert_messages(messages)

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": self.max_tokens},
        }

        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}

        declarations = self._convert_tools(tools)
        if declarations:
            payload["tools"] = [{"functionDeclarations": declarations}]
            payload["toolConfig"] = {
                "functionCallingConfig": self._tool_config(tool_choice, declarations)
            }

        if response_schema is not None:
            payload["generationConfig"]["responseMimeType"] = "application/json"
            payload["generationConfig"]["responseSchema"] = response_schema

        if thinking_budget_tokens != 0 and supports_thinking_config(self.model):
            budget = thinking_budget_tokens
            _validate_thinking_budget(self.model, budget)
            payload["generationConfig"]["thinkingConfig"] = {"thinkingBudget": budget}

        return payload

    # ------------------------------------------------------------------
    # Message conversion
    # ------------------------------------------------------------------

    def _convert_messages(
        self, messages: list[dict[str, Any]]
    ) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
        """Convert internal messages to Gemini format.

        Returns (system_parts, contents).
        system_parts go into systemInstruction; contents are the turn list.
        A side-table maps tool-call IDs to function names so functionResponse
        parts can reference the correct name.
        """
        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []
        # Maps tool-call ID → function name, built from assistant_tool_calls turns.
        call_id_to_name: dict[str, str] = {}

        for msg in messages:
            role = msg.get("role")

            if role == "system":
                text = str(msg.get("content", "")).strip()
                if text:
                    system_parts.append({"text": text})

            elif role == "user":
                text = str(msg.get("content", "")).strip()
                if text:
                    contents.append({"role": "user", "parts": [{"text": text}]})

            elif role == "assistant":
                text = str(msg.get("content", "")).strip()
                if text:
                    contents.append({"role": "model", "parts": [{"text": text}]})

            elif role == "assistant_tool_calls":
                parts: list[dict[str, Any]] = []
                for tc in msg.get("tool_calls", []) or []:
                    name = str(tc.get("name", "")).strip()
                    if not name:
                        continue
                    args = tc.get("arguments") or {}
                    if not isinstance(args, dict):
                        args = {"value": args}
                    call_id = str(tc.get("id", "")).strip()
                    if call_id:
                        call_id_to_name[call_id] = name
                    part: dict[str, Any] = {"functionCall": {"name": name, "args": args}}
                    thought_sig = tc.get("thought_signature")
                    if thought_sig:
                        part["thoughtSignature"] = thought_sig
                    parts.append(part)
                if parts:
                    contents.append({"role": "model", "parts": parts})

            elif role == "tool":
                call_id = str(msg.get("tool_call_id", "")).strip()
                # Resolve function name from the ID side-table; fall back to the
                # most recently called function if the ID is unrecognized.
                fn_name = (
                    call_id_to_name.get(call_id) or _last_value(call_id_to_name) or "tool_result"
                )
                response_payload = _coerce_tool_response(str(msg.get("content", "")))
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": fn_name,
                                    "response": response_payload,
                                }
                            }
                        ],
                    }
                )

        return system_parts, contents

    # ------------------------------------------------------------------
    # Tool conversion
    # ------------------------------------------------------------------

    @staticmethod
    def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Convert internal tool schemas to Gemini functionDeclarations."""
        declarations: list[dict[str, Any]] = []
        for tool in tools:
            if tool.get("type") != "function":
                continue
            name = str(tool.get("name", "")).strip()
            if not name:
                continue
            declarations.append(
                {
                    "name": name,
                    "description": str(tool.get("description", "")),
                    "parameters": tool.get("parameters") or {"type": "object", "properties": {}},
                }
            )
        return declarations

    @staticmethod
    def _tool_config(tool_choice: str, declarations: list[dict[str, Any]]) -> dict[str, Any]:
        """Build functionCallingConfig from tool_choice string.

        Mapping:
            "none"        → mode NONE
            "auto"        → mode AUTO
            "required"    → mode ANY  (force a tool call, any tool)
            "tool:<name>" → mode ANY + allowedFunctionNames restricted to <name>
        """
        if tool_choice == "none":
            return {"mode": "NONE"}
        if tool_choice == "required":
            return {"mode": "ANY"}
        if tool_choice.startswith("tool:"):
            fn_name = tool_choice[5:]
            return {"mode": "ANY", "allowedFunctionNames": [fn_name]}
        return {"mode": "AUTO"}

    # ------------------------------------------------------------------
    # Response parsing
    # ------------------------------------------------------------------

    def _parse_body(self, body: dict[str, Any]) -> ProviderResult:
        """Parse a complete generateContent response body into a ProviderResult."""
        usage = body.get("usageMetadata") or {}
        input_tokens, output_tokens, cache_read_tokens = _usage_counts(usage)

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        degraded = False
        degradation_reason: str | None = None

        for candidate in body.get("candidates") or []:
            finish_reason = str((candidate or {}).get("finishReason") or "")
            if finish_reason in _ERROR_FINISH_REASONS:
                degraded = True
                degradation_reason = finish_reason.lower()
                continue  # filtered candidates produce no usable content

            parts = ((candidate or {}).get("content") or {}).get("parts") or []
            t, tcs = _parse_parts(parts)
            if t:
                text_parts.append(t)
            tool_calls.extend(tcs)

        return ProviderResult(
            text="\n".join(text_parts).strip(),
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            degraded=degraded,
            degradation_reason=degradation_reason,
            cost_usd=estimate_cost_usd(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
            ),
            usage_available=bool(usage),
        )

    @staticmethod
    def _events_from_parts(parts: list[dict[str, Any]]) -> Iterator[StreamEvent]:
        """Yield StreamEvents for a list of content parts (used in streaming)."""
        text, tool_calls = _parse_parts(parts)
        if text:
            yield StreamEvent(type="text_delta", text=text)
        for tc in tool_calls:
            yield StreamEvent(type="tool_call_start", tool_call=tc)

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _endpoint_url(self, endpoint: str, **extra_params: str) -> str:
        """Build a full API URL for the given endpoint, injecting the API key."""
        model_path = urllib.parse.quote(self.model, safe="")
        params = {"key": self.api_key or "", **extra_params}
        query = urllib.parse.urlencode(params)
        return f"{self.api_base}/models/{model_path}:{endpoint}?{query}"

    @staticmethod
    def _make_request(url: str, payload: dict[str, Any]) -> urllib.request.Request:
        return urllib.request.Request(
            url=url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

    @staticmethod
    def _raise_http_error(exc: urllib.error.HTTPError) -> None:
        """Convert an HTTPError to the appropriate SecondBrain provider exception."""
        status = int(getattr(exc, "code", 0) or 0)
        raw = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
        message = raw or str(exc)
        if status == 429:
            raise RateLimitError(message, provider="gemini") from exc
        if status >= 500:
            raise ProviderUnavailableError(message, provider="gemini") from exc
        raise ProviderError(message, provider="gemini", status_code=status) from exc

    def _ensure_api_key(self) -> None:
        if not self.api_key:
            raise ProviderError(
                "GOOGLE_API_KEY is not set. Set GOOGLE_API_KEY (and optionally SB_GEMINI_MODEL).",
                provider="gemini",
            )


# ---------------------------------------------------------------------------
# Module-level helpers (no class state needed)
# ---------------------------------------------------------------------------


def supports_thinking_config(model: str) -> bool:
    """Return True if *model* supports thinkingConfig.

    Only specific model families support extended thinking:
      - Any model whose name contains "thinking"
      - gemini-2.5-* models
      - Gemini 3.0+ models
    """
    m = model.lower()
    if "thinking" in m:
        return True
    if "gemini-2.5" in m:
        return True
    # gemini-N where N >= 3
    idx = m.find("gemini-")
    if idx != -1:
        after = m[idx + 7 :]  # skip "gemini-"
        if after and after[0].isdigit() and int(after[0]) >= 3:
            return True
    return False


def _validate_thinking_budget(model: str, budget: int) -> None:
    """Raise ProviderError if *budget* is out of range for *model*.

    Special values 0 (disabled) and DYNAMIC_THINKING_BUDGET (-1) are always valid.
    Unknown models are passed through without validation.
    """
    if budget == 0 or budget == DYNAMIC_THINKING_BUDGET:
        return
    if budget < 0:
        raise ProviderError(
            f"Invalid thinking budget {budget}: only 0 (disabled) and -1 (dynamic) "
            "are supported special values.",
            provider="gemini",
        )
    m = model.lower()
    for prefix, (lo, hi) in _THINKING_BUDGET_RANGES.items():
        if prefix in m:
            if budget < lo:
                raise ProviderError(
                    f"Thinking budget {budget} is below the minimum of {lo} for {model}.",
                    provider="gemini",
                )
            if budget > hi:
                raise ProviderError(
                    f"Thinking budget {budget} exceeds the maximum of {hi} for {model}.",
                    provider="gemini",
                )
            return
    # model not in known ranges — skip validation


def _parse_parts(parts: list[dict[str, Any]]) -> tuple[str, list[ToolCall]]:
    """Extract text and tool calls from a list of Gemini content parts.

    Returns (joined_text, tool_calls).
    """
    text_fragments: list[str] = []
    tool_calls: list[ToolCall] = []

    for part in parts:
        text = part.get("text")
        if text:
            text_fragments.append(str(text))

        fn_call = part.get("functionCall") or {}
        if fn_call:
            name = str(fn_call.get("name", "")).strip()
            args = fn_call.get("args") or {}
            if not isinstance(args, dict):
                args = {"value": args}
            thought_sig = part.get("thoughtSignature")
            tool_calls.append(
                ToolCall(
                    id=f"call_{uuid.uuid4().hex[:12]}",
                    name=name,
                    arguments=args,
                    thought_signature=thought_sig,
                )
            )

    return "".join(text_fragments), tool_calls


def _coerce_tool_response(content: str) -> dict[str, Any]:
    """Parse a tool-result string into a dict Gemini can embed in functionResponse."""
    text = (content or "").strip()
    if not text:
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return {"result": text}
    if isinstance(value, dict):
        return value
    return {"result": value}


def _last_value(d: dict[str, str]) -> str | None:
    """Return the last inserted value from a dict, or None if empty."""
    return next(reversed(d.values()), None) if d else None
