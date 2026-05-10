"""A2A protocol routes for the local daemon."""

from __future__ import annotations

import asyncio
import hashlib
import json
from json import JSONDecodeError
from typing import Any, AsyncIterator

from fastapi import APIRouter, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from brain.a2a import (
    A2ABus,
    A2AAgentCapabilities,
    A2AAgentCard,
    A2AAgentCardSigner,
    A2AAgentInterface,
    A2AAgentProvider,
    A2AAuthenticationInfo,
    A2AGetTaskRequest,
    A2AListTasksRequest,
    A2ASendMessageRequest,
    A2ATask,
    A2ATaskState,
    AgentCardRegistry,
    get_a2a_live_event_broker,
)
from brain.agent_builder.runtime import AgentRuntime, SendMessageResult

from ..auth import require_auth
from ..services import ServeServices


_TERMINAL_TASK_STATES = {
    A2ATaskState.COMPLETED,
    A2ATaskState.FAILED,
    A2ATaskState.CANCELED,
    A2ATaskState.REJECTED,
}
_TERMINAL_TASK_STATE_VALUES = {item.value for item in _TERMINAL_TASK_STATES}
_JOURNAL_TAIL_INTERVAL_SECONDS = 0.25
_A2A_PROTOCOL_VERSION = "1.0"
_A2A_JSON_MEDIA_TYPE = "application/a2a+json"
_JSON_MEDIA_TYPE = "application/json"
_A2A_REQUEST_MEDIA_TYPES = {_A2A_JSON_MEDIA_TYPE, _JSON_MEDIA_TYPE}
_SECOND_BRAIN_GRPC_STRUCT_BINDING = "https://secondbrain.local/a2a/bindings/grpc-struct/v1"
_HTTP_A2A_STATUS = {
    400: "INVALID_ARGUMENT",
    401: "UNAUTHENTICATED",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    409: "ABORTED",
    500: "INTERNAL",
    503: "UNAVAILABLE",
}
_A2A_REASON_STATUS = {
    "AGENT_CARD_NOT_FOUND": "NOT_FOUND",
    "AGENT_NOT_FOUND": "NOT_FOUND",
    "PUSH_NOTIFICATION_CONFIG_NOT_FOUND": "NOT_FOUND",
    "TASK_NOT_FOUND": "NOT_FOUND",
    "TASK_NOT_CANCELABLE": "FAILED_PRECONDITION",
    "CONTENT_TYPE_NOT_SUPPORTED": "INVALID_ARGUMENT",
    "INVALID_ARGUMENT": "INVALID_ARGUMENT",
    "UNSUPPORTED_OPERATION": "FAILED_PRECONDITION",
    "VERSION_NOT_SUPPORTED": "FAILED_PRECONDITION",
}


class A2APushConfigCreateRequest(BaseModel):
    id: str | None = None
    tenant: str | None = None
    task_id: str | None = Field(default=None, alias="taskId")
    url: str
    token: str | None = None
    authentication: A2AAuthenticationInfo | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class A2ATaskCancelBody(BaseModel):
    metadata: dict[str, Any] = Field(default_factory=dict)


class A2AJsonRpcRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: Any = None
    method: str
    params: dict[str, Any] = Field(default_factory=dict)


def _error_info(reason: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
        "reason": reason,
        "domain": "a2a-protocol.org",
        "metadata": {key: str(value) for key, value in (metadata or {}).items()},
    }


def _field_path(location: Any) -> str:
    if isinstance(location, str):
        return location
    if not isinstance(location, (list, tuple)):
        return str(location)
    return ".".join(str(part) for part in location)


def _bad_request_details(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "@type": "type.googleapis.com/google.rpc.BadRequest",
            "fieldViolations": [
                {
                    "field": _field_path(error.get("loc", "body")),
                    "description": str(error.get("msg", "Invalid value")),
                }
                for error in errors
            ],
        }
    ]


def _bad_request_detail(field: str, description: str) -> list[dict[str, Any]]:
    return _bad_request_details([{"loc": field, "msg": description}])


def _a2a_error_payload(
    status_code: int,
    reason: str,
    message: str,
    *,
    metadata: dict[str, Any] | None = None,
    details: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": status_code,
            "status": _A2A_REASON_STATUS.get(
                reason,
                _HTTP_A2A_STATUS.get(status_code, "UNKNOWN"),
            ),
            "message": message,
            "details": [_error_info(reason, metadata), *(details or [])],
        }
    }


def _a2a_error_response(
    status_code: int,
    reason: str,
    message: str,
    *,
    metadata: dict[str, Any] | None = None,
    details: list[dict[str, Any]] | None = None,
) -> JSONResponse:
    return JSONResponse(
        _a2a_error_payload(
            status_code,
            reason,
            message,
            metadata=metadata,
            details=details,
        ),
        status_code=status_code,
        media_type=_A2A_JSON_MEDIA_TYPE,
        headers={"A2A-Version": _A2A_PROTOCOL_VERSION},
    )


def _jsonrpc_error_payload(
    request_id: Any,
    code: int,
    message: str,
    *,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
    details: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    data: list[dict[str, Any]] = []
    if reason:
        data.append(_error_info(reason, metadata))
    data.extend(details or [])
    if data:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _jsonrpc_error_response(
    request_id: Any,
    code: int,
    message: str,
    *,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
    details: list[dict[str, Any]] | None = None,
) -> JSONResponse:
    return JSONResponse(
        _jsonrpc_error_payload(
            request_id,
            code,
            message,
            reason=reason,
            metadata=metadata,
            details=details,
        ),
        media_type=_JSON_MEDIA_TYPE,
        headers={"A2A-Version": _A2A_PROTOCOL_VERSION},
    )


def _is_jsonrpc_path(path: str) -> bool:
    return path.rstrip("/").endswith("/jsonrpc")


class A2AProtocolRoute(APIRoute):
    def get_route_handler(self):
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            try:
                return await original_route_handler(request)
            except RequestValidationError as exc:
                details = _bad_request_details(exc.errors())
                if _is_jsonrpc_path(request.url.path):
                    return _jsonrpc_error_response(
                        None,
                        -32602,
                        "Request payload validation error",
                        reason="INVALID_ARGUMENT",
                        details=details,
                    )
                return _a2a_error_response(
                    400,
                    "INVALID_ARGUMENT",
                    "Request payload validation error",
                    details=details,
                )

        return custom_route_handler


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter(route_class=A2AProtocolRoute)

    def _runtime() -> AgentRuntime:
        return AgentRuntime.from_settings(
            services.settings,
            from_agent_id="serve:a2a",
            event_log=services.event_log,
        )

    def _bus() -> A2ABus:
        return A2ABus(
            db_path=services.settings.paths.db_path,
            event_log=services.event_log,
        )

    def _card_registry() -> AgentCardRegistry:
        return AgentCardRegistry(db_path=services.settings.paths.db_path)

    def _card_signer() -> A2AAgentCardSigner:
        return A2AAgentCardSigner(state_dir=services.settings.paths.state_dir)

    def _sync_cards() -> None:
        _runtime().sync_registry_to_cards()

    def _security_payloads() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if not auth_token:
            return {}, []
        return (
            {
                "bearerAuth": {
                    "httpAuthSecurityScheme": {
                        "scheme": "Bearer",
                        "description": "SecondBrain local daemon bearer token.",
                    }
                },
                "sbTokenAuth": {
                    "apiKeySecurityScheme": {
                        "location": "header",
                        "name": "x-sb-token",
                        "description": "SecondBrain local daemon token passed via x-sb-token.",
                    }
                },
            },
            [
                {"schemes": {"bearerAuth": {"list": []}}},
                {"schemes": {"sbTokenAuth": {"list": []}}},
            ],
        )

    def _gateway_card(request: Request) -> dict[str, Any]:
        base_url = str(request.base_url).rstrip("/")
        supported_interfaces = [
            A2AAgentInterface(
                url=f"{base_url}/a2a",
                protocolBinding="HTTP+JSON",
                protocolVersion=_A2A_PROTOCOL_VERSION,
            ),
            A2AAgentInterface(
                url=f"{base_url}/a2a/jsonrpc",
                protocolBinding="JSONRPC",
                protocolVersion=_A2A_PROTOCOL_VERSION,
            ),
        ]
        grpc_port = getattr(request.app.state, "a2a_grpc_port", None)
        if isinstance(grpc_port, int) and grpc_port > 0:
            grpc_host = request.url.hostname or "127.0.0.1"
            supported_interfaces.append(
                A2AAgentInterface(
                    url=f"grpc://{grpc_host}:{grpc_port}",
                    protocolBinding=_SECOND_BRAIN_GRPC_STRUCT_BINDING,
                    protocolVersion=_A2A_PROTOCOL_VERSION,
                )
            )
        security_schemes, security_requirements = _security_payloads()
        card = A2AAgentCard(
            name="SecondBrain A2A Gateway",
            description="A2A protocol gateway for local SecondBrain agents.",
            version="1.0.0",
            provider=A2AAgentProvider(
                organization="SecondBrain",
                url=base_url or "http://127.0.0.1",
            ),
            documentationUrl=f"{base_url}/docs-site" if base_url else None,
            capabilities=A2AAgentCapabilities(
                streaming=True,
                pushNotifications=True,
                extendedAgentCard=True,
            ),
            supportedInterfaces=supported_interfaces,
            defaultInputModes=["text/plain", "application/json"],
            defaultOutputModes=["text/plain", "application/json"],
            securitySchemes=security_schemes,
            securityRequirements=security_requirements,
        )
        return card.protocol_card()

    def _agent_card(request: Request, card: A2AAgentCard) -> dict[str, Any]:
        if not card.agent_id:
            return card.protocol_card()
        base_url = str(request.base_url).rstrip("/")
        protocol_card = card.protocol_card()
        protocol_card["supportedInterfaces"] = [
            {
                "url": f"{base_url}/a2a/agents/{card.agent_id}",
                "protocolBinding": "HTTP+JSON",
                "protocolVersion": _A2A_PROTOCOL_VERSION,
            },
            {
                "url": f"{base_url}/a2a/agents/{card.agent_id}/jsonrpc",
                "protocolBinding": "JSONRPC",
                "protocolVersion": _A2A_PROTOCOL_VERSION,
            },
        ]
        capabilities = protocol_card.setdefault("capabilities", {})
        if isinstance(capabilities, dict):
            capabilities["streaming"] = True
            capabilities["pushNotifications"] = True
            capabilities["extendedAgentCard"] = True
            capabilities.pop("stateTransitionHistory", None)
        security_schemes, security_requirements = _security_payloads()
        if security_schemes:
            protocol_card["securitySchemes"] = security_schemes
            protocol_card["securityRequirements"] = security_requirements
        return protocol_card

    def _signed_card(card: dict[str, Any]) -> dict[str, Any]:
        return _card_signer().sign_card(card)

    def _etag(payload: dict[str, Any]) -> str:
        cache_payload = json.loads(json.dumps(payload, ensure_ascii=True))
        cache_payload.pop("signatures", None)
        encoded = json.dumps(
            cache_payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f'W/"{hashlib.sha256(encoded).hexdigest()}"'

    def _if_none_match_matches(request: Request, etag: str) -> bool:
        header = request.headers.get("if-none-match", "")
        candidates = {item.strip() for item in header.split(",") if item.strip()}
        return "*" in candidates or etag in candidates

    def _card_response(
        request: Request,
        payload: dict[str, Any],
        *,
        private: bool,
        media_type: str,
        include_version: bool,
    ) -> Response:
        etag = _etag(payload)
        headers = {
            "Cache-Control": "private, max-age=60" if private else "public, max-age=300",
            "ETag": etag,
        }
        if include_version:
            headers["A2A-Version"] = _A2A_PROTOCOL_VERSION
        if _if_none_match_matches(request, etag):
            return Response(status_code=304, headers=headers)
        return JSONResponse(payload, media_type=media_type, headers=headers)

    def _protocol_dump(value: Any) -> dict[str, Any]:
        if hasattr(value, "model_dump"):
            return value.model_dump(by_alias=True, exclude_none=True, mode="json")
        return dict(value)

    def _task_push_config_payload(config: Any) -> dict[str, Any]:
        payload = _protocol_dump(config)
        payload.pop("metadata", None)
        payload.pop("createdAt", None)
        payload.pop("updatedAt", None)
        return payload

    def _a2a_json(
        payload: dict[str, Any],
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> JSONResponse:
        response_headers = {"A2A-Version": _A2A_PROTOCOL_VERSION}
        response_headers.update(headers or {})
        return JSONResponse(
            payload,
            status_code=status_code,
            media_type=_A2A_JSON_MEDIA_TYPE,
            headers=response_headers,
        )

    def _jsonrpc_json(
        payload: dict[str, Any],
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> JSONResponse:
        response_headers = {"A2A-Version": _A2A_PROTOCOL_VERSION}
        response_headers.update(headers or {})
        return JSONResponse(
            payload,
            status_code=status_code,
            media_type=_JSON_MEDIA_TYPE,
            headers=response_headers,
        )

    def _a2a_error(
        status_code: int,
        reason: str,
        message: str,
        *,
        metadata: dict[str, Any] | None = None,
        details: list[dict[str, Any]] | None = None,
    ) -> JSONResponse:
        return _a2a_error_response(
            status_code,
            reason,
            message,
            metadata=metadata,
            details=details,
        )

    def _media_type(request: Request) -> str:
        return request.headers.get("content-type", "").split(";", 1)[0].strip().lower()

    async def _read_json_payload(
        request: Request,
        *,
        media_types: set[str],
        required: bool,
        jsonrpc: bool = False,
        request_id: Any = None,
    ) -> tuple[Any, JSONResponse | None]:
        raw_body = await request.body()
        if not raw_body.strip():
            if not required:
                return None, None
            details = _bad_request_detail("body", "Request body is required.")
            if jsonrpc:
                return None, _jsonrpc_json(
                    _jsonrpc_error(
                        request_id,
                        -32602,
                        "Request body is required.",
                        reason="INVALID_ARGUMENT",
                        details=details,
                    )
                )
            return None, _a2a_error(
                400,
                "INVALID_ARGUMENT",
                "Request body is required.",
                details=details,
            )
        media_type = _media_type(request)
        if media_type not in media_types:
            message = (
                "Unsupported Content-Type "
                f"{media_type or '<missing>'!r}; expected one of {', '.join(sorted(media_types))}."
            )
            details = _bad_request_detail("header.content-type", message)
            metadata = {
                "contentType": media_type or "",
                "supportedContentTypes": ",".join(sorted(media_types)),
            }
            if jsonrpc:
                return None, _jsonrpc_json(
                    _jsonrpc_error(
                        request_id,
                        -32602,
                        message,
                        reason="CONTENT_TYPE_NOT_SUPPORTED",
                        metadata=metadata,
                        details=details,
                    )
                )
            return None, _a2a_error(
                400,
                "CONTENT_TYPE_NOT_SUPPORTED",
                message,
                metadata=metadata,
                details=details,
            )
        try:
            return json.loads(raw_body), None
        except JSONDecodeError as exc:
            message = f"Invalid JSON payload: {exc.msg}."
            details = _bad_request_detail("body", message)
            if jsonrpc:
                return None, _jsonrpc_json(
                    _jsonrpc_error(
                        request_id,
                        -32700,
                        message,
                        reason="INVALID_ARGUMENT",
                        details=details,
                    )
                )
            return None, _a2a_error(
                400,
                "INVALID_ARGUMENT",
                message,
                details=details,
            )

    async def _read_model_body(
        request: Request,
        model: type[BaseModel],
        *,
        required: bool = True,
    ) -> tuple[Any, JSONResponse | None]:
        payload, error = await _read_json_payload(
            request,
            media_types=_A2A_REQUEST_MEDIA_TYPES,
            required=required,
        )
        if error is not None or payload is None:
            return None, error
        try:
            return model.model_validate(payload), None
        except ValidationError as exc:
            return None, _a2a_error(
                400,
                "INVALID_ARGUMENT",
                "Request payload validation error",
                details=_bad_request_details(exc.errors()),
            )

    async def _read_jsonrpc_body(
        request: Request,
    ) -> tuple[A2AJsonRpcRequest | None, JSONResponse | None]:
        payload, error = await _read_json_payload(
            request,
            media_types={_JSON_MEDIA_TYPE},
            required=True,
            jsonrpc=True,
        )
        if error is not None:
            return None, error
        request_id = payload.get("id") if isinstance(payload, dict) else None
        try:
            return A2AJsonRpcRequest.model_validate(payload), None
        except ValidationError as exc:
            return None, _jsonrpc_json(
                _jsonrpc_error(
                    request_id,
                    -32602,
                    "Request payload validation error",
                    reason="INVALID_ARGUMENT",
                    details=_bad_request_details(exc.errors()),
                )
            )

    def _version_error(request: Request) -> JSONResponse | None:
        version = str(
            request.headers.get("a2a-version") or request.query_params.get("A2A-Version") or "0.3"
        ).strip()
        if version == _A2A_PROTOCOL_VERSION:
            return None
        return _a2a_error(
            400,
            "VERSION_NOT_SUPPORTED",
            f"Unsupported A2A-Version {version!r}; supported version is {_A2A_PROTOCOL_VERSION}.",
            metadata={"requestedVersion": version, "supportedVersion": _A2A_PROTOCOL_VERSION},
        )

    def _jsonrpc_version_error(request: Request, request_id: Any) -> dict[str, Any] | None:
        version = str(
            request.headers.get("a2a-version") or request.query_params.get("A2A-Version") or "0.3"
        ).strip()
        if version == _A2A_PROTOCOL_VERSION:
            return None
        return _jsonrpc_error(
            request_id,
            -32009,
            f"Unsupported A2A-Version {version!r}; supported version is {_A2A_PROTOCOL_VERSION}.",
            reason="VERSION_NOT_SUPPORTED",
            metadata={"requestedVersion": version, "supportedVersion": _A2A_PROTOCOL_VERSION},
        )

    def _send_message_response(result: SendMessageResult) -> dict[str, Any]:
        if result.task is not None:
            return {"task": _protocol_dump(result.task)}
        if result.message is not None:
            return {"message": _protocol_dump(result.message)}
        return {}

    def _normalize_task_state(value: str | None) -> A2ATaskState | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if not normalized.startswith("TASK_STATE_"):
            normalized = f"TASK_STATE_{normalized}"
        return A2ATaskState(normalized)

    def _jsonrpc_success(request_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _jsonrpc_error(
        request_id: Any,
        code: int,
        message: str,
        *,
        reason: str | None = None,
        metadata: dict[str, Any] | None = None,
        details: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return _jsonrpc_error_payload(
            request_id,
            code,
            message,
            reason=reason,
            metadata=metadata,
            details=details,
        )

    def _param_id(params: dict[str, Any], *names: str) -> str:
        for name in names:
            value = params.get(name)
            if value is not None:
                return str(value).strip()
        return ""

    def _tenant_from_send(body: A2ASendMessageRequest) -> str:
        metadata = body.metadata if isinstance(body.metadata, dict) else {}
        return str(
            body.tenant
            or metadata.get("agentId")
            or metadata.get("toAgentId")
            or metadata.get("to_agent")
            or ""
        ).strip()

    def _tenant_from_params(params: dict[str, Any]) -> str:
        return str(
            params.get("tenant")
            or params.get("agentId")
            or params.get("toAgentId")
            or params.get("to_agent")
            or ""
        ).strip()

    def _task_snapshot(task_id: str, history_length: int | None = None) -> A2ATask:
        return _bus().get_task(A2AGetTaskRequest(id=task_id, historyLength=history_length))

    def _task_for_agent(
        agent_id: str | None,
        task_id: str,
        *,
        history_length: int | None = None,
    ) -> A2ATask:
        task = _task_snapshot(task_id, history_length=history_length)
        if agent_id and str(task.metadata.get("to_agent", "")) != agent_id:
            raise ValueError(f"Task not found for agent: {task_id}")
        return task

    def _list_tasks_payload(
        agent_id: str | None, request_payload: A2AListTasksRequest
    ) -> dict[str, Any]:
        response = _bus().list_tasks(request_payload)
        tasks = response.tasks
        if agent_id:
            tasks = [task for task in tasks if str(task.metadata.get("to_agent", "")) == agent_id]
        return {
            "tasks": [_protocol_dump(task) for task in tasks],
            "nextPageToken": response.next_page_token,
            "pageSize": response.page_size,
            "totalSize": len(tasks),
        }

    def _stream_payloads(task_id: str) -> list[dict[str, Any]]:
        return [
            event.model_dump(by_alias=True, exclude_none=True, mode="json")
            for event in _bus().build_task_stream(task_id)
        ]

    def _task_replay_events(
        task_id: str,
        *,
        after_sequence: int | None = None,
    ) -> list[tuple[int, dict[str, Any]]]:
        events = _bus().list_task_events(task_id, after_sequence=after_sequence)
        if events:
            return [(event.sequence, event.payload) for event in events]
        if after_sequence is not None and after_sequence > 0:
            return []
        return [(0, payload) for payload in _stream_payloads(task_id)]

    def _payload_is_terminal(payload: dict[str, Any]) -> bool:
        if "task" in payload:
            return str(payload["task"]["status"]["state"]) in _TERMINAL_TASK_STATE_VALUES
        if "statusUpdate" in payload:
            return str(payload["statusUpdate"]["status"]["state"]) in _TERMINAL_TASK_STATE_VALUES
        return False

    def _sse_data_bytes(payload: dict[str, Any], event_id: int | None = None) -> bytes:
        prefix = f"id: {event_id}\n" if event_id is not None and event_id > 0 else ""
        return f"{prefix}data: {json.dumps(payload, ensure_ascii=True)}\n\n".encode("utf-8")

    def _stream_response_payload(request_id: Any, payload: dict[str, Any]) -> dict[str, Any]:
        return _jsonrpc_success(request_id, payload)

    async def _stream_task_events(
        task_id: str,
        *,
        timeout_seconds: float,
        after_sequence: int | None = None,
        jsonrpc_request_id: Any = None,
    ) -> AsyncIterator[bytes]:
        broker = get_a2a_live_event_broker()
        subscription = broker.subscribe_async(task_id)
        try:
            deadline = asyncio.get_running_loop().time() + timeout_seconds
            last_sequence = int(after_sequence) if after_sequence is not None else 0
            for sequence, payload in _task_replay_events(task_id, after_sequence=after_sequence):
                out_payload = (
                    _stream_response_payload(jsonrpc_request_id, payload)
                    if jsonrpc_request_id is not None
                    else payload
                )
                yield _sse_data_bytes(out_payload, sequence)
                last_sequence = max(last_sequence, sequence)
                if _payload_is_terminal(payload):
                    return

            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    batch = await asyncio.wait_for(
                        subscription.queue.get(),
                        timeout=min(remaining, _JOURNAL_TAIL_INTERVAL_SECONDS),
                    )
                except asyncio.TimeoutError:
                    batch = []
                terminal_seen = False
                for event in batch:
                    if event.sequence <= last_sequence:
                        continue
                    payload = event.payload
                    out_payload = (
                        _stream_response_payload(jsonrpc_request_id, payload)
                        if jsonrpc_request_id is not None
                        else payload
                    )
                    yield _sse_data_bytes(out_payload, event.sequence)
                    last_sequence = event.sequence
                    terminal_seen = terminal_seen or _payload_is_terminal(payload)
                if terminal_seen:
                    break
                for sequence, payload in _task_replay_events(task_id, after_sequence=last_sequence):
                    if sequence <= last_sequence:
                        continue
                    out_payload = (
                        _stream_response_payload(jsonrpc_request_id, payload)
                        if jsonrpc_request_id is not None
                        else payload
                    )
                    yield _sse_data_bytes(out_payload, sequence)
                    last_sequence = sequence
                    terminal_seen = terminal_seen or _payload_is_terminal(payload)
                if terminal_seen:
                    break
        finally:
            broker.unsubscribe_async(subscription)

    def _send_message(agent_id: str, body: A2ASendMessageRequest) -> JSONResponse:
        result = _runtime().send_message(agent_id, body)
        if result.status == "error":
            code = 404 if "No active agent found" in str(result.error or "") else 400
            reason = "AGENT_NOT_FOUND" if code == 404 else "INVALID_ARGUMENT"
            return _a2a_error(
                code,
                reason,
                result.error or "A2A send failed.",
                metadata={"agentId": agent_id},
            )
        return _a2a_json(_send_message_response(result))

    async def _stream_message(
        agent_id: str,
        body: A2ASendMessageRequest,
        *,
        timeout_seconds: float,
        jsonrpc_request_id: Any = None,
    ) -> JSONResponse | StreamingResponse:
        result = _runtime().send_message(agent_id, body)
        if result.status == "error" or result.task is None:
            code = 404 if "No active agent found" in str(result.error or "") else 400
            if jsonrpc_request_id is not None:
                return _jsonrpc_json(
                    _jsonrpc_error(jsonrpc_request_id, -32602, result.error or "A2A send failed.")
                )
            reason = "AGENT_NOT_FOUND" if code == 404 else "INVALID_ARGUMENT"
            return _a2a_error(
                code,
                reason,
                result.error or "A2A send failed.",
                metadata={"agentId": agent_id},
            )
        return StreamingResponse(
            _stream_task_events(
                result.task.id,
                timeout_seconds=timeout_seconds,
                jsonrpc_request_id=jsonrpc_request_id,
            ),
            media_type="text/event-stream",
            headers={"A2A-Version": _A2A_PROTOCOL_VERSION},
        )

    def _get_task(agent_id: str | None, task_id: str, history_length: int | None) -> JSONResponse:
        try:
            task = _task_for_agent(agent_id, task_id, history_length=history_length)
        except ValueError as exc:
            return _a2a_error(
                404,
                "TASK_NOT_FOUND",
                str(exc),
                metadata={"agentId": agent_id or "", "taskId": task_id},
            )
        return _a2a_json(_protocol_dump(task))

    def _list_tasks(
        agent_id: str | None,
        *,
        context_id: str | None,
        status: str | None,
        page_size: int,
        page_token: str,
        history_length: int | None,
        status_timestamp_after: str | None,
        include_artifacts: bool,
    ) -> JSONResponse:
        try:
            payload = _list_tasks_payload(
                agent_id,
                A2AListTasksRequest(
                    tenant=agent_id,
                    contextId=context_id,
                    status=_normalize_task_state(status),
                    pageSize=page_size,
                    pageToken=page_token,
                    historyLength=history_length,
                    statusTimestampAfter=status_timestamp_after,
                    includeArtifacts=include_artifacts,
                ),
            )
        except ValueError as exc:
            return _a2a_error(400, "INVALID_ARGUMENT", str(exc))
        return _a2a_json(payload)

    def _cancel_task(
        agent_id: str | None,
        task_id: str,
        body: A2ATaskCancelBody | None,
    ) -> JSONResponse:
        try:
            _task_for_agent(agent_id, task_id, history_length=0)
            task = _bus().cancel_task(task_id, metadata=(body.metadata if body else None))
        except ValueError as exc:
            return _a2a_error(
                409,
                "TASK_NOT_CANCELABLE",
                str(exc),
                metadata={"agentId": agent_id or "", "taskId": task_id},
            )
        return _a2a_json(_protocol_dump(task))

    def _push_config_body_mismatch(
        task_id: str, body: A2APushConfigCreateRequest
    ) -> JSONResponse | None:
        if body.task_id and body.task_id != task_id:
            return _a2a_error(
                400,
                "INVALID_ARGUMENT",
                "taskId in request body must match path task id.",
                metadata={"pathTaskId": task_id, "bodyTaskId": body.task_id},
            )
        return None

    def _create_push_config(
        agent_id: str | None,
        task_id: str,
        body: A2APushConfigCreateRequest,
    ) -> JSONResponse:
        if mismatch := _push_config_body_mismatch(task_id, body):
            return mismatch
        try:
            _task_for_agent(agent_id or body.tenant, task_id, history_length=0)
            config = _bus().create_push_notification_config(
                task_id=task_id,
                url=body.url,
                config_id=body.id,
                token=body.token,
                authentication=(
                    body.authentication.model_dump(by_alias=True, exclude_none=True, mode="json")
                    if body.authentication is not None
                    else None
                ),
                tenant=body.tenant or agent_id,
                metadata=body.metadata,
            )
        except ValueError as exc:
            return _a2a_error(
                404,
                "TASK_NOT_FOUND",
                str(exc),
                metadata={"agentId": agent_id or body.tenant or "", "taskId": task_id},
            )
        return _a2a_json(_task_push_config_payload(config))

    def _list_push_configs(
        agent_id: str | None,
        task_id: str,
        *,
        page_size: int,
        page_token: str,
    ) -> JSONResponse:
        try:
            _task_for_agent(agent_id, task_id, history_length=0)
            response = _bus().list_push_notification_configs(
                task_id=task_id,
                page_size=page_size,
                page_token=page_token,
            )
        except ValueError as exc:
            return _a2a_error(
                404,
                "TASK_NOT_FOUND",
                str(exc),
                metadata={"agentId": agent_id or "", "taskId": task_id},
            )
        return _a2a_json(
            {
                "configs": [_task_push_config_payload(config) for config in response.configs],
                "nextPageToken": response.next_page_token,
            }
        )

    def _get_push_config(agent_id: str | None, task_id: str, config_id: str) -> JSONResponse:
        try:
            _task_for_agent(agent_id, task_id, history_length=0)
        except ValueError as exc:
            return _a2a_error(
                404,
                "TASK_NOT_FOUND",
                str(exc),
                metadata={"agentId": agent_id or "", "taskId": task_id},
            )
        config = _bus().get_push_notification_config(task_id=task_id, config_id=config_id)
        if config is None:
            return _a2a_error(
                404,
                "PUSH_NOTIFICATION_CONFIG_NOT_FOUND",
                "Push notification config not found.",
                metadata={"agentId": agent_id or "", "taskId": task_id, "configId": config_id},
            )
        return _a2a_json(_task_push_config_payload(config))

    def _delete_push_config(agent_id: str | None, task_id: str, config_id: str) -> JSONResponse:
        try:
            _task_for_agent(agent_id, task_id, history_length=0)
        except ValueError as exc:
            return _a2a_error(
                404,
                "TASK_NOT_FOUND",
                str(exc),
                metadata={"agentId": agent_id or "", "taskId": task_id},
            )
        if not _bus().delete_push_notification_config(task_id=task_id, config_id=config_id):
            return _a2a_error(
                404,
                "PUSH_NOTIFICATION_CONFIG_NOT_FOUND",
                "Push notification config not found.",
                metadata={"agentId": agent_id or "", "taskId": task_id, "configId": config_id},
            )
        return _a2a_json({})

    def _jsonrpc_regular_result(
        request: Request,
        body: A2AJsonRpcRequest,
        *,
        agent_id: str | None,
    ) -> dict[str, Any]:
        if body.jsonrpc != "2.0":
            return _jsonrpc_error(body.id, -32600, "Invalid Request")
        if error := _jsonrpc_version_error(request, body.id):
            return error
        params = dict(body.params)
        resolved_agent_id = agent_id or _tenant_from_params(params)
        method = body.method.strip()

        try:
            if method == "SendMessage":
                if not resolved_agent_id:
                    return _jsonrpc_error(body.id, -32602, "Missing tenant")
                result = _runtime().send_message(
                    resolved_agent_id,
                    A2ASendMessageRequest.model_validate(params),
                )
                if result.status == "error":
                    return _jsonrpc_error(body.id, -32602, result.error or "A2A send failed.")
                return _jsonrpc_success(body.id, _send_message_response(result))

            if method == "GetTask":
                task_id = _param_id(params, "id", "taskId")
                if not task_id:
                    return _jsonrpc_error(body.id, -32602, "Missing id")
                task = _task_for_agent(
                    resolved_agent_id or None, task_id, history_length=params.get("historyLength")
                )
                return _jsonrpc_success(body.id, _protocol_dump(task))

            if method == "ListTasks":
                payload = _list_tasks_payload(
                    resolved_agent_id or None,
                    A2AListTasksRequest(
                        tenant=resolved_agent_id or None,
                        contextId=params.get("contextId"),
                        status=_normalize_task_state(params.get("status")),
                        pageSize=int(params.get("pageSize", 50)),
                        pageToken=str(params.get("pageToken", "")),
                        historyLength=params.get("historyLength"),
                        statusTimestampAfter=params.get("statusTimestampAfter"),
                        includeArtifacts=bool(params.get("includeArtifacts", False)),
                    ),
                )
                return _jsonrpc_success(body.id, payload)

            if method == "CancelTask":
                task_id = _param_id(params, "id", "taskId")
                if not task_id:
                    return _jsonrpc_error(body.id, -32602, "Missing id")
                _task_for_agent(resolved_agent_id or None, task_id, history_length=0)
                task = _bus().cancel_task(task_id, metadata=params.get("metadata"))
                return _jsonrpc_success(body.id, _protocol_dump(task))

            if method == "CreateTaskPushNotificationConfig":
                task_id = _param_id(params, "taskId", "task_id")
                if not task_id:
                    return _jsonrpc_error(body.id, -32602, "Missing taskId")
                _task_for_agent(resolved_agent_id or None, task_id, history_length=0)
                config = _bus().create_push_notification_config(
                    task_id=task_id,
                    url=str(params.get("url", "")),
                    config_id=str(params.get("id")) if params.get("id") is not None else None,
                    token=params.get("token"),
                    authentication=params.get("authentication"),
                    tenant=params.get("tenant") or resolved_agent_id or None,
                    metadata={},
                )
                return _jsonrpc_success(body.id, _task_push_config_payload(config))

            if method == "GetTaskPushNotificationConfig":
                task_id = _param_id(params, "taskId", "task_id")
                config_id = _param_id(params, "id", "pushNotificationConfigId")
                if not task_id or not config_id:
                    return _jsonrpc_error(body.id, -32602, "Missing taskId or id")
                _task_for_agent(resolved_agent_id or None, task_id, history_length=0)
                config = _bus().get_push_notification_config(task_id=task_id, config_id=config_id)
                if config is None:
                    return _jsonrpc_error(body.id, -32001, "Push notification config not found.")
                return _jsonrpc_success(body.id, _task_push_config_payload(config))

            if method == "ListTaskPushNotificationConfigs":
                task_id = _param_id(params, "taskId", "task_id", "id")
                if not task_id:
                    return _jsonrpc_error(body.id, -32602, "Missing taskId")
                _task_for_agent(resolved_agent_id or None, task_id, history_length=0)
                response = _bus().list_push_notification_configs(
                    task_id=task_id,
                    page_size=int(params.get("pageSize", 50)),
                    page_token=str(params.get("pageToken", "")),
                )
                return _jsonrpc_success(
                    body.id,
                    {
                        "configs": [
                            _task_push_config_payload(config) for config in response.configs
                        ],
                        "nextPageToken": response.next_page_token,
                    },
                )

            if method == "DeleteTaskPushNotificationConfig":
                task_id = _param_id(params, "taskId", "task_id")
                config_id = _param_id(params, "id", "pushNotificationConfigId")
                if not task_id or not config_id:
                    return _jsonrpc_error(body.id, -32602, "Missing taskId or id")
                _task_for_agent(resolved_agent_id or None, task_id, history_length=0)
                if not _bus().delete_push_notification_config(task_id=task_id, config_id=config_id):
                    return _jsonrpc_error(body.id, -32001, "Push notification config not found.")
                return _jsonrpc_success(body.id, None)

            if method == "GetExtendedAgentCard":
                _sync_cards()
                if not resolved_agent_id:
                    return _jsonrpc_success(body.id, _signed_card(_gateway_card(request)))
                card = _card_registry().get(resolved_agent_id)
                if card is None:
                    return _jsonrpc_error(body.id, -32004, "Agent card not found.")
                return _jsonrpc_success(body.id, _signed_card(_agent_card(request, card)))
        except ValueError as exc:
            return _jsonrpc_error(body.id, -32000, str(exc))

        return _jsonrpc_error(body.id, -32601, f"Method not found: {body.method}")

    async def _jsonrpc_stream_response(
        request: Request,
        body: A2AJsonRpcRequest,
        *,
        agent_id: str | None,
        timeout_seconds: float,
    ) -> JSONResponse | StreamingResponse:
        if body.jsonrpc != "2.0":
            return _jsonrpc_json(_jsonrpc_error(body.id, -32600, "Invalid Request"))
        if error := _jsonrpc_version_error(request, body.id):
            return _jsonrpc_json(error)
        params = dict(body.params)
        resolved_agent_id = agent_id or _tenant_from_params(params)
        method = body.method.strip()
        try:
            if method == "SendStreamingMessage":
                if not resolved_agent_id:
                    return _jsonrpc_json(_jsonrpc_error(body.id, -32602, "Missing tenant"))
                return await _stream_message(
                    resolved_agent_id,
                    A2ASendMessageRequest.model_validate(params),
                    timeout_seconds=timeout_seconds,
                    jsonrpc_request_id=body.id,
                )
            if method == "SubscribeToTask":
                task_id = _param_id(params, "id", "taskId")
                if not task_id:
                    return _jsonrpc_json(_jsonrpc_error(body.id, -32602, "Missing id"))
                task = _task_for_agent(resolved_agent_id or None, task_id, history_length=0)
                if task.status.state in _TERMINAL_TASK_STATES:
                    return _jsonrpc_json(
                        _jsonrpc_error(
                            body.id,
                            -32004,
                            f"Task is terminal and cannot be subscribed: {task_id}",
                        )
                    )
                return StreamingResponse(
                    _stream_task_events(
                        task_id,
                        timeout_seconds=timeout_seconds,
                        jsonrpc_request_id=body.id,
                    ),
                    media_type="text/event-stream",
                    headers={"A2A-Version": _A2A_PROTOCOL_VERSION},
                )
        except ValueError as exc:
            return _jsonrpc_json(_jsonrpc_error(body.id, -32000, str(exc)))
        return _jsonrpc_json(_jsonrpc_error(body.id, -32601, f"Method not found: {body.method}"))

    @router.get("/.well-known/agent-card.json")
    def well_known_agent_card(request: Request) -> Response:
        return _card_response(
            request,
            _signed_card(_gateway_card(request)),
            private=False,
            media_type=_JSON_MEDIA_TYPE,
            include_version=False,
        )

    @router.get("/.well-known/agent.json")
    def well_known_agent_json(request: Request) -> Response:
        return _card_response(
            request,
            _signed_card(_gateway_card(request)),
            private=False,
            media_type=_JSON_MEDIA_TYPE,
            include_version=False,
        )

    @router.get("/a2a/extendedAgentCard")
    def get_gateway_extended_card(request: Request) -> Response:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _card_response(
            request,
            _signed_card(_gateway_card(request)),
            private=True,
            media_type=_A2A_JSON_MEDIA_TYPE,
            include_version=True,
        )

    @router.get("/a2a/agents/{agent_id}/extendedAgentCard")
    def get_agent_extended_card(request: Request, agent_id: str) -> Response:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        _sync_cards()
        card = _card_registry().get(agent_id)
        if card is None:
            return _a2a_error(
                404,
                "AGENT_CARD_NOT_FOUND",
                "Agent card not found.",
                metadata={"agentId": agent_id},
            )
        return _card_response(
            request,
            _signed_card(_agent_card(request, card)),
            private=True,
            media_type=_A2A_JSON_MEDIA_TYPE,
            include_version=True,
        )

    @router.post("/a2a/message:send")
    async def gateway_send_message(request: Request) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        body, error = await _read_model_body(request, A2ASendMessageRequest)
        if error is not None:
            return error
        agent_id = _tenant_from_send(body)
        if not agent_id:
            return _a2a_error(
                400,
                "INVALID_ARGUMENT",
                "Gateway message sends require tenant with the target local agent id.",
                metadata={"requiredField": "tenant"},
            )
        return _send_message(agent_id, body)

    @router.post("/a2a/agents/{agent_id}/message:send")
    async def agent_send_message(
        request: Request,
        agent_id: str,
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        body, error = await _read_model_body(request, A2ASendMessageRequest)
        if error is not None:
            return error
        return _send_message(agent_id, body)

    @router.post("/a2a/message:stream")
    async def gateway_stream_message(
        request: Request,
        timeout_seconds: float = Query(default=5.0, alias="timeoutSeconds", ge=0.1, le=60.0),
    ) -> Response:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        body, error = await _read_model_body(request, A2ASendMessageRequest)
        if error is not None:
            return error
        agent_id = _tenant_from_send(body)
        if not agent_id:
            return _a2a_error(
                400,
                "INVALID_ARGUMENT",
                "Gateway streaming sends require tenant with the target local agent id.",
                metadata={"requiredField": "tenant"},
            )
        return await _stream_message(agent_id, body, timeout_seconds=timeout_seconds)

    @router.post("/a2a/agents/{agent_id}/message:stream")
    async def agent_stream_message(
        request: Request,
        agent_id: str,
        timeout_seconds: float = Query(default=5.0, alias="timeoutSeconds", ge=0.1, le=60.0),
    ) -> Response:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        body, error = await _read_model_body(request, A2ASendMessageRequest)
        if error is not None:
            return error
        return await _stream_message(agent_id, body, timeout_seconds=timeout_seconds)

    @router.post("/a2a/agents/{agent_id}/tasks/{task_id}:subscribe")
    async def agent_subscribe_to_task(
        request: Request,
        agent_id: str,
        task_id: str,
        timeout_seconds: float = Query(default=5.0, alias="timeoutSeconds", ge=0.1, le=60.0),
    ) -> Response:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return await _subscribe_to_task(
            agent_id,
            task_id,
            timeout_seconds=timeout_seconds,
        )

    @router.post("/a2a/tasks/{task_id}:subscribe")
    async def gateway_subscribe_to_task(
        request: Request,
        task_id: str,
        tenant: str | None = Query(default=None),
        timeout_seconds: float = Query(default=5.0, alias="timeoutSeconds", ge=0.1, le=60.0),
    ) -> Response:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return await _subscribe_to_task(
            tenant,
            task_id,
            timeout_seconds=timeout_seconds,
        )

    async def _subscribe_to_task(
        agent_id: str | None,
        task_id: str,
        *,
        timeout_seconds: float,
    ) -> JSONResponse | StreamingResponse:
        try:
            task = _task_for_agent(agent_id, task_id, history_length=0)
        except ValueError as exc:
            return _a2a_error(
                404,
                "TASK_NOT_FOUND",
                str(exc),
                metadata={"agentId": agent_id or "", "taskId": task_id},
            )
        if task.status.state in _TERMINAL_TASK_STATES:
            return _a2a_error(
                400,
                "UNSUPPORTED_OPERATION",
                f"Task is terminal and cannot be subscribed: {task_id}",
                metadata={"agentId": agent_id or "", "taskId": task_id},
            )
        return StreamingResponse(
            _stream_task_events(
                task_id,
                timeout_seconds=timeout_seconds,
            ),
            media_type="text/event-stream",
            headers={"A2A-Version": _A2A_PROTOCOL_VERSION},
        )

    @router.get("/a2a/agents/{agent_id}/tasks/{task_id}")
    def agent_get_task(
        request: Request,
        agent_id: str,
        task_id: str,
        history_length: int | None = Query(default=None, alias="historyLength", ge=0),
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _get_task(agent_id, task_id, history_length)

    @router.get("/a2a/tasks/{task_id}")
    def gateway_get_task(
        request: Request,
        task_id: str,
        tenant: str | None = Query(default=None),
        history_length: int | None = Query(default=None, alias="historyLength", ge=0),
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _get_task(tenant, task_id, history_length)

    @router.get("/a2a/agents/{agent_id}/tasks")
    def agent_list_tasks(
        request: Request,
        agent_id: str,
        context_id: str | None = Query(default=None, alias="contextId"),
        status: str | None = Query(default=None),
        page_size: int = Query(default=50, alias="pageSize", ge=1, le=100),
        page_token: str = Query(default="", alias="pageToken"),
        history_length: int | None = Query(default=None, alias="historyLength", ge=0),
        status_timestamp_after: str | None = Query(default=None, alias="statusTimestampAfter"),
        include_artifacts: bool = Query(default=False, alias="includeArtifacts"),
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _list_tasks(
            agent_id,
            context_id=context_id,
            status=status,
            page_size=page_size,
            page_token=page_token,
            history_length=history_length,
            status_timestamp_after=status_timestamp_after,
            include_artifacts=include_artifacts,
        )

    @router.get("/a2a/tasks")
    def gateway_list_tasks(
        request: Request,
        tenant: str | None = Query(default=None),
        context_id: str | None = Query(default=None, alias="contextId"),
        status: str | None = Query(default=None),
        page_size: int = Query(default=50, alias="pageSize", ge=1, le=100),
        page_token: str = Query(default="", alias="pageToken"),
        history_length: int | None = Query(default=None, alias="historyLength", ge=0),
        status_timestamp_after: str | None = Query(default=None, alias="statusTimestampAfter"),
        include_artifacts: bool = Query(default=False, alias="includeArtifacts"),
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _list_tasks(
            tenant,
            context_id=context_id,
            status=status,
            page_size=page_size,
            page_token=page_token,
            history_length=history_length,
            status_timestamp_after=status_timestamp_after,
            include_artifacts=include_artifacts,
        )

    @router.post("/a2a/agents/{agent_id}/tasks/{task_id}:cancel")
    async def agent_cancel_task(
        request: Request,
        agent_id: str,
        task_id: str,
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        body, error = await _read_model_body(request, A2ATaskCancelBody, required=False)
        if error is not None:
            return error
        return _cancel_task(agent_id, task_id, body)

    @router.post("/a2a/tasks/{task_id}:cancel")
    async def gateway_cancel_task(
        request: Request,
        task_id: str,
        tenant: str | None = Query(default=None),
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        body, error = await _read_model_body(request, A2ATaskCancelBody, required=False)
        if error is not None:
            return error
        return _cancel_task(tenant, task_id, body)

    @router.post("/a2a/agents/{agent_id}/tasks/{task_id}/pushNotificationConfigs")
    async def agent_create_push_notification_config(
        request: Request,
        agent_id: str,
        task_id: str,
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        body, error = await _read_model_body(request, A2APushConfigCreateRequest)
        if error is not None:
            return error
        return _create_push_config(agent_id, task_id, body)

    @router.post("/a2a/tasks/{task_id}/pushNotificationConfigs")
    async def gateway_create_push_notification_config(
        request: Request,
        task_id: str,
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        body, error = await _read_model_body(request, A2APushConfigCreateRequest)
        if error is not None:
            return error
        return _create_push_config(body.tenant, task_id, body)

    @router.get("/a2a/agents/{agent_id}/tasks/{task_id}/pushNotificationConfigs")
    def agent_list_push_notification_configs(
        request: Request,
        agent_id: str,
        task_id: str,
        page_size: int = Query(default=50, alias="pageSize", ge=1, le=100),
        page_token: str = Query(default="", alias="pageToken"),
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _list_push_configs(agent_id, task_id, page_size=page_size, page_token=page_token)

    @router.get("/a2a/tasks/{task_id}/pushNotificationConfigs")
    def gateway_list_push_notification_configs(
        request: Request,
        task_id: str,
        tenant: str | None = Query(default=None),
        page_size: int = Query(default=50, alias="pageSize", ge=1, le=100),
        page_token: str = Query(default="", alias="pageToken"),
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _list_push_configs(tenant, task_id, page_size=page_size, page_token=page_token)

    @router.get("/a2a/agents/{agent_id}/tasks/{task_id}/pushNotificationConfigs/{config_id}")
    def agent_get_push_notification_config(
        request: Request,
        agent_id: str,
        task_id: str,
        config_id: str,
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _get_push_config(agent_id, task_id, config_id)

    @router.get("/a2a/tasks/{task_id}/pushNotificationConfigs/{config_id}")
    def gateway_get_push_notification_config(
        request: Request,
        task_id: str,
        config_id: str,
        tenant: str | None = Query(default=None),
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _get_push_config(tenant, task_id, config_id)

    @router.delete("/a2a/agents/{agent_id}/tasks/{task_id}/pushNotificationConfigs/{config_id}")
    def agent_delete_push_notification_config(
        request: Request,
        agent_id: str,
        task_id: str,
        config_id: str,
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _delete_push_config(agent_id, task_id, config_id)

    @router.delete("/a2a/tasks/{task_id}/pushNotificationConfigs/{config_id}")
    def gateway_delete_push_notification_config(
        request: Request,
        task_id: str,
        config_id: str,
        tenant: str | None = Query(default=None),
    ) -> JSONResponse:
        require_auth(request, auth_token)
        if error := _version_error(request):
            return error
        return _delete_push_config(tenant, task_id, config_id)

    @router.post("/a2a/jsonrpc")
    async def gateway_jsonrpc(
        request: Request,
        timeout_seconds: float = Query(default=5.0, alias="timeoutSeconds", ge=0.1, le=60.0),
    ) -> Response:
        require_auth(request, auth_token)
        body, error = await _read_jsonrpc_body(request)
        if error is not None:
            return error
        if body.method.strip() in {"SendStreamingMessage", "SubscribeToTask"}:
            return await _jsonrpc_stream_response(
                request,
                body,
                agent_id=None,
                timeout_seconds=timeout_seconds,
            )
        return _jsonrpc_json(_jsonrpc_regular_result(request, body, agent_id=None))

    @router.post("/a2a/agents/{agent_id}/jsonrpc")
    async def agent_jsonrpc(
        request: Request,
        agent_id: str,
        timeout_seconds: float = Query(default=5.0, alias="timeoutSeconds", ge=0.1, le=60.0),
    ) -> Response:
        require_auth(request, auth_token)
        body, error = await _read_jsonrpc_body(request)
        if error is not None:
            return error
        if body.method.strip() in {"SendStreamingMessage", "SubscribeToTask"}:
            return await _jsonrpc_stream_response(
                request,
                body,
                agent_id=agent_id,
                timeout_seconds=timeout_seconds,
            )
        return _jsonrpc_json(_jsonrpc_regular_result(request, body, agent_id=agent_id))

    return router
