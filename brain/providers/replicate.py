"""Replicate prediction-backed chat provider adapter."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from brain.errors import ProviderError, ProviderUnavailableError, RateLimitError

from .base import LLMProvider, ProviderResult
from .cost import estimate_cost_usd
from .provider_registry import ProviderSpec

_VERSION_ID_RE = re.compile(r"^[a-f0-9]{64}$")
_INPUT_TOKEN_PATTERNS = (
    re.compile(r"Input token count:\s*(\d+)"),
    re.compile(r"Input text token count:\s*(\d+)"),
)
_OUTPUT_TOKEN_PATTERNS = (
    re.compile(r"Output token count:\s*(\d+)"),
    re.compile(r"Output text token count:\s*(\d+)"),
)


class ReplicateProvider(LLMProvider):
    """Replicate adapter using prediction creation plus polling."""

    def __init__(self, spec: ProviderSpec, model: str | None = None) -> None:
        self.spec = spec
        self.model = (
            model
            or (os.environ.get(spec.model_env, "").strip() if spec.model_env else "")
            or (spec.default_model or "")
        ).strip()
        self.api_token = os.environ.get(spec.api_key_env, "").strip() if spec.api_key_env else ""
        self.api_base = (
            os.environ.get(spec.api_base_env, "").strip() if spec.api_base_env else ""
        ) or (spec.default_api_base or "")
        self.api_base = self.api_base.rstrip("/")

    @property
    def name(self) -> str:
        return f"{self.spec.name}:{self.model or 'unconfigured'}"

    def _ensure_ready(self) -> None:
        if not self.model:
            raise ProviderError("SB_REPLICATE_MODEL is not set.", provider="replicate")
        if not self.api_token:
            raise ProviderError("REPLICATE_API_TOKEN is not set.", provider="replicate")
        if not self.api_base:
            raise ProviderError("SB_REPLICATE_API_BASE is not set.", provider="replicate")

    @staticmethod
    def _message_text(content: Any) -> str:
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") in {"text", "output_text"}:
                    text = str(item.get("text", "")).strip()
                    if text:
                        parts.append(text)
            return "\n".join(parts).strip()
        return ""

    @staticmethod
    def _is_version_id(value: str) -> bool:
        return bool(_VERSION_ID_RE.fullmatch(value))

    @staticmethod
    def _is_openai_family_model(model: str) -> bool:
        return model.startswith("openai/")

    def _build_prediction_request(
        self,
        messages: list[dict[str, Any]],
    ) -> tuple[str, dict[str, Any]]:
        system_parts: list[str] = []
        prompt_lines: list[str] = []
        replicate_messages: list[dict[str, str]] = []
        for message in messages:
            role = str(message.get("role", "")).strip()
            if role not in {"system", "user", "assistant"}:
                continue
            text = self._message_text(message.get("content", ""))
            if not text:
                continue
            if role == "system":
                system_parts.append(text)
            else:
                prompt_lines.append(f"{role.capitalize()}: {text}")
            replicate_messages.append({"role": role, "content": text})

        input_payload: dict[str, Any] = {}
        if self._is_openai_family_model(self.model):
            input_payload["messages"] = replicate_messages
        else:
            prompt = "\n\n".join(prompt_lines).strip()
            if prompt:
                input_payload["prompt"] = prompt
            if system_parts:
                input_payload["system_prompt"] = "\n".join(system_parts).strip()

        if not input_payload:
            raise ProviderError(
                "replicate requires at least one system, user, or assistant text message.",
                provider="replicate",
            )

        if self._is_version_id(self.model):
            return f"{self.api_base}/v1/predictions", {
                "version": self.model,
                "input": input_payload,
            }
        model_q = urllib.parse.quote(self.model, safe="/:-")
        return f"{self.api_base}/v1/models/{model_q}/predictions", {"input": input_payload}

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _request(
        self,
        url: str,
        *,
        method: str,
        payload: dict[str, Any] | None = None,
        timeout_s: int,
    ):
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url=url,
            data=body,
            headers=self._headers(),
            method=method,
        )
        return urllib.request.urlopen(request, timeout=timeout_s)

    @staticmethod
    def _extract_output(payload: dict[str, Any]) -> str:
        output = payload.get("output")
        if isinstance(output, str):
            return output.strip()
        if isinstance(output, list):
            return "".join(str(part) for part in output).strip()
        if isinstance(output, dict):
            if output.get("text"):
                return str(output.get("text", "")).strip()
            if output.get("response"):
                return str(output.get("response", "")).strip()
        return ""

    @staticmethod
    def _extract_usage(payload: dict[str, Any]) -> tuple[int, int]:
        logs = str(payload.get("logs") or "")
        input_tokens = 0
        output_tokens = 0
        for pattern in _INPUT_TOKEN_PATTERNS:
            match = pattern.search(logs)
            if match:
                input_tokens = int(match.group(1))
                break
        for pattern in _OUTPUT_TOKEN_PATTERNS:
            match = pattern.search(logs)
            if match:
                output_tokens = int(match.group(1))
                break
        return input_tokens, output_tokens

    @staticmethod
    def _raise_http_error(exc: urllib.error.HTTPError) -> None:
        body = exc.read().decode("utf-8", errors="replace")
        message = body or exc.reason or f"HTTP {exc.code}"
        try:
            payload = json.loads(body) if body else {}
            if isinstance(payload, dict):
                message = str(payload.get("detail") or payload.get("error") or message)
        except Exception:  # noqa: BLE001
            pass
        if exc.code == 429:
            raise RateLimitError(message=message, provider="replicate") from exc
        if exc.code >= 500:
            raise ProviderUnavailableError(message, provider="replicate") from exc
        raise ProviderError(message, provider="replicate", status_code=exc.code) from exc

    def _poll_prediction(self, prediction_url: str, *, timeout_s: int) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        last_payload: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            try:
                with self._request(
                    prediction_url,
                    method="GET",
                    payload=None,
                    timeout_s=max(1, min(timeout_s, 30)),
                ) as resp:
                    last_payload = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                self._raise_http_error(exc)
            except urllib.error.URLError as exc:
                raise ProviderUnavailableError(str(exc), provider="replicate") from exc
            status = str((last_payload or {}).get("status", "")).strip().lower()
            if status in {"succeeded", "failed", "canceled"}:
                return last_payload or {}
            time.sleep(2.0)
        raise ProviderUnavailableError(
            f"replicate prediction timed out after {timeout_s}s",
            provider="replicate",
        )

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
        if response_schema is not None:
            raise ProviderError(
                "replicate structured output is not supported by this adapter yet.",
                provider="replicate",
            )
        if thinking_budget_tokens > 0:
            raise ProviderError(
                "replicate extended thinking is not supported by this adapter yet.",
                provider="replicate",
            )
        if tools and tool_choice != "none":
            raise ProviderError(
                "replicate tool calling is not supported by this adapter yet.",
                provider="replicate",
            )

        create_url, request_payload = self._build_prediction_request(messages)
        try:
            with self._request(
                create_url,
                method="POST",
                payload=request_payload,
                timeout_s=timeout_s,
            ) as resp:
                initial = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            self._raise_http_error(exc)
        except urllib.error.URLError as exc:
            raise ProviderUnavailableError(str(exc), provider="replicate") from exc

        status = str(initial.get("status", "")).strip().lower()
        if status not in {"succeeded", "failed", "canceled"}:
            prediction_url = str(((initial.get("urls") or {}).get("get")) or "").strip()
            if not prediction_url and initial.get("id"):
                prediction_url = f"{self.api_base}/v1/predictions/{initial['id']}"
            if not prediction_url:
                raise ProviderUnavailableError(
                    "replicate prediction did not include a polling URL.",
                    provider="replicate",
                )
            payload = self._poll_prediction(prediction_url, timeout_s=timeout_s)
        else:
            payload = initial

        final_status = str(payload.get("status", "")).strip().lower()
        if final_status == "failed":
            raise ProviderError(
                str(payload.get("error") or "replicate prediction failed"),
                provider="replicate",
            )
        if final_status == "canceled":
            raise ProviderUnavailableError(
                "replicate prediction was canceled", provider="replicate"
            )

        input_tokens, output_tokens = self._extract_usage(payload)
        return ProviderResult(
            text=self._extract_output(payload),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=estimate_cost_usd(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            ),
            usage_available=bool(input_tokens or output_tokens),
        )
