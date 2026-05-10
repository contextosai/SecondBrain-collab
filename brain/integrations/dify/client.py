"""HTTP client for the Dify REST API.

Handles:
  - bearer-token auth
  - chat / workflow / completion invocations
  - response normalization → DifyResult
  - timeout / retry
  - secret redaction in logs

Config (all from env):
  SB_DIFY_BASE_URL     base URL of the Dify API   (e.g. http://localhost/v1)
  SB_DIFY_API_KEY      Dify app API key            (app-xxxxxxxxxxxxxxxx)
  SB_DIFY_TIMEOUT      per-request timeout seconds (default: 60)
  SB_DIFY_MAX_RETRIES  max retries on transient err (default: 2)
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from .contracts import DifyAppSpec, DifyAppType, DifyResult

logger = logging.getLogger(__name__)

_REDACT_KEYS = frozenset({"api_key", "apikey", "token", "secret", "password", "authorization"})


def _redact(d: Any, *, max_depth: int = 3) -> Any:
    if max_depth <= 0 or not isinstance(d, dict):
        return d
    return {
        k: "***REDACTED***" if k.lower() in _REDACT_KEYS else _redact(v, max_depth=max_depth - 1)
        for k, v in d.items()
    }


def _app_env_suffix(app_id: str) -> str:
    """Convert a Dify app id into a stable env-var suffix."""
    suffix = re.sub(r"[^A-Za-z0-9]+", "_", app_id).strip("_").upper()
    return suffix or "DEFAULT"


class DifyConfigError(RuntimeError):
    """Raised when required Dify configuration is missing."""


class DifyClient:
    """Minimal HTTP client for invoking Dify REST endpoints."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_s: int | None = None,
        max_retries: int | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("SB_DIFY_BASE_URL") or "").rstrip("/")
        self._api_key = api_key or os.environ.get("SB_DIFY_API_KEY") or ""
        self.timeout_s = int(os.environ.get("SB_DIFY_TIMEOUT") or timeout_s or 60)
        self.max_retries = int(os.environ.get("SB_DIFY_MAX_RETRIES") or max_retries or 2)

    def _require_config(self) -> None:
        self._require_runtime_config(self.base_url, self._api_key)

    def _require_runtime_config(self, base_url: str, api_key: str) -> None:
        if not base_url:
            raise DifyConfigError(
                "SB_DIFY_BASE_URL is required when Dify integration is enabled.\n"
                "Set it in your .env file: SB_DIFY_BASE_URL=http://localhost/v1"
            )
        if not api_key:
            raise DifyConfigError(
                "SB_DIFY_API_KEY is required when Dify integration is enabled.\n"
                "Set it in your .env file: SB_DIFY_API_KEY=app-your-api-key"
            )

    def _resolve_config(self, spec: DifyAppSpec | None = None) -> tuple[str, str]:
        """Return the base URL and API key for the requested app."""
        if spec is None or spec.app_id.strip().lower() in {"", "default"}:
            return self.base_url, self._api_key

        suffix = _app_env_suffix(spec.app_id)
        scoped_base_url = os.environ.get(f"SB_DIFY_APP_{suffix}_BASE_URL", "").strip()
        scoped_api_key = os.environ.get(f"SB_DIFY_APP_{suffix}_API_KEY", "").strip()
        base_url = scoped_base_url or self.base_url
        if not scoped_api_key:
            raise DifyConfigError(
                f"No Dify API key configured for app_id {spec.app_id!r}.\n"
                f"Set SB_DIFY_APP_{suffix}_API_KEY for that app, or use app_id='default' "
                "with the global SB_DIFY_API_KEY."
            )
        return base_url, scoped_api_key

    def _headers(self, api_key: str) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        spec: DifyAppSpec | None = None,
    ) -> dict[str, Any]:
        base_url, api_key = self._resolve_config(spec)
        self._require_runtime_config(base_url, api_key)
        url = urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))
        data = json.dumps(body).encode() if body is not None else None
        req = Request(url, data=data, headers=self._headers(api_key), method=method)

        logger.debug("Dify → %s %s body=%s", method, url, _redact(body or {}))
        try:
            with urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise RuntimeError(f"Dify HTTP {exc.code} for {method} {url}: {raw[:500]}") from exc
        except URLError as exc:
            raise RuntimeError(
                f"Dify unreachable at {url}: {exc.reason}. "
                "Check SB_DIFY_BASE_URL and that the Dify daemon is running."
            ) from exc

        try:
            result: dict[str, Any] = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            result = {"_raw": raw}
        logger.debug("Dify ← %s", _redact(result))
        return result

    def _request_with_retry(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        spec: DifyAppSpec | None = None,
        max_retries: int | None = None,
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        retries = self.max_retries if max_retries is None else max(0, int(max_retries))
        for attempt in range(retries + 1):
            try:
                return self._request(method, path, body, spec=spec)
            except RuntimeError as exc:
                last_exc = exc
                if "unreachable" in str(exc) and attempt < retries:
                    wait = 0.5 * (2**attempt)
                    logger.warning(
                        "Dify transient error (attempt %d/%d): %s — retrying in %.1fs",
                        attempt + 1,
                        retries + 1,
                        exc,
                        wait,
                    )
                    time.sleep(wait)
                    continue
                raise
        raise last_exc  # type: ignore[misc]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def health_check(self) -> bool:
        """Return True if the Dify instance is reachable and API key is valid."""
        try:
            # The /info endpoint returns app metadata without side effects
            self._request("GET", "/info")
            return True
        except Exception as exc:
            logger.debug("Dify health check failed: %s", exc)
            return False

    @staticmethod
    def _normalize_usage(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            return {}
        allowed = ("prompt_tokens", "completion_tokens", "total_tokens", "latency_ms")
        return {key: raw[key] for key in allowed if key in raw}

    @staticmethod
    def _normalize_outputs(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            return {}
        normalized: dict[str, Any] = {}
        for key, value in raw.items():
            if isinstance(value, (str, int, float, bool)) or value is None:
                normalized[key] = value
            elif isinstance(value, list):
                normalized[key] = [
                    item
                    for item in value
                    if isinstance(item, (str, int, float, bool)) or item is None
                ]
            elif isinstance(value, dict):
                normalized[key] = {
                    nested_key: nested_value
                    for nested_key, nested_value in value.items()
                    if isinstance(nested_value, (str, int, float, bool)) or nested_value is None
                }
        return normalized

    def invoke_chat(
        self,
        spec: DifyAppSpec,
        query: str,
        inputs: dict[str, Any] | None = None,
        conversation_id: str | None = None,
        user: str = "secondbrain",
    ) -> DifyResult:
        """Invoke a Dify chat application."""
        body: dict[str, Any] = {
            "inputs": inputs or {},
            "query": query,
            "response_mode": "blocking",
            "user": user,
        }
        if conversation_id:
            body["conversation_id"] = conversation_id

        t0 = time.monotonic()
        try:
            raw = self._request_with_retry(
                "POST",
                "/chat-messages",
                body,
                spec=spec,
                max_retries=spec.max_retries,
            )
            latency_ms = (time.monotonic() - t0) * 1000
            usage = self._normalize_usage(raw.get("metadata", {}).get("usage", {}))
            return DifyResult(
                app_id=spec.app_id,
                success=True,
                answer=str(raw.get("answer") or ""),
                conversation_id=raw.get("conversation_id"),
                message_id=raw.get("id"),
                task_id=raw.get("task_id"),
                latency_ms=latency_ms,
                usage=usage,
            )
        except Exception as exc:
            latency_ms = (time.monotonic() - t0) * 1000
            return DifyResult(
                app_id=spec.app_id,
                success=False,
                error_message=str(exc),
                latency_ms=latency_ms,
            )

    def invoke_workflow(
        self,
        spec: DifyAppSpec,
        inputs: dict[str, Any] | None = None,
        user: str = "secondbrain",
    ) -> DifyResult:
        """Invoke a Dify workflow application."""
        body: dict[str, Any] = {
            "inputs": inputs or {},
            "response_mode": "blocking",
            "user": user,
        }
        t0 = time.monotonic()
        try:
            raw = self._request_with_retry(
                "POST",
                "/workflows/run",
                body,
                spec=spec,
                max_retries=spec.max_retries,
            )
            latency_ms = (time.monotonic() - t0) * 1000
            data = raw.get("data", {}) if isinstance(raw.get("data"), dict) else {}
            outputs = self._normalize_outputs(data.get("outputs", {}))
            return DifyResult(
                app_id=spec.app_id,
                success=data.get("status") != "failed",
                answer=str(outputs.get("answer", outputs.get("text", ""))),
                outputs=outputs,
                task_id=raw.get("task_id"),
                latency_ms=latency_ms,
                usage=self._normalize_usage(raw.get("metadata", {}).get("usage", {})),
            )
        except Exception as exc:
            latency_ms = (time.monotonic() - t0) * 1000
            return DifyResult(
                app_id=spec.app_id,
                success=False,
                error_message=str(exc),
                latency_ms=latency_ms,
            )

    def invoke(self, spec: DifyAppSpec, **kwargs: Any) -> DifyResult:
        """Dispatch to the right invocation method based on app_type."""
        if spec.app_type == DifyAppType.WORKFLOW:
            return self.invoke_workflow(spec, inputs=kwargs.get("inputs"))
        return self.invoke_chat(
            spec,
            query=kwargs.get("query", kwargs.get("message", "")),
            inputs=kwargs.get("inputs"),
            conversation_id=kwargs.get("conversation_id"),
        )
