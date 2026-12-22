"""Ollama provider — routes inference to a local Ollama daemon.

Supports any model available in the local Ollama instance, defaulting to
qwen3.5:9b as the local reasoning engine.

Configuration:
  SB_OLLAMA_MODEL      model tag (default: qwen3.5:9b)
  SB_OLLAMA_HOST       daemon URL (default: http://localhost:11434)
  SB_OLLAMA_TIMEOUT    per-chunk read timeout in seconds (default: 120)
  SB_OLLAMA_THINK      "1" to let thinking models emit reasoning (default: off)
  SB_OLLAMA_MAX_SECONDS total wall-clock budget per call (default: 300, 0 = unbounded)

Install dependency:
  .venv/bin/pip install ollama
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Iterator

from .base import LLMProvider, ProviderResult, StreamEvent, ToolCall
from .cost import estimate_cost_usd

DEFAULT_OLLAMA_MODEL = "qwen3.5:9b"
DEFAULT_OLLAMA_HOST = "http://localhost:11434"
DEFAULT_OLLAMA_TIMEOUT = 120  # seconds; override with SB_OLLAMA_TIMEOUT
DEFAULT_OLLAMA_MAX_SECONDS = 300  # total per call; override with SB_OLLAMA_MAX_SECONDS


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class OllamaCallTimeout(RuntimeError):
    """A single Ollama call exceeded its total wall-clock budget.

    Raised instead of streaming indefinitely. The per-chunk read timeout cannot
    catch a model that keeps emitting tokens, so without a total budget a slow
    or verbose generation is indistinguishable from a hang.
    """


class OllamaProvider(LLMProvider):
    """Run any model served by a local Ollama daemon.

    Default model: qwen3.5:9b
    Override with SB_OLLAMA_MODEL env var or the --model CLI flag.
    Override host with SB_OLLAMA_HOST env var.

    Supports text generation, tool/function calling (for capable models such as
    qwen3.5, llama3.1, mistral-nemo, etc.), and streaming.
    """

    def __init__(self, model: str | None = None, host: str | None = None) -> None:
        # Env var takes priority so that `--provider ollama` works correctly even
        # when the router passes a cloud tier model name (e.g. "claude-sonnet-4-6")
        # that Ollama doesn't know about.  Users set SB_OLLAMA_MODEL once and it
        # overrides whatever the tier config supplies.
        self.model_id = (os.environ.get("SB_OLLAMA_MODEL") or model or DEFAULT_OLLAMA_MODEL).strip()
        self.host = (host or os.environ.get("SB_OLLAMA_HOST") or DEFAULT_OLLAMA_HOST).strip()
        self.timeout_s: int = int(os.environ.get("SB_OLLAMA_TIMEOUT") or DEFAULT_OLLAMA_TIMEOUT)
        # Thinking models (qwen3.5, deepseek-r1, ...) emit a long reasoning
        # stream before their answer. Measured on qwen3.5:4b, one structured
        # JSON classification took 54.7s with thinking and 2.3s without, for the
        # same answer -- and the runtime issues several such calls per turn
        # before any output reaches the user. Thinking is therefore opt-in.
        self.think: bool = _env_flag("SB_OLLAMA_THINK", False)
        self.max_seconds: int = int(
            os.environ.get("SB_OLLAMA_MAX_SECONDS") or DEFAULT_OLLAMA_MAX_SECONDS
        )
        self._client: Any = None
        self._client_timeout: int = -1  # timeout used when _client was created

    @property
    def name(self) -> str:
        return f"ollama:{self.model_id}"

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_client(self, timeout_s: int | None = None) -> Any:
        """Return an Ollama Client with the correct timeout.

        The client is cached as long as the effective timeout hasn't changed.
        Ollama's httpx client defaults to no timeout, which causes hangs on
        slow model loads — always pass an explicit timeout.
        """
        effective = timeout_s if timeout_s is not None else self.timeout_s
        if self._client is not None and self._client_timeout == effective:
            return self._client
        try:
            from ollama import Client  # type: ignore[import]
        except ImportError as exc:
            raise RuntimeError(
                "ollama package is required for the ollama provider.\n"
                "Install with:\n"
                "  .venv/bin/pip install ollama"
            ) from exc
        self._client = Client(host=self.host, timeout=float(effective))
        self._client_timeout = effective
        return self._client

    def _chat_stream(self, client: Any, kwargs: dict[str, Any]) -> Iterator[Any]:
        """Stream chat chunks, bounded by a total wall-clock budget.

        ``timeout_s`` is httpx's per-read timeout, so it only fires when the
        daemon goes quiet. A model that keeps emitting tokens -- a thinking
        model especially -- streams past it indefinitely, which is why a slow
        generation looks exactly like a hang. The budget below turns that into
        a visible error.
        """
        call_kwargs = dict(kwargs)
        if not self.think:
            call_kwargs["think"] = False

        try:
            stream = client.chat(**call_kwargs)
        except TypeError:
            # Older ollama clients predate the `think` parameter.
            call_kwargs.pop("think", None)
            stream = client.chat(**call_kwargs)

        budget = self.max_seconds
        started = time.monotonic()
        for chunk in stream:
            yield chunk
            if budget > 0 and time.monotonic() - started > budget:
                raise OllamaCallTimeout(
                    f"Ollama call to {self.model_id!r} exceeded "
                    f"{budget}s (SB_OLLAMA_MAX_SECONDS). The model was still "
                    "producing output. Raise the budget, choose a smaller "
                    "model, or turn off SB_OLLAMA_THINK if you enabled it."
                )

    # ------------------------------------------------------------------
    # LLMProvider interface
    # ------------------------------------------------------------------

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 120,
    ) -> ProviderResult:
        """Generate a response, always using streaming internally.

        Ollama's blocking chat() applies the httpx timeout to the ENTIRE
        response body.  For a slow local model (9B on CPU) a single reply can
        easily exceed 120 s and raise ReadTimeout.

        Streaming applies the timeout *per-chunk* instead, so the call never
        times out as long as the model keeps producing tokens — which is the
        right semantic for a local LLM.
        """
        client = self._get_client(timeout_s)
        kwargs: dict[str, Any] = {
            "model": self.model_id,
            "messages": _to_ollama_messages(messages),
            "stream": True,
        }
        if tools:
            kwargs["tools"] = [_to_ollama_tool(t) for t in tools]

        text_parts: list[str] = []
        last_chunk: Any = None
        for chunk in self._chat_stream(client, kwargs):
            if chunk.message and chunk.message.content:
                text_parts.append(chunk.message.content)
            last_chunk = chunk

        text = "".join(text_parts)
        # Token counts and tool calls are in the final (done=True) chunk.
        parsed_tool_calls = (
            _parse_tool_calls(last_chunk.message) if last_chunk and last_chunk.message else []
        )
        input_tokens = int(getattr(last_chunk, "prompt_eval_count", 0) or 0) if last_chunk else 0
        output_tokens = int(getattr(last_chunk, "eval_count", 0) or 0) if last_chunk else 0

        return ProviderResult(
            text=text,
            tool_calls=parsed_tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=estimate_cost_usd(
                self.model_id, input_tokens=input_tokens, output_tokens=output_tokens
            ),
        )

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 120,
    ) -> Iterator[StreamEvent]:
        client = self._get_client(timeout_s)
        kwargs: dict[str, Any] = {
            "model": self.model_id,
            "messages": _to_ollama_messages(messages),
            "stream": True,
        }
        if tools:
            kwargs["tools"] = [_to_ollama_tool(t) for t in tools]

        last_chunk: Any = None
        for chunk in self._chat_stream(client, kwargs):
            if chunk.message:
                if chunk.message.content:
                    yield StreamEvent(type="text_delta", text=chunk.message.content)
                # Tool calls arrive in the final done chunk.
                for tc in _parse_tool_calls(chunk.message):
                    yield StreamEvent(type="tool_call_start", tool_call=tc)
            last_chunk = chunk

        input_tokens = int(getattr(last_chunk, "prompt_eval_count", 0) or 0) if last_chunk else 0
        output_tokens = int(getattr(last_chunk, "eval_count", 0) or 0) if last_chunk else 0
        yield StreamEvent(
            type="done",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=estimate_cost_usd(
                self.model_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            ),
            usage_available=bool(input_tokens or output_tokens),
        )


# ------------------------------------------------------------------
# Message format conversion
# ------------------------------------------------------------------


def _to_ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert the internal agent message format to Ollama chat messages.

    Roles "system", "user", "assistant" are passed through directly.
    "assistant_tool_calls" becomes an assistant message with a tool_calls field.
    "tool" (tool result) maps to role "tool".
    Consecutive same-role text messages are merged to satisfy chat templates.
    """
    raw: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role", "")
        content = str(msg.get("content", ""))

        if role in ("system", "user", "assistant"):
            raw.append({"role": role, "content": content})
        elif role == "assistant_tool_calls":
            tc_list = [
                {
                    "function": {
                        "name": tc.get("name", ""),
                        "arguments": tc.get("arguments", {}),
                    }
                }
                for tc in msg.get("tool_calls", [])
            ]
            raw.append({"role": "assistant", "content": "", "tool_calls": tc_list})
        elif role == "tool":
            raw.append({"role": "tool", "content": content})

    # Merge consecutive same-role plain-text messages (no tool_calls field).
    merged: list[dict[str, Any]] = []
    for msg in raw:
        is_plain = "tool_calls" not in msg
        if (
            merged
            and merged[-1]["role"] == msg["role"]
            and "tool_calls" not in merged[-1]
            and is_plain
            and msg["role"] != "tool"
        ):
            merged[-1] = {
                **merged[-1],
                "content": merged[-1]["content"] + "\n" + msg["content"],
            }
        else:
            merged.append(dict(msg))

    return merged


# ------------------------------------------------------------------
# Tool format conversion
# ------------------------------------------------------------------


def _to_ollama_tool(tool: dict[str, Any]) -> dict[str, Any]:
    """Convert from the internal tool schema to Ollama's function format.

    Internal format (used by AgentToolRegistry.schema()):
        {"type": "function", "name": "x", "description": "y", "parameters": {...}}

    Ollama/OpenAI format:
        {"type": "function", "function": {"name": "x", "description": "y", "parameters": {...}}}
    """
    if "function" in tool:
        return tool  # already in Ollama/OpenAI wrapping — pass through
    return {
        "type": "function",
        "function": {
            "name": tool.get("name", ""),
            "description": tool.get("description", ""),
            "parameters": tool.get("parameters", {}),
        },
    }


# ------------------------------------------------------------------
# Tool call parsing
# ------------------------------------------------------------------


def _parse_tool_calls(msg: Any) -> list[ToolCall]:
    """Extract ToolCall objects from an Ollama Message response."""
    raw = getattr(msg, "tool_calls", None) or []
    tool_calls: list[ToolCall] = []
    for tc in raw:
        fn = getattr(tc, "function", None)
        if fn is None:
            continue
        name = getattr(fn, "name", "") or ""
        arguments: dict[str, Any] = getattr(fn, "arguments", {}) or {}
        if not isinstance(arguments, dict):
            try:
                arguments = json.loads(str(arguments))
            except (json.JSONDecodeError, TypeError):
                arguments = {"_raw": str(arguments)}
        tool_calls.append(
            ToolCall(
                id=f"call_{uuid.uuid4().hex[:12]}",
                name=name,
                arguments=arguments,
            )
        )
    return tool_calls
