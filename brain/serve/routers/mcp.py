"""Spec-aligned MCP Streamable HTTP router for ``sb serve``."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from threading import Lock
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from brain.mcp.protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_REQUEST_CANCELLED,
    MCP_JSONRPC_VERSION,
    MCP_PROTOCOL_VERSION,
    MCP_PROTOCOL_VERSION_HEADER,
    MCP_SERVER_NOT_INITIALIZED,
    MCP_SESSION_ID_HEADER,
    MCPServerSession,
    MCPServerSessionStore,
    build_initialize_result,
    build_server_info,
    jsonrpc_error,
    jsonrpc_notification,
    jsonrpc_success,
    mcp_session_headers,
    normalize_protocol_version,
    protocol_versions_match,
    supported_protocol_error,
)
from brain.serve.mcp import context_server

from ..auth import require_auth
from ..services import ServeServices


@dataclass(slots=True, frozen=True)
class _BufferedSSEMessage:
    event_id: str
    sequence: int
    payload: dict[str, Any]


class _SSEBuffer:
    def __init__(self) -> None:
        self._lock = Lock()
        self._sequences: dict[str, int] = {}
        self._messages: dict[str, list[_BufferedSSEMessage]] = {}

    def add(self, session_id: str, payload: dict[str, Any]) -> _BufferedSSEMessage:
        with self._lock:
            sequence = self._sequences.get(session_id, 0) + 1
            self._sequences[session_id] = sequence
            message = _BufferedSSEMessage(
                event_id=f"{session_id}:{sequence}",
                sequence=sequence,
                payload=payload,
            )
            bucket = self._messages.setdefault(session_id, [])
            bucket.append(message)
            if len(bucket) > 100:
                del bucket[:-100]
            return message

    def since(self, session_id: str, last_event_id: str | None) -> list[_BufferedSSEMessage]:
        with self._lock:
            bucket = list(self._messages.get(session_id, []))
        sequence = self.sequence_for_event_id(session_id, last_event_id)
        if sequence is None:
            return bucket
        return [message for message in bucket if message.sequence > sequence]

    def sequence_for_event_id(self, session_id: str, event_id: str | None) -> int | None:
        if not event_id:
            return None
        prefix = f"{session_id}:"
        if not event_id.startswith(prefix):
            return None
        try:
            return int(event_id[len(prefix) :])
        except ValueError:
            return None

    def clear(self, session_id: str) -> None:
        with self._lock:
            self._messages.pop(session_id, None)
            self._sequences.pop(session_id, None)


class _RequestTracker:
    def __init__(self) -> None:
        self._lock = Lock()
        self._active: set[tuple[str, str]] = set()
        self._cancelled: set[tuple[str, str]] = set()

    def begin(self, session_id: str, request_id: str) -> None:
        with self._lock:
            self._active.add((session_id, request_id))

    def finish(self, session_id: str, request_id: str) -> None:
        with self._lock:
            self._active.discard((session_id, request_id))
            self._cancelled.discard((session_id, request_id))

    def cancel(self, session_id: str, request_id: str) -> None:
        with self._lock:
            self._cancelled.add((session_id, request_id))

    def is_cancelled(self, session_id: str, request_id: str) -> bool:
        with self._lock:
            return (session_id, request_id) in self._cancelled

    def clear_session(self, session_id: str) -> None:
        with self._lock:
            self._active = {item for item in self._active if item[0] != session_id}
            self._cancelled = {item for item in self._cancelled if item[0] != session_id}


async def iter_sse_stream(
    request: Request,
    *,
    sse_buffer: _SSEBuffer,
    session_id: str,
    last_event_id: str | None,
    poll_interval_s: float = 0.25,
    keepalive_polls: int = 4,
) -> AsyncIterator[bytes]:
    next_sequence = sse_buffer.sequence_for_event_id(session_id, last_event_id) or 0
    if not last_event_id:
        yield f"id: {session_id}:primer\ndata:\n\n".encode("utf-8")
    idle_polls = 0
    while True:
        if await request.is_disconnected():
            return
        messages = sse_buffer.since(session_id, f"{session_id}:{next_sequence}")
        if messages:
            for message in messages:
                yield (
                    f"id: {message.event_id}\n"
                    f"data: {json.dumps(message.payload, ensure_ascii=True)}\n\n"
                ).encode("utf-8")
            next_sequence = messages[-1].sequence
            idle_polls = 0
            continue
        idle_polls += 1
        if idle_polls >= keepalive_polls:
            idle_polls = 0
            yield b": keepalive\n\n"
        await asyncio.sleep(poll_interval_s)


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()
    sessions = MCPServerSessionStore()
    sse_buffer = _SSEBuffer()
    request_tracker = _RequestTracker()
    logging_levels: dict[str, str] = {}

    def _validate_origin(request: Request) -> None:
        origin = request.headers.get("origin")
        if not origin:
            return
        allowed = {
            "http://localhost",
            "https://localhost",
            "http://127.0.0.1",
            "https://127.0.0.1",
        }
        request_origin = f"{request.url.scheme}://{request.url.hostname}"
        if origin not in allowed and origin != request_origin:
            raise HTTPException(
                status_code=403,
                detail=jsonrpc_error(
                    None,
                    JSONRPC_INVALID_REQUEST,
                    "Origin header is not allowed for this MCP server.",
                ),
            )

    def _instructions() -> str:
        return (
            "SecondBrain exposes read-only local context MCP features. "
            "Use the search_local_context tool for direct retrieval, "
            "summarize_local_context for prompt-driven summarization, "
            "and secondbrain://context/search{?query,limit} when a client prefers resources."
        )

    def _server_capabilities() -> dict[str, Any]:
        return {
            "logging": {},
            "completions": {},
            "prompts": {"listChanged": False},
            "resources": {"subscribe": False, "listChanged": False},
            "tools": {"listChanged": False},
        }

    def _require_session(request: Request) -> MCPServerSession:
        session_id = request.headers.get(MCP_SESSION_ID_HEADER)
        session = sessions.get(session_id)
        if session is None:
            raise HTTPException(
                status_code=400,
                detail=jsonrpc_error(
                    None, JSONRPC_INVALID_PARAMS, "Missing or invalid MCP session."
                ),
            )
        header_version = request.headers.get(MCP_PROTOCOL_VERSION_HEADER)
        if header_version and not protocol_versions_match(header_version, session.protocol_version):
            raise HTTPException(
                status_code=400,
                detail=jsonrpc_error(
                    None, JSONRPC_INVALID_PARAMS, "Unsupported MCP protocol version."
                ),
            )
        return session

    def _jsonrpc_message_type(body: dict[str, Any]) -> str:
        if "id" in body:
            return "request"
        if "method" in body:
            return "notification"
        return "unknown"

    def _tools_list_result() -> dict[str, Any]:
        return {"tools": context_server.list_tools()}

    def _prompts_list_result() -> dict[str, Any]:
        return {"prompts": context_server.list_prompts()}

    def _resources_list_result() -> dict[str, Any]:
        return {"resources": context_server.list_resources()}

    def _resource_templates_list_result() -> dict[str, Any]:
        return {"resourceTemplates": context_server.list_resource_templates()}

    def _empty_result() -> dict[str, Any]:
        return {}

    def _queue_log_message(
        session_id: str,
        *,
        level: str,
        data: Any,
        logger_name: str = "secondbrain.mcp",
    ) -> _BufferedSSEMessage:
        return sse_buffer.add(
            session_id,
            jsonrpc_notification(
                "notifications/message",
                {
                    "level": level,
                    "logger": logger_name,
                    "data": data,
                },
            ),
        )

    def _complete_result(params: dict[str, Any]) -> dict[str, Any]:
        ref = params.get("ref") or {}
        argument = params.get("argument") or {}
        context = params.get("context") or None
        if not isinstance(ref, dict):
            raise ValueError("ref must be an object")
        if not isinstance(argument, dict):
            raise ValueError("argument must be an object")
        if context is not None and not isinstance(context, dict):
            raise ValueError("context must be an object")
        return context_server.complete(ref, argument, context)

    def _call_tool_result(params: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(params.get("name", "")).strip()
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        payload = context_server.call_tool(tool_name, arguments)
        content = [{"type": "text", "text": str(payload.get("text", ""))}]
        return {
            "content": content,
            "structuredContent": {
                "query": payload.get("query"),
                "limit": payload.get("limit"),
                "count": payload.get("count"),
                "results": payload.get("results"),
                "error": payload.get("error"),
            },
            "isError": "error" in payload,
        }

    def _read_resource_result(params: dict[str, Any]) -> dict[str, Any]:
        uri = str(params.get("uri", "")).strip()
        if not uri:
            raise ValueError("uri is required")
        return context_server.read_resource(uri)

    def _get_prompt_result(params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name", "")).strip()
        if not name:
            raise ValueError("name is required")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        return context_server.get_prompt(name, arguments)

    def _set_logging_level(session: MCPServerSession, params: dict[str, Any]) -> dict[str, Any]:
        level = str(params.get("level", "")).strip().lower()
        allowed = {
            "debug",
            "info",
            "notice",
            "warning",
            "error",
            "critical",
            "alert",
            "emergency",
        }
        if level not in allowed:
            raise ValueError("level must be a valid MCP logging level")
        logging_levels[session.session_id] = level
        _queue_log_message(
            session.session_id,
            level=level,
            data=f"Logging level set to {level}.",
        )
        return _empty_result()

    def _sse_frame(event_id: str, payload: dict[str, Any] | None) -> bytes:
        if payload is None:
            return f"id: {event_id}\ndata:\n\n".encode("utf-8")
        return (f"id: {event_id}\ndata: {json.dumps(payload, ensure_ascii=True)}\n\n").encode(
            "utf-8"
        )

    def _handle_request(
        request: Request,
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        if body.get("jsonrpc") != MCP_JSONRPC_VERSION:
            return (
                400,
                jsonrpc_error(body.get("id"), JSONRPC_INVALID_REQUEST, "Invalid JSON-RPC version."),
                {},
            )
        method = str(body.get("method", "")).strip()
        params = body.get("params") or {}
        if params and not isinstance(params, dict):
            return (
                400,
                jsonrpc_error(body.get("id"), JSONRPC_INVALID_PARAMS, "params must be an object."),
                {},
            )
        headers: dict[str, str] = {}
        request_id = body.get("id")
        if method == "initialize":
            protocol_version = normalize_protocol_version(params.get("protocolVersion"))
            if not protocol_versions_match(protocol_version, MCP_PROTOCOL_VERSION):
                return (
                    400,
                    supported_protocol_error(request_id, protocol_version),
                    {},
                )
            client_capabilities = params.get("capabilities") or {}
            client_info = params.get("clientInfo") or {}
            session = sessions.create(
                protocol_version=protocol_version,
                client_capabilities=(
                    client_capabilities if isinstance(client_capabilities, dict) else {}
                ),
                client_info=client_info if isinstance(client_info, dict) else {},
            )
            headers.update(mcp_session_headers(session_id=session.session_id))
            return (
                200,
                jsonrpc_success(
                    request_id,
                    build_initialize_result(
                        protocol_version=session.protocol_version,
                        capabilities=_server_capabilities(),
                        server_info=build_server_info(),
                        instructions=_instructions(),
                    ),
                ),
                headers,
            )

        try:
            session = _require_session(request)
        except HTTPException as exc:
            detail = (
                exc.detail
                if isinstance(exc.detail, dict)
                else jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, str(exc.detail))
            )
            return exc.status_code, detail, {}
        request_token = str(request_id)
        request_tracker.begin(session.session_id, request_token)
        try:

            def _cancelled_response() -> tuple[int, dict[str, Any], dict[str, str]]:
                return (
                    200,
                    jsonrpc_error(request_id, JSONRPC_REQUEST_CANCELLED, "Request cancelled."),
                    {},
                )

            if request_tracker.is_cancelled(session.session_id, request_token):
                return _cancelled_response()
            if method == "ping":
                return (200, jsonrpc_success(request_id, {}), {})
            if not session.initialized:
                return (
                    400,
                    jsonrpc_error(
                        request_id,
                        MCP_SERVER_NOT_INITIALIZED,
                        "Client must send notifications/initialized before using MCP features.",
                    ),
                    {},
                )
            if method == "tools/list":
                return (200, jsonrpc_success(request_id, _tools_list_result()), {})
            if method == "logging/setLevel":
                try:
                    result = _set_logging_level(session, params)
                except ValueError as exc:
                    return (
                        400,
                        jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, str(exc)),
                        {},
                    )
                return (200, jsonrpc_success(request_id, result), {})
            if method == "completion/complete":
                try:
                    result = _complete_result(params)
                except ValueError as exc:
                    return (
                        400,
                        jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, str(exc)),
                        {},
                    )
                except Exception as exc:  # pragma: no cover - defensive server guard
                    return (
                        500,
                        jsonrpc_error(request_id, JSONRPC_INTERNAL_ERROR, str(exc)),
                        {},
                    )
                if request_tracker.is_cancelled(session.session_id, request_token):
                    return _cancelled_response()
                return (200, jsonrpc_success(request_id, result), {})
            if method == "tools/call":
                try:
                    result = _call_tool_result(params)
                except ValueError as exc:
                    return (
                        400,
                        jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, str(exc)),
                        {},
                    )
                except Exception as exc:  # pragma: no cover - defensive server guard
                    return (
                        500,
                        jsonrpc_error(request_id, JSONRPC_INTERNAL_ERROR, str(exc)),
                        {},
                    )
                if request_tracker.is_cancelled(session.session_id, request_token):
                    return _cancelled_response()
                return (200, jsonrpc_success(request_id, result), {})
            if method == "prompts/list":
                return (200, jsonrpc_success(request_id, _prompts_list_result()), {})
            if method == "prompts/get":
                try:
                    result = _get_prompt_result(params)
                except ValueError as exc:
                    return (
                        400,
                        jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, str(exc)),
                        {},
                    )
                except Exception as exc:  # pragma: no cover - defensive server guard
                    return (
                        500,
                        jsonrpc_error(request_id, JSONRPC_INTERNAL_ERROR, str(exc)),
                        {},
                    )
                if request_tracker.is_cancelled(session.session_id, request_token):
                    return _cancelled_response()
                return (200, jsonrpc_success(request_id, result), {})
            if method == "resources/list":
                return (200, jsonrpc_success(request_id, _resources_list_result()), {})
            if method == "resources/templates/list":
                return (
                    200,
                    jsonrpc_success(request_id, _resource_templates_list_result()),
                    {},
                )
            if method == "resources/read":
                try:
                    result = _read_resource_result(params)
                except ValueError as exc:
                    return (
                        400,
                        jsonrpc_error(request_id, JSONRPC_INVALID_PARAMS, str(exc)),
                        {},
                    )
                except Exception as exc:  # pragma: no cover - defensive server guard
                    return (
                        500,
                        jsonrpc_error(request_id, JSONRPC_INTERNAL_ERROR, str(exc)),
                        {},
                    )
                if request_tracker.is_cancelled(session.session_id, request_token):
                    return _cancelled_response()
                return (200, jsonrpc_success(request_id, result), {})
            return (
                404,
                jsonrpc_error(
                    request_id, JSONRPC_METHOD_NOT_FOUND, f"Unknown MCP method: {method}"
                ),
                {},
            )
        finally:
            request_tracker.finish(session.session_id, request_token)

    @router.post("/mcp")
    async def mcp_post(request: Request) -> Response:
        require_auth(request, auth_token)
        try:
            _validate_origin(request)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"detail": exc.detail}
            return JSONResponse(status_code=exc.status_code, content=detail)
        try:
            body = await request.json()
        except Exception as exc:
            return JSONResponse(
                status_code=400,
                content=jsonrpc_error(None, JSONRPC_INVALID_REQUEST, f"Invalid JSON body: {exc}"),
            )
        if not isinstance(body, dict):
            return JSONResponse(
                status_code=400,
                content=jsonrpc_error(
                    None, JSONRPC_INVALID_REQUEST, "MCP expects one JSON-RPC message."
                ),
            )
        message_type = _jsonrpc_message_type(body)
        if message_type == "notification":
            if body.get("jsonrpc") != MCP_JSONRPC_VERSION:
                return JSONResponse(
                    status_code=400,
                    content=jsonrpc_error(
                        None,
                        JSONRPC_INVALID_REQUEST,
                        "Invalid JSON-RPC version.",
                    ),
                )
            method = str(body.get("method", "")).strip()
            if method == "notifications/initialized":
                try:
                    session = _require_session(request)
                except HTTPException as exc:
                    detail = exc.detail if isinstance(exc.detail, dict) else {"detail": exc.detail}
                    return JSONResponse(status_code=exc.status_code, content=detail)
                sessions.mark_initialized(session.session_id)
                logging_levels.setdefault(session.session_id, "info")
                _queue_log_message(
                    session.session_id,
                    level="info",
                    data="SecondBrain MCP session initialized.",
                )
                return Response(status_code=202)
            if method == "notifications/cancelled":
                try:
                    session = _require_session(request)
                except HTTPException as exc:
                    detail = exc.detail if isinstance(exc.detail, dict) else {"detail": exc.detail}
                    return JSONResponse(status_code=exc.status_code, content=detail)
                params = body.get("params") or {}
                request_id = str((params or {}).get("requestId", "")).strip()
                if not request_id:
                    return JSONResponse(
                        status_code=400,
                        content=jsonrpc_error(
                            None, JSONRPC_INVALID_PARAMS, "requestId is required."
                        ),
                    )
                request_tracker.cancel(session.session_id, request_id)
                return Response(status_code=202)
            return JSONResponse(
                status_code=400,
                content=jsonrpc_error(
                    None, JSONRPC_METHOD_NOT_FOUND, f"Unknown MCP method: {method}"
                ),
            )
        if message_type != "request":
            return JSONResponse(
                status_code=400,
                content=jsonrpc_error(
                    None, JSONRPC_INVALID_REQUEST, "Unsupported JSON-RPC message."
                ),
            )
        status_code, payload, headers = _handle_request(request, body)
        return JSONResponse(status_code=status_code, content=payload, headers=headers)

    @router.get("/mcp")
    async def mcp_get(request: Request) -> Response:
        require_auth(request, auth_token)
        try:
            _validate_origin(request)
            session = _require_session(request)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"detail": exc.detail}
            return JSONResponse(status_code=exc.status_code, content=detail)
        if not session.initialized:
            return JSONResponse(
                status_code=400,
                content=jsonrpc_error(
                    None,
                    MCP_SERVER_NOT_INITIALIZED,
                    "Client must send notifications/initialized before opening the MCP event stream.",  # noqa: E501
                ),
            )
        last_event_id = request.headers.get("Last-Event-ID")

        return StreamingResponse(
            iter_sse_stream(
                request,
                sse_buffer=sse_buffer,
                session_id=session.session_id,
                last_event_id=last_event_id,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    @router.delete("/mcp")
    def mcp_delete(request: Request) -> Response:
        require_auth(request, auth_token)
        _validate_origin(request)
        session_id = request.headers.get(MCP_SESSION_ID_HEADER)
        if not session_id:
            return Response(status_code=400)
        if not sessions.delete(session_id):
            return Response(status_code=404)
        sse_buffer.clear(session_id)
        request_tracker.clear_session(session_id)
        logging_levels.pop(session_id, None)
        return Response(status_code=204)

    return router
