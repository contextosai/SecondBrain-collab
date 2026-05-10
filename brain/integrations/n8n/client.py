"""HTTP client for the n8n REST API.

Handles:
  - auth (X-N8N-API-KEY header)
  - timeout / retry
  - structured error mapping
  - secret redaction in logs

All config comes from env vars (no default secrets, fail-fast if unset).

  SB_N8N_BASE_URL          base URL of the n8n instance  (required when enabled)
  SB_N8N_API_KEY           n8n API key                   (required when enabled)
  SB_N8N_TIMEOUT_SECONDS   per-request timeout           (default: 30)
  SB_N8N_MAX_RETRIES       max retries on transient err  (default: 2)

MCP migration path
------------------
n8n ships a native MCP server node (``n8n-nodes-mcp``).  When it is
configured, register n8n as an ``RegisteredMCPServer`` in the existing
``brain/mcp/`` registry and use ``MCPClient`` instead of this HTTP client.
Set ``transport="streamable_http"`` and ``url`` to the n8n MCP endpoint.
This HTTP adapter is the fallback when MCP is not available.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from .contracts import N8nResult, N8nWorkflowSpec

logger = logging.getLogger(__name__)

# Keys redacted in debug logs — never log their values
_REDACT_KEYS = frozenset({"api_key", "apikey", "token", "secret", "password", "auth"})


def _redact(d: Any, *, max_depth: int = 3) -> Any:
    """Recursively redact sensitive keys from a dict for safe logging."""
    if max_depth <= 0 or not isinstance(d, dict):
        return d
    return {
        k: "***REDACTED***" if k.lower() in _REDACT_KEYS else _redact(v, max_depth=max_depth - 1)
        for k, v in d.items()
    }


class N8nConfigError(RuntimeError):
    """Raised when required n8n configuration is missing."""


class N8nClient:
    """Minimal HTTP client for invoking n8n webhook and REST endpoints.

    Uses stdlib ``urllib`` only — no additional dependencies required.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_s: int | None = None,
        max_retries: int | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("SB_N8N_BASE_URL") or "").rstrip("/")
        self._api_key = api_key or os.environ.get("SB_N8N_API_KEY") or ""
        self.timeout_s = int(os.environ.get("SB_N8N_TIMEOUT_SECONDS") or timeout_s or 30)
        self.max_retries = int(os.environ.get("SB_N8N_MAX_RETRIES") or max_retries or 2)
        self._last_retry_count = 0

    def _require_config(self) -> None:
        if not self.base_url:
            raise N8nConfigError(
                "SB_N8N_BASE_URL is required when n8n integration is enabled.\n"
                "Set it in your .env file: SB_N8N_BASE_URL=http://localhost:5678"
            )
        if not self._api_key:
            raise N8nConfigError(
                "SB_N8N_API_KEY is required when n8n integration is enabled.\n"
                "Set it in your .env file: SB_N8N_API_KEY=your-api-key"
            )

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "X-N8N-API-KEY": self._api_key,
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Make a single HTTP request; returns parsed JSON response."""
        self._require_config()
        url = urljoin(self.base_url + "/", path.lstrip("/"))
        data = json.dumps(body).encode() if body is not None else None
        req = Request(url, data=data, headers=self._headers(), method=method)

        logger.debug("n8n → %s %s body=%s", method, url, _redact(body or {}))
        try:
            with urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise RuntimeError(f"n8n HTTP {exc.code} for {method} {url}: {raw[:500]}") from exc
        except URLError as exc:
            raise RuntimeError(
                f"n8n unreachable at {url}: {exc.reason}. "
                "Check SB_N8N_BASE_URL and that the n8n daemon is running."
            ) from exc

        try:
            result: dict[str, Any] = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            result = {"_raw": raw}
        logger.debug("n8n ← %s", _redact(result))
        return result

    def _request_with_retry(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        max_retries: int | None = None,
    ) -> dict[str, Any]:
        """Execute request with exponential back-off on transient errors."""
        last_exc: Exception | None = None
        retry_limit = self.max_retries if max_retries is None else max(0, int(max_retries))
        self._last_retry_count = 0
        for attempt in range(retry_limit + 1):
            try:
                self._last_retry_count = attempt
                return self._request(method, path, body)
            except RuntimeError as exc:
                last_exc = exc
                self._last_retry_count = attempt
                # Only retry on connection errors, not HTTP 4xx
                if "unreachable" in str(exc) and attempt < retry_limit:
                    wait = 0.5 * (2**attempt)
                    logger.warning(
                        "n8n transient error (attempt %d/%d): %s — retrying in %.1fs",
                        attempt + 1,
                        retry_limit + 1,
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
        """Return True if the n8n instance is reachable and authenticated."""
        try:
            self._request("GET", "/api/v1/workflows?limit=1")
            return True
        except Exception as exc:
            logger.debug("n8n health check failed: %s", exc)
            return False

    def list_workflows(self) -> list[dict[str, Any]]:
        """Return all workflows from the n8n instance."""
        resp = self._request_with_retry("GET", "/api/v1/workflows")
        return resp.get("data", [])

    def invoke_workflow(
        self,
        spec: N8nWorkflowSpec,
        inputs: dict[str, Any],
    ) -> N8nResult:
        """Invoke an n8n workflow via its configured webhook/API path.

        Returns a normalized ``N8nResult`` regardless of the n8n response shape.
        """
        t0 = time.monotonic()
        max_retries = max(0, int(spec.max_retries))
        try:
            raw = self._request_with_retry(
                spec.http_method,
                spec.webhook_path,
                inputs,
                max_retries=max_retries,
            )
            latency_ms = (time.monotonic() - t0) * 1000
            execution_id = raw.get("executionId") or raw.get("execution_id") or raw.get("id")
            retries = max(0, getattr(self, "_last_retry_count", 0))
            return N8nResult(
                workflow_id=spec.workflow_id,
                success=True,
                output=raw,
                execution_id=str(execution_id) if execution_id else None,
                latency_ms=latency_ms,
                retries=retries,
                transport_mode="http",
            )
        except Exception as exc:
            latency_ms = (time.monotonic() - t0) * 1000
            return N8nResult(
                workflow_id=spec.workflow_id,
                success=False,
                error_message=str(exc),
                latency_ms=latency_ms,
                retries=max(0, getattr(self, "_last_retry_count", 0)),
                transport_mode="http",
            )
