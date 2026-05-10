"""Tests for centralized MCP protocol helpers."""

from __future__ import annotations

from brain.mcp.protocol import (
    MCPInitializeAck,
    MCP_PROTOCOL_VERSION,
    MCP_PROTOCOL_VERSION_HEADER,
    MCP_SESSION_ID_HEADER,
    SUPPORTED_MCP_PROTOCOL_VERSIONS,
    build_initialize_request,
    build_initialize_result,
    extract_mcp_session_id,
    initialize_protocol_mismatch_error,
    jsonrpc_request,
    mcp_session_headers,
    normalize_protocol_version,
    parse_initialize_response,
    protocol_mismatch_message,
    protocol_version_supported,
    protocol_versions_match,
    supported_protocol_error,
)


def test_protocol_helpers_normalize_and_compare_versions():
    assert normalize_protocol_version(None) == MCP_PROTOCOL_VERSION
    assert normalize_protocol_version(" 2025-11-25 ") == MCP_PROTOCOL_VERSION
    assert protocol_versions_match(None, MCP_PROTOCOL_VERSION) is True
    assert protocol_versions_match("2025-11-25", "2024-12-01") is False


def test_protocol_support_helper_reports_supported_versions():
    assert protocol_version_supported(MCP_PROTOCOL_VERSION) is True
    assert protocol_version_supported("2024-12-01") is False

    error = supported_protocol_error("req-1", "2024-12-01")

    assert error["error"]["code"] < 0
    assert error["error"]["data"]["supported"] == list(SUPPORTED_MCP_PROTOCOL_VERSIONS)


def test_mcp_session_headers_include_only_present_values():
    assert mcp_session_headers() == {}
    assert mcp_session_headers(protocol_version=MCP_PROTOCOL_VERSION, session_id="session-1") == {
        MCP_PROTOCOL_VERSION_HEADER: MCP_PROTOCOL_VERSION,
        MCP_SESSION_ID_HEADER: "session-1",
    }


def test_jsonrpc_request_builds_canonical_request_payload():
    assert jsonrpc_request("req-1", "tools/list", {"cursor": "abc"}) == {
        "jsonrpc": "2.0",
        "id": "req-1",
        "method": "tools/list",
        "params": {"cursor": "abc"},
    }


def test_extract_mcp_session_id_is_case_insensitive():
    assert extract_mcp_session_id({"mcp-session-id": "session-1"}) == "session-1"
    assert extract_mcp_session_id({MCP_SESSION_ID_HEADER: " session-2 "}) == "session-2"
    assert extract_mcp_session_id({}) is None


def test_initialize_helpers_build_spec_shaped_payloads():
    assert build_initialize_request(
        "init-1",
        protocol_version="2025-11-25",
        capabilities={"roots": {"listChanged": False}},
        client_info={"name": "pytest", "version": "1.0.0"},
    ) == {
        "jsonrpc": "2.0",
        "id": "init-1",
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {"roots": {"listChanged": False}},
            "clientInfo": {"name": "pytest", "version": "1.0.0"},
        },
    }
    assert build_initialize_result(
        protocol_version="2025-11-25",
        capabilities={"tools": {"listChanged": False}},
        server_info={"name": "secondbrain", "version": "1.0.0"},
        instructions="Use the local MCP tools.",
    ) == {
        "protocolVersion": "2025-11-25",
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": "secondbrain", "version": "1.0.0"},
        "instructions": "Use the local MCP tools.",
    }


def test_parse_initialize_response_returns_ack_with_optional_session():
    parsed = parse_initialize_response(
        {
            "jsonrpc": "2.0",
            "id": "init-1",
            "result": {"protocolVersion": "2025-11-25"},
        },
        expected_protocol_version="2025-11-25",
        session_id="session-1",
    )

    assert parsed == MCPInitializeAck(protocol_version="2025-11-25", session_id="session-1")


def test_parse_initialize_response_reports_invalid_shape_and_protocol_mismatch():
    invalid = parse_initialize_response({}, expected_protocol_version="2025-11-25")
    assert invalid == {"error": {"code": "MCP_BAD_JSON", "message": "invalid initialize response"}}

    mismatch = parse_initialize_response(
        {
            "jsonrpc": "2.0",
            "id": "init-1",
            "result": {"protocolVersion": "2024-12-01"},
        },
        expected_protocol_version="2025-11-25",
    )
    assert mismatch == initialize_protocol_mismatch_error(
        server_protocol_version="2024-12-01",
        expected_protocol_version="2025-11-25",
    )


def test_protocol_mismatch_message_reports_both_versions():
    assert (
        protocol_mismatch_message(
            server_protocol_version="2024-12-01",
            expected_protocol_version="2025-11-25",
        )
        == "server=2024-12-01 host=2025-11-25"
    )
