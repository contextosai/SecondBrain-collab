"""AWS Bedrock Converse provider adapter."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

from brain.errors import ProviderError, ProviderUnavailableError, RateLimitError

from .base import LLMProvider, ProviderResult, ToolCall
from .cost import estimate_cost_usd
from .provider_registry import ProviderSpec

_DEFAULT_REGION = "us-east-1"
_SERVICE = "bedrock"
_STRUCTURED_OUTPUT_TOOL = "__structured_output__"


def _json_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _json_loads_dict(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {"_raw": raw}
    return value if isinstance(value, dict) else {"value": value}


class BedrockConverseProvider(LLMProvider):
    """Bedrock Converse adapter with SigV4 signing."""

    def __init__(self, spec: ProviderSpec, model: str | None = None) -> None:
        self.spec = spec
        self.model = (
            model
            or (os.environ.get(spec.model_env, "").strip() if spec.model_env else "")
            or (spec.default_model or "")
        ).strip()
        self.region = (
            os.environ.get("SB_BEDROCK_REGION", "").strip()
            or os.environ.get("AWS_REGION", "").strip()
            or os.environ.get("AWS_DEFAULT_REGION", "").strip()
            or _DEFAULT_REGION
        )
        self.aws_access_key_id = os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
        self.aws_secret_access_key = os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
        self.aws_session_token = os.environ.get("AWS_SESSION_TOKEN", "").strip()

    @property
    def name(self) -> str:
        return f"{self.spec.name}:{self.model or 'unconfigured'}"

    def _ensure_ready(self) -> None:
        if not self.model:
            raise ProviderError("SB_BEDROCK_MODEL is not set.", provider="bedrock")
        if not self.aws_access_key_id or not self.aws_secret_access_key:
            raise ProviderError(
                "AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY are required for bedrock.",
                provider="bedrock",
            )

    def _request_url(self) -> str:
        model_q = urllib.parse.quote(self.model, safe=":.")
        return f"https://bedrock-runtime.{self.region}.amazonaws.com/model/{model_q}/converse"

    @staticmethod
    def _text_blocks(content: Any) -> list[dict[str, Any]]:
        if isinstance(content, str):
            text = content.strip()
            return [{"text": text}] if text else []
        if isinstance(content, list):
            blocks: list[dict[str, Any]] = []
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") in {"text", "output_text"}:
                    text = str(item.get("text", "")).strip()
                    if text:
                        blocks.append({"text": text})
            return blocks
        return []

    def _convert_messages(
        self, messages: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Convert messages and return (system, conversation).

        For models that support Bedrock prompt caching, a ``cachePoint`` block
        is inserted after the last stable system block and after the last
        ``toolResult`` block in the conversation. Tools get their own cache
        point in ``_build_payload``. Stability is signalled by
        ``cache_stable=True`` on the source system message, matching the
        Anthropic provider convention.
        """
        cache_enabled = self._supports_prompt_cache()
        system: list[dict[str, Any]] = []
        last_stable_idx: int | None = None
        converted: list[dict[str, Any]] = []
        for message in messages:
            role = str(message.get("role", "")).strip()
            if role == "system":
                first_added: int | None = None
                for block in self._text_blocks(message.get("content", "")):
                    if first_added is None:
                        first_added = len(system)
                    system.append({"text": block["text"]})
                if first_added is not None and message.get("cache_stable"):
                    last_stable_idx = len(system) - 1
                continue
            if role in {"user", "assistant"}:
                blocks = self._text_blocks(message.get("content", ""))
                if blocks:
                    converted.append({"role": role, "content": blocks})
                continue
            if role == "assistant_tool_calls":
                blocks: list[dict[str, Any]] = []
                for tool_call in message.get("tool_calls", []) or []:
                    name = str(tool_call.get("name", "")).strip()
                    if not name:
                        continue
                    blocks.append(
                        {
                            "toolUse": {
                                "toolUseId": str(tool_call.get("id", "")).strip()
                                or f"call_{uuid.uuid4().hex[:12]}",
                                "name": name,
                                "input": tool_call.get("arguments") or {},
                            }
                        }
                    )
                if blocks:
                    converted.append({"role": "assistant", "content": blocks})
                continue
            if role == "tool":
                tool_call_id = str(message.get("tool_call_id", "")).strip()
                if not tool_call_id:
                    continue
                content = str(message.get("content", ""))
                converted.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "toolResult": {
                                    "toolUseId": tool_call_id,
                                    "content": [{"text": content}],
                                }
                            }
                        ],
                    }
                )

        if cache_enabled:
            # System: insert cachePoint after the last stable block (fall back
            # to the last block if no stability flag was supplied — matches the
            # Anthropic provider behaviour for legacy callers).
            if system:
                anchor = last_stable_idx if last_stable_idx is not None else len(system) - 1
                system.insert(anchor + 1, {"cachePoint": {"type": "default"}})

            # Conversation: insert cachePoint into the most-recent message that
            # contains a toolResult. Caches the agentic-loop prefix so next
            # turn re-reads everything up to that point.
            for msg in reversed(converted):
                if msg.get("role") != "user":
                    continue
                contents = msg.get("content") or []
                if any(isinstance(b, dict) and "toolResult" in b for b in contents):
                    contents.append({"cachePoint": {"type": "default"}})
                    break

        return system, converted

    def _supports_prompt_cache(self) -> bool:
        """Bedrock prompt caching is per-model; Claude and Nova families
        currently support cachePoint blocks. Other models reject them with a
        validation error, so we gate carefully and let an env override
        force-enable for newly-supported models.
        """
        forced = os.environ.get("SB_BEDROCK_PROMPT_CACHE", "").strip().lower()
        if forced in {"1", "true", "yes", "on"}:
            return True
        if forced in {"0", "false", "no", "off"}:
            return False
        model_lc = (self.model or "").lower()
        return any(token in model_lc for token in ("claude", "nova"))

    @staticmethod
    def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for tool in tools:
            if tool.get("type") != "function":
                continue
            name = str(tool.get("name", "")).strip()
            if not name:
                continue
            description = str(tool.get("description", "")).strip()
            converted.append(
                {
                    "toolSpec": {
                        "name": name,
                        "description": description or None,
                        "inputSchema": {
                            "json": tool.get("parameters") or {"type": "object", "properties": {}}
                        },
                    }
                }
            )
        return converted

    @staticmethod
    def _convert_tool_choice(tool_choice: str) -> dict[str, Any] | None:
        if tool_choice == "required":
            return {"any": {}}
        if tool_choice.startswith("tool:"):
            return {"tool": {"name": tool_choice[5:]}}
        if tool_choice == "auto":
            return {"auto": {}}
        return None

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str,
        *,
        response_schema: dict[str, Any] | None,
        thinking_budget_tokens: int,
    ) -> dict[str, Any]:
        system, converted_messages = self._convert_messages(messages)
        resolved_tools = list(tools)
        resolved_tool_choice = tool_choice
        if response_schema is not None:
            resolved_tools = [
                {
                    "type": "function",
                    "name": _STRUCTURED_OUTPUT_TOOL,
                    "description": "Produce a structured JSON response conforming to the schema.",
                    "parameters": response_schema,
                },
                *resolved_tools,
            ]
            resolved_tool_choice = f"tool:{_STRUCTURED_OUTPUT_TOOL}"
        payload: dict[str, Any] = {"messages": converted_messages}
        if system:
            payload["system"] = system
        if resolved_tools and resolved_tool_choice != "none":
            converted_tools = self._convert_tools(resolved_tools)
            if converted_tools and self._supports_prompt_cache():
                # Cache the entire tools prefix; the cachePoint block appears
                # as a peer of the toolSpec entries in the tools array.
                converted_tools.append({"cachePoint": {"type": "default"}})
            payload["toolConfig"] = {"tools": converted_tools}
            converted_choice = self._convert_tool_choice(resolved_tool_choice)
            if converted_choice is not None:
                payload["toolConfig"]["toolChoice"] = converted_choice
        if thinking_budget_tokens > 0:
            payload["additionalModelRequestFields"] = {
                "thinking": {"type": "enabled", "budget_tokens": thinking_budget_tokens}
            }
        return payload

    def _headers(self, *, url: str, body: bytes) -> dict[str, str]:
        now = dt.datetime.now(dt.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(body).hexdigest()
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc
        canonical_headers = {
            "content-type": "application/json",
            "host": host,
            "x-amz-date": amz_date,
            "x-amz-content-sha256": payload_hash,
        }
        if self.aws_session_token:
            canonical_headers["x-amz-security-token"] = self.aws_session_token
        signed_header_names = sorted(canonical_headers)
        canonical_request = "\n".join(
            [
                "POST",
                parsed.path or "/",
                "",
                "".join(f"{name}:{canonical_headers[name]}\n" for name in signed_header_names),
                ";".join(signed_header_names),
                payload_hash,
            ]
        )
        credential_scope = f"{date_stamp}/{self.region}/{_SERVICE}/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signing_key = self._signing_key(date_stamp)
        signature = hmac.new(
            signing_key,
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        authorization = (
            "AWS4-HMAC-SHA256 "
            f"Credential={self.aws_access_key_id}/{credential_scope}, "
            f"SignedHeaders={';'.join(signed_header_names)}, "
            f"Signature={signature}"
        )
        headers = {
            "Content-Type": "application/json",
            "Host": host,
            "X-Amz-Date": amz_date,
            "X-Amz-Content-Sha256": payload_hash,
            "Authorization": authorization,
        }
        if self.aws_session_token:
            headers["X-Amz-Security-Token"] = self.aws_session_token
        return headers

    def _signing_key(self, date_stamp: str) -> bytes:
        key_date = hmac.new(
            f"AWS4{self.aws_secret_access_key}".encode("utf-8"),
            date_stamp.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        key_region = hmac.new(key_date, self.region.encode("utf-8"), hashlib.sha256).digest()
        key_service = hmac.new(key_region, _SERVICE.encode("utf-8"), hashlib.sha256).digest()
        return hmac.new(key_service, b"aws4_request", hashlib.sha256).digest()

    def _request(self, payload: dict[str, Any], *, timeout_s: int):
        body = _json_dumps(payload).encode("utf-8")
        url = self._request_url()
        request = urllib.request.Request(
            url=url,
            data=body,
            headers=self._headers(url=url, body=body),
            method="POST",
        )
        return urllib.request.urlopen(request, timeout=timeout_s)

    @staticmethod
    def _parse_response(payload: dict[str, Any], *, model: str) -> ProviderResult:
        content = (((payload.get("output") or {}).get("message") or {}).get("content")) or []
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("text"):
                text_parts.append(str(block.get("text", "")))
            reasoning = ((block.get("reasoningContent") or {}).get("reasoningText")) or {}
            if isinstance(reasoning, dict) and reasoning.get("text"):
                thinking_parts.append(str(reasoning.get("text", "")))
            tool_use = block.get("toolUse") or {}
            if isinstance(tool_use, dict) and tool_use.get("name"):
                arguments = tool_use.get("input") or {}
                if not isinstance(arguments, dict):
                    arguments = {"value": arguments}
                tool_calls.append(
                    ToolCall(
                        id=str(tool_use.get("toolUseId", "")).strip()
                        or f"call_{uuid.uuid4().hex[:12]}",
                        name=str(tool_use.get("name", "")).strip(),
                        arguments=arguments,
                    )
                )
        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("inputTokens", 0) or 0)
        output_tokens = int(usage.get("outputTokens", 0) or 0)
        cache_read_tokens = int(usage.get("cacheReadInputTokens", 0) or 0)
        cache_write_tokens = int(usage.get("cacheWriteInputTokens", 0) or 0)
        return ProviderResult(
            text="\n".join(part for part in text_parts if part).strip(),
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_write_tokens,
            thinking_text="\n".join(part for part in thinking_parts if part).strip(),
            cost_usd=estimate_cost_usd(
                model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_write_tokens=cache_write_tokens,
            ),
            usage_available=bool(usage),
        )

    @staticmethod
    def _raise_http_error(exc: urllib.error.HTTPError) -> None:
        body = exc.read().decode("utf-8", errors="replace")
        message = body or exc.reason or f"HTTP {exc.code}"
        try:
            payload = json.loads(body) if body else {}
            if isinstance(payload, dict):
                message = str(payload.get("message") or payload.get("error") or message)
        except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
        if exc.code == 429:
            raise RateLimitError(message=message, provider="bedrock") from exc
        if exc.code >= 500:
            raise ProviderUnavailableError(message, provider="bedrock") from exc
        raise ProviderError(message, provider="bedrock", status_code=exc.code) from exc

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
            response_schema=response_schema,
            thinking_budget_tokens=thinking_budget_tokens,
        )
        try:
            with self._request(payload, timeout_s=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except (
            urllib.error.HTTPError
        ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            self._raise_http_error(exc)
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider="bedrock") from exc
        return self._parse_response(body, model=self.model)
