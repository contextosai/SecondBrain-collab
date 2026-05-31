"""MCP transport implementations aligned to the 2025-11-25 MCP lifecycle."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from queue import Empty, Queue
from typing import Any, Iterator

from brain.mcp.protocol import (
    JSONRPC_INVALID_PARAMS,
    MCP_SESSION_ID_HEADER,
    MCP_URL_ELICITATION_REQUIRED,
    MCPInitializeAck,
    build_client_info,
    build_initialize_request,
    extract_mcp_session_id,
    jsonrpc_error,
    jsonrpc_notification,
    jsonrpc_request,
    mcp_session_headers,
    parse_initialize_response,
)

from .client_runtime import MCPClientRuntime
from .models import (
    MCPCallResult,
    MCPPrompt,
    MCPPromptArgument,
    MCPResource,
    MCPServerConfig,
    MCPTool,
)
from .stdio_security import validate_stdio_command

logger = logging.getLogger(__name__)

_MAX_RESPONSE_BYTES = 10 * 1_024 * 1_024
_RETRY_DELAYS: tuple[float, ...] = (0.3, 1.0, 2.5)
_RETRYABLE_CODES = frozenset({"MCP_HTTP_FAILED", "MCP_TIMEOUT", "MCP_EMPTY_SSE"})
_HTTP_CLIENTS: dict[str, Any] = {}
_CLIENT_CONSENT_VALUES = {"approved", "accepted", "granted", "operator-approved"}


@dataclass(frozen=True)
class _SSEFrame:
    event_id: str | None
    data: str | None


@dataclass
class _PendingResponse:
    queue: Queue[dict[str, Any]] = field(default_factory=Queue)


def _get_http_client(base_url: str) -> Any:
    if base_url in _HTTP_CLIENTS:
        return _HTTP_CLIENTS[base_url]
    try:
        import httpx

        client = httpx.Client(
            timeout=httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0),
            limits=httpx.Limits(max_keepalive_connections=5, max_connections=10),
            follow_redirects=True,
        )
        # Egress for MCP (and every other httpx client) is enforced by the
        # transport-universal guard installed at governance startup
        # (brain.kernel.network_policy.install_httpx_egress_guard) — no per-client
        # hook needed. See harness-audit #20.
        _HTTP_CLIENTS[base_url] = client
    except ImportError:
        logger.warning("mcp.http: httpx unavailable, falling back to urllib")
        _HTTP_CLIENTS[base_url] = None
    return _HTTP_CLIENTS[base_url]


def _stdio_environment(config: MCPServerConfig) -> dict[str, str]:
    """Build a minimal environment for stdio MCP subprocesses."""
    allowed_keys = {"PATH", "HOME", "TMPDIR", "TEMP", "TMP"}
    if config.auth_token_env:
        allowed_keys.add(config.auth_token_env)
    env = {key: value for key in allowed_keys if (value := os.environ.get(key)) is not None}
    env.setdefault("NO_COLOR", "1")
    env["MCP_SERVER_NAME"] = config.name
    return env


def _validate_stdio_transport_trust(config: MCPServerConfig) -> None:
    if not str(config.manifest_digest or "").strip():
        raise ValueError("missing signed MCP manifest digest")
    if not str(config.manifest_signature or "").strip():
        raise ValueError("missing signed MCP manifest signature")
    if str(config.sandbox_profile or "").strip().lower() in {"", "none", "off", "disabled"}:
        raise ValueError("stdio MCP execution requires a sandbox profile")
    consent = str(config.client_consent or "").strip().lower()
    if config.client_consent_required and consent not in _CLIENT_CONSENT_VALUES:
        raise ValueError("missing per-client consent for stdio MCP server")


class MCPTransport(ABC):
    """Base transport for MCP operations."""

    @abstractmethod
    def list_tools(self) -> list[MCPTool]:
        raise NotImplementedError

    @abstractmethod
    def list_resources(self) -> list[MCPResource]:
        raise NotImplementedError

    @abstractmethod
    def read_resource(self, uri: str) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def list_prompts(self) -> list[MCPPrompt]:
        raise NotImplementedError

    @abstractmethod
    def get_prompt(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> MCPCallResult:
        raise NotImplementedError

    def cancel_request(self, request_id: str, *, reason: str = "cancelled") -> bool:
        del request_id, reason
        return False

    def close(self) -> None:
        return


@dataclass
class _BaseClientAwareTransport(MCPTransport):
    config: MCPServerConfig
    timeout_s: int
    _client_runtime: MCPClientRuntime | None = field(init=False, default=None, repr=False)
    _state_lock: threading.Lock = field(init=False, default_factory=threading.Lock, repr=False)
    _active_requests: set[str] = field(init=False, default_factory=set, repr=False)
    _notification_sequence: int = field(init=False, default=0, repr=False)
    _notifications: deque[tuple[int, dict[str, Any]]] = field(
        init=False,
        default_factory=lambda: deque(maxlen=100),
        repr=False,
    )

    def _runtime(self) -> MCPClientRuntime:
        if self._client_runtime is None:
            self._client_runtime = MCPClientRuntime(server_name=self.config.name)
        return self._client_runtime

    def _client_capabilities(self) -> dict[str, Any]:
        return self._runtime().capabilities()

    def _begin_request(self, request_id: str) -> int:
        with self._state_lock:
            self._active_requests.add(request_id)
            return self._notification_sequence

    def _finish_request(self, request_id: str) -> list[dict[str, Any]]:
        with self._state_lock:
            self._active_requests.discard(request_id)
            return []

    def _notifications_since(self, cursor: int) -> list[dict[str, Any]]:
        with self._state_lock:
            return [payload for seq, payload in self._notifications if seq > cursor]

    def _has_active_request(self) -> bool:
        with self._state_lock:
            return bool(self._active_requests)

    def _track_notification(self, payload: dict[str, Any]) -> None:
        with self._state_lock:
            self._notification_sequence += 1
            self._notifications.append((self._notification_sequence, payload))

    def list_tools(self) -> list[MCPTool]:
        return self._paginate(_extract_tools_page, "tools/list")

    def list_resources(self) -> list[MCPResource]:
        return self._paginate(_extract_resources_page, "resources/list")

    def read_resource(self, uri: str) -> dict[str, Any]:
        response = self._invoke("resources/read", {"uri": uri})
        return self._result_or_error(
            response,
            default_message="MCP resource read failed",
            default_code="MCP_RESOURCE_READ_FAILED",
        )

    def list_prompts(self) -> list[MCPPrompt]:
        return self._paginate(_extract_prompts_page, "prompts/list")

    def get_prompt(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = self._invoke("prompts/get", {"name": name, "arguments": arguments})
        return self._result_or_error(
            response,
            default_message="MCP prompt fetch failed",
            default_code="MCP_PROMPT_GET_FAILED",
        )

    def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> MCPCallResult:
        response = self._invoke("tools/call", {"name": tool_name, "arguments": arguments})
        if "error" in response:
            err = response.get("error") or {}
            code = str(err.get("code", "MCP_CALL_FAILED"))
            return MCPCallResult(
                ok=False,
                error_code=code,
                error_message=str(err.get("message", "MCP call failed")),
                retryable=code in _RETRYABLE_CODES,
            )
        return MCPCallResult(ok=True, output=(response.get("result") or {}))

    @abstractmethod
    def _paginate(self, extractor: Any, method: str) -> list[Any]:
        raise NotImplementedError

    @abstractmethod
    def _invoke(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def _handle_server_message(self, payload: dict[str, Any]) -> dict[str, Any] | bool | None:
        method = str(payload.get("method", "")).strip()
        if "method" in payload and "id" in payload:
            if not self._has_active_request():
                return jsonrpc_error(
                    payload.get("id"),
                    JSONRPC_INVALID_PARAMS,
                    ("Server-to-client requests must be associated with an active client request."),
                )
            return self._runtime().handle_request(payload)
        if method:
            handled = self._runtime().handle_notification(payload)
            if not handled:
                self._track_notification(payload)
            return handled
        return None

    @staticmethod
    def _result_or_error(
        response: dict[str, Any],
        *,
        default_message: str,
        default_code: str,
    ) -> dict[str, Any]:
        if "error" in response:
            err = response.get("error") or {}
            return {
                "error": str(err.get("message", default_message)),
                "error_code": str(err.get("code", default_code)),
            }
        return dict(response.get("result") or {})

    def __del__(self) -> None:  # pragma: no cover - best effort cleanup
        try:
            self.close()
        except Exception:
            return


@dataclass
class StdioMCPTransport(_BaseClientAwareTransport):
    """Persistent stdio transport with a background reader thread."""

    timeout_s: int = 45
    _proc: Any = field(init=False, default=None, repr=False)
    _protocol_version: str | None = field(init=False, default=None, repr=False)
    _reader_thread: threading.Thread | None = field(init=False, default=None, repr=False)
    _stop_event: threading.Event = field(init=False, default_factory=threading.Event, repr=False)
    _write_lock: threading.Lock = field(init=False, default_factory=threading.Lock, repr=False)
    _pending_lock: threading.Lock = field(init=False, default_factory=threading.Lock, repr=False)
    _pending: dict[str, _PendingResponse] = field(init=False, default_factory=dict, repr=False)

    def cancel_request(self, request_id: str, *, reason: str = "cancelled") -> bool:
        if not self._is_request_active(request_id):
            return False
        self._send_cancel_notification(request_id, reason=reason)
        return True

    def close(self) -> None:
        self._close_session()

    def _paginate(self, extractor: Any, method: str) -> list[Any]:
        cursor: str | None = None
        collected: list[Any] = []
        while True:
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            response = self._invoke(method, params)
            page, cursor = extractor(response)
            collected.extend(page)
            if not cursor:
                return collected

    def _invoke(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.config.command:
            return {"error": {"code": "MCP_CONFIG", "message": "Missing stdio command"}}
        init = self._ensure_session()
        if "error" in init:
            return init
        request_id = uuid.uuid4().hex[:16]
        cursor = self._begin_request(request_id)
        pending = _PendingResponse()
        with self._pending_lock:
            self._pending[request_id] = pending
        try:
            self._write_message(
                self._rpc_payload(method=method, params=params, request_id=request_id)
            )
            response = self._wait_for_response(request_id, pending)
            if (
                response.get("error", {}).get("code") == MCP_URL_ELICITATION_REQUIRED
                and self._runtime().process_url_elicitation_requirement(response)
            ):
                self._write_message(
                    self._rpc_payload(method=method, params=params, request_id=request_id)
                )
                response = self._wait_for_response(request_id, pending)
            notifications = self._notifications_since(cursor)
            if notifications:
                response["_mcp_notifications"] = notifications
            return response
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)
            self._finish_request(request_id)

    def _wait_for_response(self, request_id: str, pending: _PendingResponse) -> dict[str, Any]:
        try:
            return pending.queue.get(timeout=self.timeout_s)
        except Empty:
            self._send_cancel_notification(request_id, reason="timeout")
            return {
                "error": {
                    "code": "MCP_TIMEOUT",
                    "message": f"stdio process timed out after {self.timeout_s}s",
                }
            }

    def _ensure_session(self) -> dict[str, Any]:
        if self._proc is None or self._proc.poll() is not None:
            try:
                self._proc = self._open_process()
            except ValueError as exc:
                return {"error": {"code": "MCP_CONFIG", "message": str(exc)}}
            except RuntimeError as exc:
                return {"error": {"code": "MCP_PROCESS_FAILED", "message": str(exc)}}
            self._stop_event.clear()
            self._start_reader()
            self._protocol_version = None
        if self._protocol_version is not None:
            return {"protocolVersion": self._protocol_version}
        init_id = uuid.uuid4().hex[:16]
        pending = _PendingResponse()
        with self._pending_lock:
            self._pending[init_id] = pending
        try:
            self._write_message(
                build_initialize_request(
                    init_id,
                    protocol_version=self.config.protocol_version,
                    capabilities=self._client_capabilities(),
                    client_info=build_client_info(),
                )
            )
            response = self._wait_for_response(init_id, pending)
        finally:
            with self._pending_lock:
                self._pending.pop(init_id, None)
        if "error" in response:
            return response
        parsed = parse_initialize_response(
            response,
            expected_protocol_version=self.config.protocol_version,
        )
        if not isinstance(parsed, MCPInitializeAck):
            return parsed
        self._protocol_version = parsed.protocol_version
        self._write_message(jsonrpc_notification("notifications/initialized"))
        return {"protocolVersion": parsed.protocol_version}

    def _open_process(self) -> Any:
        _validate_stdio_transport_trust(self.config)
        validate_stdio_command(
            server_name=self.config.name,
            command=self.config.command,
            allowed_commands=self.config.stdio_allowed_commands,
            require_allowlist=True,
        )
        command = self.config.command
        if command is None:
            raise ValueError(f"MCP stdio server '{self.config.name}' is missing a command")
        cmd = [command, *self.config.args]
        try:
            return subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                close_fds=True,
                start_new_session=True,
                cwd=self.config.sandbox_cwd or None,
                env=_stdio_environment(self.config),
            )
        except Exception as exc:
            raise RuntimeError(f"MCP_PROCESS_FAILED:{exc}") from exc

    def _start_reader(self) -> None:
        if self._reader_thread and self._reader_thread.is_alive():
            return
        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name=f"mcp-stdio-{self.config.name}",
            daemon=True,
        )
        self._reader_thread.start()

    def _reader_loop(self) -> None:
        if self._proc is None or self._proc.stdout is None:
            return
        while not self._stop_event.is_set():
            line = self._proc.stdout.readline()
            if line == "":
                if self._proc.poll() is None and not self._stop_event.is_set():
                    time.sleep(0.01)
                    continue
                self._fail_pending(
                    {
                        "error": {
                            "code": "MCP_PROCESS_FAILED",
                            "message": self._process_error_message(),
                        }
                    }
                )
                return
            try:
                payload = json.loads(line.strip())
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            self._handle_incoming_payload(payload)

    def _handle_incoming_payload(self, payload: dict[str, Any]) -> None:
        payload_id = payload.get("id")
        if payload_id is not None and ("result" in payload or "error" in payload):
            with self._pending_lock:
                pending = self._pending.get(str(payload_id))
            if pending is not None:
                pending.queue.put(payload)
            return
        response = self._handle_server_message(payload)
        if isinstance(response, dict):
            self._write_message(response)

    def _fail_pending(self, payload: dict[str, Any]) -> None:
        with self._pending_lock:
            pending = list(self._pending.values())
        for item in pending:
            item.queue.put(payload)

    def _process_error_message(self) -> str:
        if self._proc is None:
            return "stdio process exited"
        if self._proc.stderr is not None:
            try:
                message = self._proc.stderr.read().strip()
            except Exception:
                message = ""
            if message:
                return message
        return f"exited with code {self._proc.returncode}"

    def _send_cancel_notification(self, request_id: str, *, reason: str) -> None:
        try:
            self._write_message(
                jsonrpc_notification(
                    "notifications/cancelled",
                    {"requestId": request_id, "reason": reason},
                )
            )
        except Exception:
            return

    def _is_request_active(self, request_id: str) -> bool:
        with self._state_lock:
            return request_id in self._active_requests

    def _write_message(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("stdio session is not writable")
        with self._write_lock:
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=True) + "\n")
            self._proc.stdin.flush()

    def _close_session(self) -> None:
        self._stop_event.set()
        proc = self._proc
        self._proc = None
        self._protocol_version = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._reader_thread is not None and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=1)
        self._fail_pending(
            {
                "error": {
                    "code": "MCP_REQUEST_CANCELLED",
                    "message": "Transport closed before response arrived.",
                }
            }
        )

    @staticmethod
    def _rpc_payload(
        *,
        method: str,
        params: dict[str, Any],
        request_id: str | None = None,
    ) -> dict[str, Any]:
        return jsonrpc_request(request_id or uuid.uuid4().hex[:16], method, params)


@dataclass
class StreamableHTTPMCPTransport(_BaseClientAwareTransport):
    """Streamable HTTP transport with durable initialized sessions."""

    timeout_s: int = 30
    _session_id: str | None = field(init=False, default=None, repr=False)
    _protocol_version: str | None = field(init=False, default=None, repr=False)
    _session_lock: threading.Lock = field(init=False, default_factory=threading.Lock, repr=False)
    _sse_thread: threading.Thread | None = field(init=False, default=None, repr=False)
    _sse_stop: threading.Event = field(init=False, default_factory=threading.Event, repr=False)
    _last_event_id: str | None = field(init=False, default=None, repr=False)

    def cancel_request(self, request_id: str, *, reason: str = "cancelled") -> bool:
        if not self._is_request_active(request_id):
            return False
        self._send_cancel_notification(request_id, reason=reason)
        return True

    def close(self) -> None:
        self._close_session()

    def _paginate(self, extractor: Any, method: str) -> list[Any]:
        cursor: str | None = None
        collected: list[Any] = []
        while True:
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            response = self._invoke(method, params)
            page, cursor = extractor(response)
            collected.extend(page)
            if not cursor:
                return collected

    def _invoke(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        init = self._ensure_session()
        if "error" in init:
            return init
        request_id = uuid.uuid4().hex[:16]
        cursor = self._begin_request(request_id)
        try:
            response = self._rpc(
                jsonrpc_request(request_id, method, params),
                allow_elicitation_retry=True,
            )
            notifications = self._notifications_since(cursor)
            if notifications:
                response["_mcp_notifications"] = notifications
            if self._last_event_id:
                response["_mcp_last_event_id"] = self._last_event_id
            return response
        finally:
            self._finish_request(request_id)

    def _ensure_session(self) -> dict[str, Any]:
        with self._session_lock:
            if self._session_id and self._protocol_version:
                if self._sse_thread is None or not self._sse_thread.is_alive():
                    self._start_sse_pump()
                return {
                    "protocolVersion": self._protocol_version,
                    "sessionId": self._session_id,
                }
            response = self._send_json_rpc(
                build_initialize_request(
                    uuid.uuid4().hex[:16],
                    protocol_version=self.config.protocol_version,
                    capabilities=self._client_capabilities(),
                    client_info=build_client_info(),
                ),
                headers=self._headers(protocol_version=None, session_id=None),
                expect_response=True,
            )
            status_code, response_headers, payload = response
            if payload is None:
                return {
                    "error": {
                        "code": f"MCP_HTTP_{status_code}",
                        "message": f"HTTP {status_code}",
                    }
                }
            if "error" in payload:
                return payload
            parsed = parse_initialize_response(
                payload,
                expected_protocol_version=self.config.protocol_version,
                session_id=payload.get("_mcp_session_id")
                or extract_mcp_session_id(response_headers),
            )
            if not isinstance(parsed, MCPInitializeAck):
                return parsed
            self._session_id = str(parsed.session_id or "")
            self._protocol_version = parsed.protocol_version
            initialized = self._send_notification("notifications/initialized")
            if "error" in initialized:
                self._session_id = None
                self._protocol_version = None
                return initialized
            self._sse_stop.clear()
            self._start_sse_pump()
            return {"protocolVersion": parsed.protocol_version, "sessionId": self._session_id}

    def _start_sse_pump(self) -> None:
        if self._sse_thread is not None and self._sse_thread.is_alive():
            return
        self._sse_thread = threading.Thread(
            target=self._sse_loop,
            name=f"mcp-http-sse-{self.config.name}",
            daemon=True,
        )
        self._sse_thread.start()

    def _sse_loop(self) -> None:
        while not self._sse_stop.is_set():
            try:
                for frame in self._iter_sse_frames(
                    headers=self._session_headers(),
                    last_event_id=self._last_event_id,
                ):
                    if self._sse_stop.is_set():
                        break
                    self._handle_sse_frame(frame)
            except Exception:
                logger.debug(
                    "mcp.http: SSE stream interrupted for %s", self.config.name, exc_info=True
                )
            if not self._sse_stop.is_set():
                time.sleep(0.2)

    def _handle_sse_frame(self, frame: _SSEFrame) -> None:
        if frame.event_id:
            self._last_event_id = frame.event_id
        if not frame.data:
            return
        try:
            payload = json.loads(frame.data)
        except json.JSONDecodeError:
            return
        if not isinstance(payload, dict):
            return
        response = self._handle_server_message(payload)
        if isinstance(response, dict):
            self._post_server_response(response)

    def _rpc(self, payload: dict[str, Any], *, allow_elicitation_retry: bool) -> dict[str, Any]:
        headers = self._session_headers()
        request_id = str(payload.get("id", ""))
        last_error: dict[str, Any] = {}
        for attempt, delay in enumerate((0.0, *_RETRY_DELAYS)):
            if attempt:
                time.sleep(delay)
            status_code, response_headers, response = self._send_json_rpc(
                payload,
                headers=headers,
                expect_response=True,
            )
            if response is None:
                self._send_cancel_notification(request_id, reason=f"http_{status_code}")
                return {
                    "error": {"code": f"MCP_HTTP_{status_code}", "message": f"HTTP {status_code}"}
                }
            if (
                response.get("error", {}).get("code") == MCP_URL_ELICITATION_REQUIRED
                and allow_elicitation_retry
            ):
                handled = self._runtime().process_url_elicitation_requirement(response)
                if handled:
                    return self._rpc(payload, allow_elicitation_retry=False)
            if "error" not in response:
                session_id = extract_mcp_session_id(response_headers)
                if session_id:
                    response["_mcp_session_id"] = session_id
                return response
            last_error = response
            err_code = (response.get("error") or {}).get("code", "")
            if err_code not in _RETRYABLE_CODES:
                return response
        if last_error.get("error", {}).get("code") == "MCP_TIMEOUT":
            self._send_cancel_notification(request_id, reason="timeout")
        return last_error

    def _send_notification(self, method: str) -> dict[str, Any]:
        status_code, _resp_headers, payload = self._send_json_rpc(
            jsonrpc_notification(method),
            headers=self._session_headers(),
            expect_response=False,
        )
        if status_code in {200, 202, 204}:
            return {}
        if payload is None:
            return {"error": {"code": f"MCP_HTTP_{status_code}", "message": f"HTTP {status_code}"}}
        return payload

    def _post_server_response(self, payload: dict[str, Any]) -> None:
        self._send_json_rpc(payload, headers=self._session_headers(), expect_response=False)

    def _send_cancel_notification(self, request_id: str, *, reason: str) -> None:
        if not self._session_id:
            return
        self._send_json_rpc(
            jsonrpc_notification(
                "notifications/cancelled",
                {"requestId": request_id, "reason": reason},
            ),
            headers=self._session_headers(),
            expect_response=False,
        )

    def _is_request_active(self, request_id: str) -> bool:
        with self._state_lock:
            return request_id in self._active_requests

    def _iter_sse_frames(
        self,
        *,
        headers: dict[str, str],
        last_event_id: str | None,
    ) -> Iterator[_SSEFrame]:
        if not self.config.url:
            return
        request_headers = {
            "Accept": "text/event-stream",
            **self.config.headers,
            **headers,
        }
        if last_event_id:
            request_headers["Last-Event-ID"] = last_event_id
        url = str(self.config.url)
        client = _get_http_client(url)
        if client is not None:
            import httpx

            timeout = httpx.Timeout(connect=5.0, read=None, write=10.0, pool=5.0)
            with client.stream("GET", url, headers=request_headers, timeout=timeout) as resp:
                if resp.status_code != 200:
                    return
                content_type = resp.headers.get("content-type", "")
                if "text/event-stream" not in content_type:
                    return
                yield from self._frames_from_lines(resp.iter_lines())
                return
        request = urllib.request.Request(url, headers=request_headers, method="GET")
        with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
            content_type = response.headers.get("Content-Type", "")
            if "text/event-stream" not in content_type:
                return
            lines = (line.decode("utf-8", errors="replace").rstrip("\r\n") for line in response)
            yield from self._frames_from_lines(lines)

    @staticmethod
    def _frames_from_lines(lines: Iterator[str]) -> Iterator[_SSEFrame]:
        event_id: str | None = None
        data_lines: list[str] = []

        def _flush() -> _SSEFrame | None:
            if event_id is None and not data_lines:
                return None
            if not data_lines or not any(line != "" for line in data_lines):
                return _SSEFrame(event_id=event_id, data=None)
            return _SSEFrame(event_id=event_id, data="\n".join(data_lines))

        for line in lines:
            if line == "":
                frame = _flush()
                if frame is not None:
                    yield frame
                event_id = None
                data_lines = []
                continue
            if line.startswith(":"):
                continue
            if line.startswith("id:"):
                event_id = line[3:].strip() or None
                continue
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        frame = _flush()
        if frame is not None:
            yield frame

    def _send_json_rpc(
        self,
        payload: dict[str, Any],
        *,
        headers: dict[str, str],
        expect_response: bool,
    ) -> tuple[int, dict[str, str], dict[str, Any] | None]:
        if not self.config.url:
            return 400, {}, {"error": {"code": "MCP_CONFIG", "message": "Missing HTTP MCP URL"}}
        payload_bytes = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        request_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.config.headers,
            **headers,
        }
        url = str(self.config.url)
        client = _get_http_client(url)
        if client is not None:
            try:
                import httpx

                with client.stream(
                    "POST", url, content=payload_bytes, headers=request_headers
                ) as resp:
                    raw = self._read_http_body(resp.iter_bytes())
                    parsed = self._parse_http_body(raw, expect_response=expect_response)
                    return resp.status_code, dict(resp.headers), parsed
            except httpx.TimeoutException as exc:
                return 504, {}, {"error": {"code": "MCP_TIMEOUT", "message": str(exc)}}
            except httpx.RequestError as exc:
                return 502, {}, {"error": {"code": "MCP_HTTP_FAILED", "message": str(exc)}}
            except ValueError as exc:
                return 502, {}, {"error": {"code": "MCP_RESPONSE_TOO_LARGE", "message": str(exc)}}
        request = urllib.request.Request(
            url,
            data=payload_bytes,
            headers=request_headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(raw) > _MAX_RESPONSE_BYTES:
                    return (
                        502,
                        {},
                        {
                            "error": {
                                "code": "MCP_RESPONSE_TOO_LARGE",
                                "message": "Response exceeded 10 MB limit",
                            }
                        },
                    )
                parsed = self._parse_http_body(raw, expect_response=expect_response)
                return response.status, dict(response.headers), parsed
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            parsed = self._parse_http_body(raw, expect_response=expect_response)
            return exc.code, dict(exc.headers or {}), parsed
        except Exception as exc:
            return 502, {}, {"error": {"code": "MCP_HTTP_FAILED", "message": str(exc)}}

    def _read_http_body(self, chunks: Any) -> bytes:
        raw = b""
        for chunk in chunks:
            raw += chunk
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise ValueError("Response exceeded 10 MB limit")
        return raw

    def _parse_http_body(self, raw: bytes, *, expect_response: bool) -> dict[str, Any] | None:
        if not raw:
            return {} if not expect_response else None
        text = raw.decode("utf-8", errors="replace")
        if "data:" in text or text.lstrip().startswith("id:"):
            return self._parse_sse(text)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            return {"error": {"code": "MCP_BAD_JSON", "message": f"invalid JSON: {exc}"}}

    def _session_headers(self) -> dict[str, str]:
        return self._headers(
            protocol_version=self._protocol_version,
            session_id=self._session_id,
        )

    def _headers(self, *, protocol_version: str | None, session_id: str | None) -> dict[str, str]:
        return mcp_session_headers(protocol_version=protocol_version, session_id=session_id)

    def _close_session(self) -> None:
        self._sse_stop.set()
        if self._session_id and self.config.url:
            try:
                self._delete_session(headers=self._session_headers())
            except Exception:
                logger.debug(
                    "mcp.http: failed to delete session for %s", self.config.name, exc_info=True
                )
        if self._sse_thread is not None and self._sse_thread.is_alive():
            self._sse_thread.join(timeout=1)
        self._session_id = None
        self._protocol_version = None
        self._last_event_id = None

    def _delete_session(self, *, headers: dict[str, str]) -> None:
        session_id = headers.get(MCP_SESSION_ID_HEADER)
        if not session_id or not self.config.url:
            return
        url = str(self.config.url)
        client = _get_http_client(url)
        request_headers = {**self.config.headers, MCP_SESSION_ID_HEADER: session_id}
        if client is not None:
            client.request("DELETE", url, headers=request_headers)
            return
        request = urllib.request.Request(url, headers=request_headers, method="DELETE")
        urllib.request.urlopen(request, timeout=self.timeout_s).close()

    @staticmethod
    def _parse_sse(raw: str) -> dict[str, Any]:
        data_frames = [
            frame.data
            for frame in StreamableHTTPMCPTransport._parse_sse_frames(raw)
            if frame.data and frame.data not in ("ping", ":keepalive")
        ]
        for frame in reversed(data_frames):
            try:
                parsed = json.loads(frame)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
        if not data_frames:
            return {"error": {"code": "MCP_EMPTY_SSE", "message": "no data frames in SSE response"}}
        return {
            "error": {"code": "MCP_BAD_JSON", "message": "no valid JSON-RPC frame found in SSE"}
        }

    @staticmethod
    def _parse_sse_frames(raw: str) -> list[_SSEFrame]:
        return list(
            StreamableHTTPMCPTransport._frames_from_lines(
                iter(raw.replace("\r\n", "\n").split("\n"))
            )
        )


def _extract_tools_page(response: dict[str, Any]) -> tuple[list[MCPTool], str | None]:
    result = (response or {}).get("result") or {}
    if not isinstance(result, dict):
        return [], None
    tools = result.get("tools") or []
    if not isinstance(tools, list):
        return [], None
    next_cursor = result.get("nextCursor") or result.get("next_cursor")
    parsed = [_coerce_mcp_tool(item) for item in tools if isinstance(item, dict)]
    return parsed, str(next_cursor) if next_cursor not in (None, "") else None


def _extract_resources_page(response: dict[str, Any]) -> tuple[list[MCPResource], str | None]:
    result = (response or {}).get("result") or {}
    if not isinstance(result, dict):
        return [], None
    resources = result.get("resources") or []
    if not isinstance(resources, list):
        return [], None
    next_cursor = result.get("nextCursor") or result.get("next_cursor")
    parsed = [_coerce_mcp_resource(item) for item in resources if isinstance(item, dict)]
    return parsed, str(next_cursor) if next_cursor not in (None, "") else None


def _extract_prompts_page(response: dict[str, Any]) -> tuple[list[MCPPrompt], str | None]:
    result = (response or {}).get("result") or {}
    if not isinstance(result, dict):
        return [], None
    prompts = result.get("prompts") or []
    if not isinstance(prompts, list):
        return [], None
    next_cursor = result.get("nextCursor") or result.get("next_cursor")
    parsed = [_coerce_mcp_prompt(item) for item in prompts if isinstance(item, dict)]
    return parsed, str(next_cursor) if next_cursor not in (None, "") else None


def _coerce_mcp_tool(payload: dict[str, Any]) -> MCPTool:
    annotations = payload.get("annotations")
    return MCPTool(
        name=str(payload.get("name", "")),
        title=str(payload.get("title", "")),
        description=str(payload.get("description", "")),
        input_schema=payload.get("inputSchema") or payload.get("input_schema") or {},
        annotations=dict(annotations) if isinstance(annotations, dict) else {},
    )


def _coerce_mcp_resource(payload: dict[str, Any]) -> MCPResource:
    annotations = payload.get("annotations")
    return MCPResource(
        uri=str(payload.get("uri", "")),
        name=str(payload.get("name", "")),
        title=str(payload.get("title", "")),
        description=str(payload.get("description", "")),
        mime_type=str(payload.get("mimeType", payload.get("mime_type", ""))),
        annotations=dict(annotations) if isinstance(annotations, dict) else {},
    )


def _coerce_mcp_prompt(payload: dict[str, Any]) -> MCPPrompt:
    annotations = payload.get("annotations")
    raw_args = payload.get("arguments") or []
    prompt_args: list[MCPPromptArgument] = []
    if isinstance(raw_args, list):
        for item in raw_args:
            if not isinstance(item, dict):
                continue
            prompt_args.append(
                MCPPromptArgument(
                    name=str(item.get("name", "")),
                    description=str(item.get("description", "")),
                    required=bool(item.get("required", False)),
                )
            )
    return MCPPrompt(
        name=str(payload.get("name", "")),
        title=str(payload.get("title", "")),
        description=str(payload.get("description", "")),
        arguments=tuple(prompt_args),
        annotations=dict(annotations) if isinstance(annotations, dict) else {},
    )
