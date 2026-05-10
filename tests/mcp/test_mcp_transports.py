"""MCP transport behavior tests."""

from __future__ import annotations

import json
from queue import Empty, Queue

from brain.adapters.mcp.models import MCPServerConfig
from brain.adapters.mcp.transports import (
    StdioMCPTransport,
    StreamableHTTPMCPTransport,
    _SSEFrame,
)
from brain.mcp.protocol import jsonrpc_success


class _FakeStdin:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.closed = False

    def write(self, value: str) -> None:
        self.lines.append(value)

    def flush(self) -> None:
        return

    def close(self) -> None:
        self.closed = True


class _FakeStdout:
    def __init__(self, lines: list[str] | None = None) -> None:
        self._queue: Queue[str] = Queue()
        for line in lines or []:
            self.push(line)

    def push(self, value: str) -> None:
        self._queue.put(value)

    def readline(self) -> str:
        try:
            return self._queue.get(timeout=0.05)
        except Empty:
            return ""


class _FakeStderr:
    def __init__(self, text: str = "") -> None:
        self._text = text

    def read(self) -> str:
        return self._text


class _FakeProcess:
    def __init__(
        self, lines: list[str] | None = None, *, returncode: int = 0, stderr: str = ""
    ) -> None:
        self.stdin = _FakeStdin()
        self.stdout = _FakeStdout(lines)
        self.stderr = _FakeStderr(stderr)
        self.returncode = returncode
        self.terminated = False
        self.killed = False
        self.wait_calls: list[int | None] = []

    def poll(self):
        return self.returncode if self.terminated else None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: int | None = None) -> int:
        self.wait_calls.append(timeout)
        self.terminated = True
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.terminated = True


def test_streamable_http_transport_reuses_initialized_session_across_operations(monkeypatch):
    transport = StreamableHTTPMCPTransport(
        config=MCPServerConfig(
            name="demo",
            protocol="mcp",
            protocol_version="2025-11-25",
            transport="streamable_http",
            url="https://example.com/mcp",
        )
    )
    calls: list[tuple[dict[str, object], dict[str, str], bool]] = []
    deleted: list[dict[str, str]] = []

    monkeypatch.setattr(transport, "_start_sse_pump", lambda: None)
    monkeypatch.setattr(transport, "_delete_session", lambda *, headers: deleted.append(headers))

    def fake_send_json_rpc(
        payload: dict[str, object], *, headers: dict[str, str], expect_response: bool
    ):
        calls.append((payload, headers, expect_response))
        method = payload.get("method")
        if method == "initialize":
            return (
                200,
                {"mcp-session-id": "session-1"},
                {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"protocolVersion": "2025-11-25"},
                },
            )
        if method == "notifications/initialized":
            return 202, {}, {}
        if method == "tools/list":
            cursor = (payload.get("params") or {}).get("cursor")
            if cursor == "cursor-1":
                return (
                    200,
                    {},
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {
                            "tools": [{"name": "delete_note", "inputSchema": {"type": "object"}}],
                        },
                    },
                )
            return (
                200,
                {},
                {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "tools": [{"name": "list_notes", "inputSchema": {"type": "object"}}],
                        "nextCursor": "cursor-1",
                    },
                },
            )
        if method == "resources/read":
            return (
                200,
                {},
                {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"contents": [{"uri": "mcp://demo/doc"}]},
                },
            )
        raise AssertionError(f"unexpected payload: {payload}")

    monkeypatch.setattr(transport, "_send_json_rpc", fake_send_json_rpc)

    tools = transport.list_tools()
    resource = transport.read_resource("mcp://demo/doc")
    transport.close()

    assert [tool.name for tool in tools] == ["list_notes", "delete_note"]
    assert resource["contents"][0]["uri"] == "mcp://demo/doc"
    assert [payload.get("method") for payload, _headers, _expect in calls] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/list",
        "resources/read",
    ]
    assert deleted == [
        {
            "MCP-Protocol-Version": "2025-11-25",
            "MCP-Session-Id": "session-1",
        }
    ]


def test_streamable_http_transport_handles_nested_server_requests_and_notifications(monkeypatch):
    transport = StreamableHTTPMCPTransport(
        config=MCPServerConfig(
            name="demo",
            protocol="mcp",
            protocol_version="2025-11-25",
            transport="streamable_http",
            url="https://example.com/mcp",
        )
    )
    posted: list[dict[str, object]] = []
    monkeypatch.setattr(transport, "_post_server_response", lambda payload: posted.append(payload))
    transport._client_runtime = type(
        "_FakeRuntime",
        (),
        {
            "handle_request": lambda self, payload: jsonrpc_success(
                payload.get("id"),
                {"roots": [{"uri": "file:///tmp/demo", "name": "demo"}]},
            ),
            "handle_notification": lambda self, payload: False,
            "capabilities": lambda self: {"roots": {"listChanged": False}},
        },
    )()
    transport._active_requests.add("req-1")

    transport._handle_sse_frame(
        _SSEFrame(
            event_id="session-1:1",
            data='{"jsonrpc":"2.0","id":"server-req","method":"roots/list","params":{}}',
        )
    )
    transport._handle_sse_frame(
        _SSEFrame(
            event_id="session-1:2",
            data='{"jsonrpc":"2.0","method":"notifications/message","params":{"level":"info"}}',
        )
    )

    assert transport._last_event_id == "session-1:2"
    assert posted == [
        {
            "jsonrpc": "2.0",
            "id": "server-req",
            "result": {"roots": [{"uri": "file:///tmp/demo", "name": "demo"}]},
        }
    ]
    assert transport._notifications_since(0) == [
        {"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info"}}
    ]


def test_streamable_http_transport_retries_after_url_elicitation_completion(monkeypatch):
    transport = StreamableHTTPMCPTransport(
        config=MCPServerConfig(
            name="demo",
            protocol="mcp",
            protocol_version="2025-11-25",
            transport="streamable_http",
            url="https://example.com/mcp",
        )
    )
    monkeypatch.setattr(transport, "_start_sse_pump", lambda: None)
    call_attempts: list[dict[str, object]] = []
    transport._client_runtime = type(
        "_FakeRuntime",
        (),
        {
            "process_url_elicitation_requirement": lambda self, payload: True,
            "handle_notification": lambda self, payload: True,
            "capabilities": lambda self: {},
        },
    )()

    def fake_send_json_rpc(
        payload: dict[str, object], *, headers: dict[str, str], expect_response: bool
    ):
        method = payload.get("method")
        if method == "initialize":
            return (
                200,
                {"MCP-Session-Id": "session-1"},
                {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"protocolVersion": "2025-11-25"},
                },
            )
        if method == "notifications/initialized":
            return 202, {}, {}
        if method == "tools/call":
            call_attempts.append(payload)
            if len(call_attempts) == 1:
                return (
                    200,
                    {},
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "error": {
                            "code": -32042,
                            "message": "needs authorization",
                            "data": {"elicitations": []},
                        },
                    },
                )
            return (
                200,
                {},
                {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"ok": True},
                },
            )
        raise AssertionError(f"unexpected payload: {payload}")

    monkeypatch.setattr(transport, "_send_json_rpc", fake_send_json_rpc)

    result = transport.call_tool("demo_tool", {"x": 1})

    assert result.ok is True
    assert len(call_attempts) == 2


def test_streamable_http_transport_cancel_request_posts_notification(monkeypatch):
    transport = StreamableHTTPMCPTransport(
        config=MCPServerConfig(
            name="demo",
            protocol="mcp",
            protocol_version="2025-11-25",
            transport="streamable_http",
            url="https://example.com/mcp",
        )
    )
    posted: list[dict[str, object]] = []
    transport._session_id = "session-1"
    transport._protocol_version = "2025-11-25"
    transport._active_requests.add("req-1")

    monkeypatch.setattr(
        transport,
        "_send_json_rpc",
        lambda payload, **kwargs: posted.append(payload) or (202, {}, {}),
    )

    assert transport.cancel_request("req-1", reason="timeout") is True
    assert posted == [
        {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": "req-1", "reason": "timeout"},
        }
    ]


def test_streamable_http_transport_uses_shared_error_mapping_for_resource_prompt_and_tool(
    monkeypatch,
):
    transport = StreamableHTTPMCPTransport(
        config=MCPServerConfig(
            name="demo",
            protocol="mcp",
            protocol_version="2025-11-25",
            transport="streamable_http",
            url="https://example.com/mcp",
        )
    )
    responses = iter(
        [
            {"error": {"code": "RESOURCE_FAIL", "message": "resource unavailable"}},
            {"error": {"code": "PROMPT_FAIL", "message": "prompt unavailable"}},
            {"error": {"code": "MCP_TIMEOUT", "message": "timed out"}},
        ]
    )
    monkeypatch.setattr(transport, "_invoke", lambda method, params: next(responses))

    resource = transport.read_resource("mcp://demo/doc")
    prompt = transport.get_prompt("demo_prompt", {"x": 1})
    call = transport.call_tool("demo_tool", {"x": 1})

    assert resource == {"error": "resource unavailable", "error_code": "RESOURCE_FAIL"}
    assert prompt == {"error": "prompt unavailable", "error_code": "PROMPT_FAIL"}
    assert call.ok is False
    assert call.error_code == "MCP_TIMEOUT"
    assert call.error_message == "timed out"
    assert call.retryable is True


def test_stdio_transport_reuses_process_across_operations(monkeypatch):
    transport = StdioMCPTransport(
        config=MCPServerConfig(
            name="demo",
            protocol="mcp",
            protocol_version="2025-11-25",
            transport="stdio",
            command="demo-mcp",
            args=("--serve",),
        )
    )
    process = _FakeProcess()
    open_calls: list[list[str]] = []
    ids = iter(["init-1", "req-1", "req-2", "req-3"])

    monkeypatch.setattr(
        "brain.adapters.mcp.transports.uuid.uuid4",
        lambda: type("_UUID", (), {"hex": next(ids)})(),
    )
    monkeypatch.setattr(transport, "_start_reader", lambda: None)
    monkeypatch.setattr(
        transport,
        "_open_process",
        lambda: open_calls.append(["demo-mcp", "--serve"]) or process,
    )

    responses = iter(
        [
            {"jsonrpc": "2.0", "id": "init-1", "result": {"protocolVersion": "2025-11-25"}},
            {
                "jsonrpc": "2.0",
                "id": "req-1",
                "result": {
                    "tools": [{"name": "list_notes", "inputSchema": {"type": "object"}}],
                    "nextCursor": "cursor-1",
                },
            },
            {
                "jsonrpc": "2.0",
                "id": "req-2",
                "result": {
                    "tools": [{"name": "delete_note", "inputSchema": {"type": "object"}}],
                },
            },
            {
                "jsonrpc": "2.0",
                "id": "req-3",
                "result": {"contents": [{"uri": "mcp://demo/doc"}]},
            },
        ]
    )
    monkeypatch.setattr(
        transport,
        "_wait_for_response",
        lambda request_id, pending: next(responses),
    )

    tools = transport.list_tools()
    resource = transport.read_resource("mcp://demo/doc")

    assert open_calls == [["demo-mcp", "--serve"]]
    assert [tool.name for tool in tools] == ["list_notes", "delete_note"]
    assert resource["contents"][0]["uri"] == "mcp://demo/doc"

    written = [json.loads(line.strip()) for line in process.stdin.lines]
    assert [item.get("method") for item in written] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/list",
        "resources/read",
    ]


def test_stdio_transport_answers_nested_server_requests(monkeypatch):
    transport = StdioMCPTransport(
        config=MCPServerConfig(
            name="demo",
            protocol="mcp",
            protocol_version="2025-11-25",
            transport="stdio",
            command="demo-mcp",
        )
    )
    process = _FakeProcess()
    transport._proc = process
    transport._client_runtime = type(
        "_FakeRuntime",
        (),
        {
            "handle_request": lambda self, payload: jsonrpc_success(
                payload.get("id"),
                {
                    "roots": [
                        {"uri": "file:///tmp/demo", "name": "demo"},
                    ]
                },
            ),
            "handle_notification": lambda self, payload: True,
            "capabilities": lambda self: {"roots": {"listChanged": False}},
        },
    )()
    transport._active_requests.add("req-1")

    transport._handle_incoming_payload(
        {"jsonrpc": "2.0", "id": "server-req", "method": "roots/list", "params": {}}
    )

    written = [json.loads(line.strip()) for line in process.stdin.lines]
    assert written[-1]["id"] == "server-req"
    assert written[-1]["result"]["roots"] == [{"uri": "file:///tmp/demo", "name": "demo"}]


def test_stdio_transport_returns_protocol_mismatch_from_initialize(monkeypatch):
    transport = StdioMCPTransport(
        config=MCPServerConfig(
            name="demo",
            protocol="mcp",
            protocol_version="2025-11-25",
            transport="stdio",
            command="demo-mcp",
        )
    )
    process = _FakeProcess()
    monkeypatch.setattr(transport, "_start_reader", lambda: None)
    monkeypatch.setattr(transport, "_open_process", lambda: process)
    monkeypatch.setattr(
        transport,
        "_wait_for_response",
        lambda request_id, pending: {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"protocolVersion": "2024-12-01"},
        },
    )

    response = transport._ensure_session()

    assert response["error"]["code"] == "MCP_PROTOCOL_MISMATCH"
    assert "server=2024-12-01 host=2025-11-25" in response["error"]["message"]


def test_streamable_http_transport_parses_sse_frames_with_ids_and_multiline_data():
    raw = (
        "id: session-1:primer\n"
        "data:\n\n"
        "id: session-1:1\n"
        'data: {"jsonrpc":"2.0",\n'
        'data: "method":"notifications/message"}\n\n'
    )

    frames = StreamableHTTPMCPTransport._parse_sse_frames(raw)

    assert [(frame.event_id, frame.data) for frame in frames] == [
        ("session-1:primer", None),
        ("session-1:1", '{"jsonrpc":"2.0",\n"method":"notifications/message"}'),
    ]
