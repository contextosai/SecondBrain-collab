"""Reusable OpenAI-compatible chat provider adapters."""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterator

from brain.errors import ProviderError, ProviderUnavailableError, RateLimitError

from .base import LLMProvider, ProviderResult, StreamEvent, ToolCall
from .cost import estimate_cost_usd
from .provider_registry import ProviderSpec

_VERTEX_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


def _join_v1_url(api_base: str, path: str) -> str:
    base = api_base.rstrip("/")
    suffix = path.lstrip("/")
    if base.endswith("/v1"):
        return f"{base}/{suffix}"
    return f"{base}/v1/{suffix}"


def _json_loads(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {"_raw": raw}
    return value if isinstance(value, dict) else {"value": value}


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in {"text", "output_text"}:
                text = str(item.get("text", "")).strip()
                if text:
                    parts.append(text)
        return "\n".join(parts).strip()
    return ""


def _usage_int(usage: dict[str, Any], key: str, default: int = 0) -> int:
    return int(usage.get(key, default) or default)


def _cache_counts_from_usage(usage: dict[str, Any]) -> tuple[int, int]:
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    if not isinstance(details, dict):
        return 0, 0
    cache_read_tokens = int(
        details.get("cached_tokens")
        or details.get("cache_read_tokens")
        or details.get("cached_input_tokens")
        or 0
    )
    cache_write_tokens = int(
        details.get("cache_creation_tokens")
        or details.get("cache_creation_input_tokens")
        or details.get("cache_write_tokens")
        or 0
    )
    return cache_read_tokens, cache_write_tokens


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    raw = str(value).strip()
    try:
        return max(0.0, float(raw))
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass
    try:
        retry_at = parsedate_to_datetime(raw)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())


class OpenAICompatibleProvider(LLMProvider):
    """Provider for APIs that implement the Chat Completions surface."""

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
        suffix = self.model or "unconfigured"
        return f"{self.spec.name}:{suffix}"

    def _ensure_ready(self) -> None:
        if not self.model:
            model_env = self.spec.model_env or "model env"
            raise ProviderError(
                f"{self.spec.name} model is not configured. Set {model_env} or pass --model.",
                provider=self.spec.name,
            )
        if not self.api_base:
            base_env = self.spec.api_base_env or "base URL env"
            raise ProviderError(
                f"{self.spec.name} API base is not configured. Set {base_env}.",
                provider=self.spec.name,
            )
        if self.spec.api_key_env and not self.spec.api_key_optional and not self.api_key:
            raise ProviderError(
                f"{self.spec.api_key_env} is not set.",
                provider=self.spec.name,
            )

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", **self.spec.extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _request_url(self) -> str:
        return _join_v1_url(self.api_base, "chat/completions")

    def _request(
        self,
        payload: dict[str, Any],
        *,
        timeout_s: int,
        stream: bool,
    ):
        request = urllib.request.Request(
            url=self._request_url(),
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        return urllib.request.urlopen(request, timeout=timeout_s)

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str,
        *,
        stream: bool,
        response_format: dict[str, Any] | None,
        response_schema: dict[str, Any] | None,
        extras: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._convert_messages(messages),
            "stream": stream,
        }
        # Per-call kwargs (typically from AgentDefinition.model_settings)
        # take precedence over instance defaults. Each is only added to
        # the payload when explicitly set so existing callers that pass
        # no extras see exactly the previous behaviour. The OpenAI Chat
        # Completions API accepts these fields by name.
        for key in (
            "max_tokens",
            "temperature",
            "top_p",
            "presence_penalty",
            "frequency_penalty",
            "seed",
            "stop",
        ):
            if extras and key in extras and extras[key] is not None:
                payload[key] = extras[key]
        if tools:
            payload["tools"] = self._convert_tools(tools)
            payload["tool_choice"] = self._convert_tool_choice(tool_choice)
        elif tool_choice == "none":
            payload["tool_choice"] = "none"
        if response_format is not None:
            payload["response_format"] = response_format
        elif response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "structured_output",
                    "schema": response_schema,
                    "strict": True,
                },
            }

        # OpenAI's automatic prompt cache routes requests to the same cache
        # slot when the prefix matches; a stable ``prompt_cache_key`` improves
        # routing across the load-balanced API fleet and is documented as the
        # recommended way to maximise cache hit rate. Gate to native OpenAI
        # and Azure-OpenAI — other OpenAI-compatible servers may reject the
        # unknown field.
        if self.spec.family in {"openai", "azure_openai"}:
            cache_key = self._derive_prompt_cache_key(messages, tools)
            if cache_key:
                payload["prompt_cache_key"] = cache_key
        return payload

    @staticmethod
    def _derive_prompt_cache_key(
        messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> str:
        """Hash the stable prefix (system + tool defs) into a routing key.

        Two requests with the same system prompt and tool schema get the
        same key, so OpenAI's cache router pins them to the same backend.
        Per-turn dynamic content (user message, history, retrieved context)
        is intentionally excluded.
        """
        parts: list[str] = []
        for msg in messages:
            if msg.get("role") != "system":
                continue
            if not msg.get("cache_stable"):
                continue
            parts.append(str(msg.get("content", "")))
        if not parts:
            for msg in messages:
                if msg.get("role") == "system":
                    parts.append(str(msg.get("content", "")))
                    break
        for tool in tools:
            if tool.get("type") != "function":
                continue
            parts.append(str(tool.get("name", "")))
            parts.append(str(tool.get("description", "")))
        if not parts:
            return ""
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:32]

    @staticmethod
    def _convert_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for msg in messages:
            role = str(msg.get("role", "")).strip()
            if role in {"system", "user", "assistant"}:
                converted.append({"role": role, "content": str(msg.get("content", ""))})
                continue
            if role == "assistant_tool_calls":
                tool_calls = []
                for tc in msg.get("tool_calls", []) or []:
                    name = str(tc.get("name", "")).strip()
                    if not name:
                        continue
                    tool_calls.append(
                        {
                            "id": str(tc.get("id", "")).strip() or f"call_{uuid.uuid4().hex[:12]}",
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(tc.get("arguments", {})),
                            },
                        }
                    )
                if tool_calls:
                    converted.append({"role": "assistant", "content": "", "tool_calls": tool_calls})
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
                        "description": str(tool.get("description", "")),
                        "parameters": tool.get("parameters")
                        or {"type": "object", "properties": {}},
                    },
                }
            )
        return converted

    @staticmethod
    def _convert_tool_choice(tool_choice: str) -> str | dict[str, Any]:
        if tool_choice.startswith("tool:"):
            return {"type": "function", "function": {"name": tool_choice[5:]}}
        if tool_choice in {"auto", "none", "required"}:
            return tool_choice
        return "auto"

    @staticmethod
    def _tool_calls_from_message(message: dict[str, Any]) -> list[ToolCall]:
        tool_calls: list[ToolCall] = []
        rows = message.get("tool_calls") or []
        if not rows and isinstance(message.get("function_call"), dict):
            rows = [
                {
                    "id": message.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": message.get("function_call"),
                }
            ]
        for row in rows:
            function = row.get("function") or {}
            name = str(function.get("name", "")).strip()
            if not name:
                continue
            args_raw = function.get("arguments") or "{}"
            arguments = args_raw if isinstance(args_raw, dict) else _json_loads(str(args_raw))
            tool_calls.append(
                ToolCall(
                    id=str(row.get("id", "")).strip() or f"call_{uuid.uuid4().hex[:12]}",
                    name=name,
                    arguments=arguments if isinstance(arguments, dict) else {"value": arguments},
                )
            )
        return tool_calls

    def _parse_response(self, payload: dict[str, Any]) -> ProviderResult:
        choices = payload.get("choices") or []
        message = ((choices[0] or {}).get("message") or {}) if choices else {}
        usage = payload.get("usage") or {}
        input_tokens = _usage_int(usage, "prompt_tokens")
        output_tokens = _usage_int(usage, "completion_tokens")
        cache_read_tokens, cache_write_tokens = _cache_counts_from_usage(usage)
        text = _message_text(message.get("content"))
        return ProviderResult(
            text=text,
            tool_calls=self._tool_calls_from_message(message),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_write_tokens,
            cost_usd=estimate_cost_usd(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_write_tokens=cache_write_tokens,
            ),
            usage_available=bool(usage),
        )

    def _raise_http_error(self, exc: urllib.error.HTTPError) -> None:
        provider_name = self.spec.name
        retry_after = exc.headers.get("retry-after") if exc.headers else None
        try:
            body = exc.read().decode("utf-8")
        except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            body = ""
        message = body or exc.reason or f"HTTP {exc.code}"
        try:
            parsed = json.loads(body) if body else {}
            if isinstance(parsed, dict):
                error = parsed.get("error")
                if isinstance(error, dict):
                    message = str(error.get("message") or message)
                elif error:
                    message = str(error)
        except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
        if exc.code == 429:
            raise RateLimitError(
                message=message,
                retry_after=_parse_retry_after(retry_after),
                provider=provider_name,
            ) from exc
        if exc.code >= 500:
            raise ProviderUnavailableError(message, provider=provider_name) from exc
        raise ProviderError(message, provider=provider_name, status_code=exc.code) from exc

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
        response_schema: dict[str, Any] | None = None,
        response_format: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> ProviderResult:
        self._ensure_ready()
        payload = self._build_payload(
            messages,
            tools,
            tool_choice,
            stream=False,
            response_format=response_format,
            response_schema=response_schema,
            extras=kwargs,
        )
        try:
            with self._request(payload, timeout_s=timeout_s, stream=False) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except (
            urllib.error.HTTPError
        ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            self._raise_http_error(exc)
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider=self.spec.name) from exc
        return self._parse_response(body)

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
        **kwargs: Any,
    ) -> Iterator[StreamEvent]:
        self._ensure_ready()
        payload = self._build_payload(
            messages,
            tools,
            tool_choice,
            stream=True,
            response_format=None,
            response_schema=None,
            extras=kwargs,
        )
        pending_tool_calls: dict[int, dict[str, str]] = {}
        input_tokens = 0
        output_tokens = 0
        cache_read_tokens = 0
        cache_write_tokens = 0
        usage_available = False

        try:
            with self._request(payload, timeout_s=timeout_s, stream=True) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(data_str)
                    except (
                        json.JSONDecodeError
                    ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                        continue

                    usage = chunk.get("usage") or {}
                    if usage:
                        usage_available = True
                        input_tokens = _usage_int(usage, "prompt_tokens", input_tokens)
                        output_tokens = _usage_int(usage, "completion_tokens", output_tokens)
                        cache_read_tokens, cache_write_tokens = _cache_counts_from_usage(usage)

                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        text = delta.get("content")
                        if isinstance(text, str) and text:
                            yield StreamEvent(type="text_delta", text=text)
                        for tc in delta.get("tool_calls") or []:
                            index = int(tc.get("index", 0) or 0)
                            entry = pending_tool_calls.setdefault(
                                index,
                                {
                                    "id": str(tc.get("id", "")).strip(),
                                    "name": "",
                                    "arguments": "",
                                },
                            )
                            if tc.get("id"):
                                entry["id"] = str(tc.get("id", "")).strip()
                            function = tc.get("function") or {}
                            if function.get("name"):
                                entry["name"] = str(function.get("name", "")).strip()
                            if function.get("arguments"):
                                entry["arguments"] += str(function.get("arguments", ""))
        except (
            urllib.error.HTTPError
        ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            self._raise_http_error(exc)
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider=self.spec.name) from exc

        for entry in pending_tool_calls.values():
            if not entry["name"]:
                continue
            arguments = _json_loads(entry["arguments"] or "{}")
            yield StreamEvent(
                type="tool_call_start",
                tool_call=ToolCall(
                    id=entry["id"] or f"call_{uuid.uuid4().hex[:12]}",
                    name=entry["name"],
                    arguments=arguments,
                ),
            )
        yield StreamEvent(
            type="done",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_write_tokens,
            cost_usd=estimate_cost_usd(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_write_tokens=cache_write_tokens,
            ),
            usage_available=usage_available,
        )


class AzureOpenAIProvider(OpenAICompatibleProvider):
    """Azure OpenAI chat provider using deployment-based chat completions."""

    def __init__(self, spec: ProviderSpec, model: str | None = None) -> None:
        super().__init__(spec, model=model)
        self.api_version = (
            os.environ.get(spec.api_version_env, "").strip() if spec.api_version_env else ""
        ) or (spec.default_api_version or "")

    def _ensure_ready(self) -> None:
        super()._ensure_ready()
        if not self.api_version:
            raise ProviderError("Azure API version is not configured.", provider=self.spec.name)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", **self.spec.extra_headers}
        if self.api_key:
            headers["api-key"] = self.api_key
        return headers

    def _request_url(self) -> str:
        base = self.api_base.rstrip("/")
        deployment = urllib.parse.quote(self.model, safe="")
        return (
            f"{base}/openai/deployments/{deployment}/chat/completions"
            f"?api-version={urllib.parse.quote(self.api_version, safe='')}"
        )

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str,
        *,
        stream: bool,
        response_format: dict[str, Any] | None,
        response_schema: dict[str, Any] | None,
        extras: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = super()._build_payload(
            messages,
            tools,
            tool_choice,
            stream=stream,
            response_format=response_format,
            response_schema=response_schema,
            extras=extras,
        )
        payload.pop("model", None)
        return payload


class VertexOpenAIProvider(OpenAICompatibleProvider):
    """Vertex AI OpenAI-compatible chat endpoint using ADC credentials."""

    def _ensure_ready(self) -> None:
        if not self.model:
            model_env = self.spec.model_env or "SB_VERTEX_MODEL"
            raise ProviderError(
                f"vertex model is not configured. Set {model_env} or pass --model.",
                provider=self.spec.name,
            )

    def _request_url(self) -> str:
        if self.api_base:
            return self.api_base.rstrip("/") + "/chat/completions"
        project = (
            os.environ.get("SB_VERTEX_PROJECT", "").strip()
            or os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
            or os.environ.get("GCLOUD_PROJECT", "").strip()
        )
        location = (
            os.environ.get("SB_VERTEX_LOCATION", "").strip()
            or os.environ.get("GOOGLE_CLOUD_LOCATION", "").strip()
            or "global"
        )
        if not project:
            raise ProviderError(
                "Vertex project is not configured. Set SB_VERTEX_PROJECT or GOOGLE_CLOUD_PROJECT.",
                provider=self.spec.name,
            )
        if location == "global":
            return (
                "https://aiplatform.googleapis.com/v1beta1/projects/"
                f"{urllib.parse.quote(project, safe='')}/locations/global/endpoints/openapi/chat/completions"  # noqa: E501
            )
        location_q = urllib.parse.quote(location, safe="")
        return (
            f"https://{location_q}-aiplatform.googleapis.com/v1beta1/projects/"
            f"{urllib.parse.quote(project, safe='')}/locations/{location_q}/endpoints/openapi/chat/completions"  # noqa: E501
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", **self.spec.extra_headers}
        headers["Authorization"] = f"Bearer {self._access_token()}"
        return headers

    def _access_token(self) -> str:
        try:
            import google.auth
            from google.auth.transport.requests import Request
        except Exception as exc:  # pragma: no cover - env dependent
            raise ProviderError(
                "google-auth is required for the vertex provider.",
                provider=self.spec.name,
            ) from exc
        credentials, _project = google.auth.default(scopes=[_VERTEX_SCOPE])
        credentials.refresh(Request())
        token = getattr(credentials, "token", "")
        if not token:
            raise ProviderUnavailableError(
                "Failed to obtain Vertex access token.", provider="vertex"
            )
        return str(token)
