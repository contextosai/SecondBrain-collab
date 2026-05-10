"""Spec-aligned MCP protocol helpers for the pinned server/client release."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Sequence
from uuid import uuid4

from brain import __version__

MCP_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_MCP_PROTOCOL_VERSIONS: tuple[str, ...] = (MCP_PROTOCOL_VERSION,)
MCP_JSONRPC_VERSION = "2.0"
MCP_PROTOCOL_VERSION_HEADER = "MCP-Protocol-Version"
MCP_SESSION_ID_HEADER = "MCP-Session-Id"

JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603
JSONRPC_REQUEST_CANCELLED = -32800
MCP_URL_ELICITATION_REQUIRED = -32042
MCP_SERVER_NOT_INITIALIZED = -32002


def normalize_protocol_version(
    protocol_version: str | None,
    *,
    default: str = MCP_PROTOCOL_VERSION,
) -> str:
    text = str(protocol_version or "").strip()
    return text or default


def protocol_version_supported(
    protocol_version: str | None,
    *,
    supported_versions: Sequence[str] = SUPPORTED_MCP_PROTOCOL_VERSIONS,
) -> bool:
    return normalize_protocol_version(protocol_version) in set(supported_versions)


def protocol_versions_match(left: str | None, right: str | None) -> bool:
    return normalize_protocol_version(left) == normalize_protocol_version(right)


def supported_protocol_error(
    request_id: str | int | None,
    protocol_version: str | None,
    *,
    supported_versions: Sequence[str] = SUPPORTED_MCP_PROTOCOL_VERSIONS,
) -> dict[str, Any]:
    version = normalize_protocol_version(protocol_version)
    return jsonrpc_error(
        request_id,
        JSONRPC_INVALID_PARAMS,
        f"Unsupported MCP protocol version: {version}",
        data={"supported": list(supported_versions)},
    )


def mcp_session_headers(
    *,
    protocol_version: str | None = None,
    session_id: str | None = None,
) -> dict[str, str]:
    headers: dict[str, str] = {}
    normalized_version = normalize_protocol_version(protocol_version) if protocol_version else None
    if normalized_version:
        headers[MCP_PROTOCOL_VERSION_HEADER] = normalized_version
    if session_id:
        headers[MCP_SESSION_ID_HEADER] = session_id
    return headers


def extract_mcp_session_id(headers: Mapping[str, Any] | None) -> str | None:
    if not headers:
        return None
    expected = MCP_SESSION_ID_HEADER.lower()
    for key, value in headers.items():
        if str(key).lower() == expected:
            text = str(value).strip()
            return text or None
    return None


def jsonrpc_success(request_id: str | int | None, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": MCP_JSONRPC_VERSION, "id": request_id, "result": result}


def jsonrpc_error(
    request_id: str | int | None,
    code: int,
    message: str,
    *,
    data: Any | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "jsonrpc": MCP_JSONRPC_VERSION,
        "id": request_id,
        "error": {"code": code, "message": message},
    }
    if data is not None:
        payload["error"]["data"] = data
    return payload


def jsonrpc_notification(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "jsonrpc": MCP_JSONRPC_VERSION,
        "method": method,
    }
    if params is not None:
        payload["params"] = params
    return payload


def jsonrpc_request(
    request_id: str | int,
    method: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "jsonrpc": MCP_JSONRPC_VERSION,
        "id": request_id,
        "method": method,
    }
    if params is not None:
        payload["params"] = params
    return payload


def build_initialize_request(
    request_id: str | int,
    *,
    protocol_version: str | None,
    capabilities: dict[str, Any],
    client_info: dict[str, Any],
) -> dict[str, Any]:
    return jsonrpc_request(
        request_id,
        "initialize",
        {
            "protocolVersion": normalize_protocol_version(protocol_version),
            "capabilities": capabilities,
            "clientInfo": client_info,
        },
    )


def build_initialize_result(
    *,
    protocol_version: str | None,
    capabilities: dict[str, Any],
    server_info: dict[str, Any],
    instructions: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "protocolVersion": normalize_protocol_version(protocol_version),
        "capabilities": capabilities,
        "serverInfo": server_info,
    }
    if instructions:
        result["instructions"] = instructions
    return result


def protocol_mismatch_message(
    *,
    server_protocol_version: str | None,
    expected_protocol_version: str | None,
) -> str:
    return (
        f"server={normalize_protocol_version(server_protocol_version)} "
        f"host={normalize_protocol_version(expected_protocol_version)}"
    )


def initialize_protocol_mismatch_error(
    *,
    server_protocol_version: str | None,
    expected_protocol_version: str | None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": "MCP_PROTOCOL_MISMATCH",
            "message": protocol_mismatch_message(
                server_protocol_version=server_protocol_version,
                expected_protocol_version=expected_protocol_version,
            ),
        }
    }


@dataclass(frozen=True, slots=True)
class MCPInitializeAck:
    protocol_version: str
    session_id: str | None = None


def parse_initialize_response(
    payload: Mapping[str, Any],
    *,
    expected_protocol_version: str | None,
    session_id: str | None = None,
) -> MCPInitializeAck | dict[str, Any]:
    result = payload.get("result")
    if not isinstance(result, dict):
        return {"error": {"code": "MCP_BAD_JSON", "message": "invalid initialize response"}}
    protocol_version = normalize_protocol_version(result.get("protocolVersion"))
    if not protocol_versions_match(protocol_version, expected_protocol_version):
        return initialize_protocol_mismatch_error(
            server_protocol_version=protocol_version,
            expected_protocol_version=expected_protocol_version,
        )
    return MCPInitializeAck(protocol_version=protocol_version, session_id=session_id)


def build_client_info() -> dict[str, Any]:
    return {
        "name": "SecondBrain",
        "title": "SecondBrain MCP Client",
        "version": __version__,
    }


def build_server_info() -> dict[str, Any]:
    return {
        "name": "secondbrain",
        "title": "SecondBrain MCP Server",
        "version": __version__,
        "description": "Local MCP server for SecondBrain context tools.",
        "websiteUrl": "https://github.com/modelcontextprotocol",
    }


@dataclass(slots=True)
class MCPServerSession:
    session_id: str
    protocol_version: str
    client_capabilities: dict[str, Any]
    client_info: dict[str, Any]
    initialized: bool = False


@dataclass(slots=True)
class MCPServerSessionStore:
    """In-memory session store for the Streamable HTTP transport."""

    _sessions: dict[str, MCPServerSession] = field(default_factory=dict)
    _lock: Lock = field(default_factory=Lock)

    def create(
        self,
        *,
        protocol_version: str,
        client_capabilities: dict[str, Any],
        client_info: dict[str, Any],
    ) -> MCPServerSession:
        session = MCPServerSession(
            session_id=uuid4().hex,
            protocol_version=normalize_protocol_version(protocol_version),
            client_capabilities=client_capabilities,
            client_info=client_info,
        )
        with self._lock:
            self._sessions[session.session_id] = session
        return session

    def get(self, session_id: str | None) -> MCPServerSession | None:
        if not session_id:
            return None
        with self._lock:
            return self._sessions.get(session_id)

    def mark_initialized(self, session_id: str) -> MCPServerSession | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            session.initialized = True
            return session

    def delete(self, session_id: str | None) -> bool:
        if not session_id:
            return False
        with self._lock:
            return self._sessions.pop(session_id, None) is not None
