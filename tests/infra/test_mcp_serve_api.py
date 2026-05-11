"""Focused MCP serve API coverage."""

from __future__ import annotations

import asyncio
from threading import Event, Thread

import pytest
from fastapi.testclient import TestClient

from brain.serve import create_serve_app
from brain.serve.routers.mcp import _SSEBuffer, iter_sse_stream

pytestmark = [pytest.mark.integration]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def _parse_sse_frames(raw: str) -> list[dict[str, str]]:
    frames: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in raw.splitlines():
        if not line.strip():
            if current:
                frames.append(current)
                current = {}
            continue
        if ": " in line:
            key, value = line.split(": ", 1)
        else:
            key, value = line, ""
        current[key] = value
    if current:
        frames.append(current)
    return frames


def test_serve_mcp_streamable_http_lifecycle_and_tool_call(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    initialize = client.post(
        "/mcp",
        headers={**_auth_headers(), "Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": "init-1",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0.0"},
            },
        },
    )
    assert initialize.status_code == 200
    payload = initialize.json()["result"]
    assert payload["protocolVersion"] == "2025-11-25"
    assert payload["capabilities"]["logging"] == {}
    assert payload["capabilities"]["completions"] == {}
    assert payload["capabilities"]["tools"]["listChanged"] is False
    assert payload["capabilities"]["prompts"]["listChanged"] is False
    assert payload["capabilities"]["resources"]["subscribe"] is False
    session_id = initialize.headers["MCP-Session-Id"]

    initialized = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert initialized.status_code == 202

    tools = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={"jsonrpc": "2.0", "id": "tools-1", "method": "tools/list", "params": {}},
    )
    assert tools.status_code == 200
    names = [row["name"] for row in tools.json()["result"]["tools"]]
    assert "search_local_context" in names

    prompts = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={"jsonrpc": "2.0", "id": "prompts-1", "method": "prompts/list", "params": {}},
    )
    assert prompts.status_code == 200
    prompt_names = [row["name"] for row in prompts.json()["result"]["prompts"]]
    assert "summarize_local_context" in prompt_names

    resources = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={"jsonrpc": "2.0", "id": "resources-1", "method": "resources/list", "params": {}},
    )
    assert resources.status_code == 200
    resource_uris = [row["uri"] for row in resources.json()["result"]["resources"]]
    assert "secondbrain://context/help" in resource_uris

    resource_templates = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": "templates-1",
            "method": "resources/templates/list",
            "params": {},
        },
    )
    assert resource_templates.status_code == 200
    template_uris = [
        row["uriTemplate"] for row in resource_templates.json()["result"]["resourceTemplates"]
    ]
    assert "secondbrain://context/search{?query,limit}" in template_uris

    help_resource = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": "resource-read-1",
            "method": "resources/read",
            "params": {"uri": "secondbrain://context/help"},
        },
    )
    assert help_resource.status_code == 200
    help_text = help_resource.json()["result"]["contents"][0]["text"]
    assert "search_local_context" in help_text

    prompt = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": "prompt-get-1",
            "method": "prompts/get",
            "params": {
                "name": "summarize_local_context",
                "arguments": {"query": "nonexistent", "limit": 2},
            },
        },
    )
    assert prompt.status_code == 200
    prompt_messages = prompt.json()["result"]["messages"]
    assert len(prompt_messages) == 2
    assert "nonexistent" in prompt_messages[0]["content"]["text"]

    prompt_completion = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": "complete-prompt-1",
            "method": "completion/complete",
            "params": {
                "ref": {"type": "ref/prompt", "name": "summarize_local_context"},
                "argument": {"name": "limit", "value": "1"},
            },
        },
    )
    assert prompt_completion.status_code == 200
    assert prompt_completion.json()["result"]["completion"]["values"] == ["1", "10"]

    set_level = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": "set-level-1",
            "method": "logging/setLevel",
            "params": {"level": "debug"},
        },
    )
    assert set_level.status_code == 200
    assert set_level.json()["result"] == {}

    resource_completion = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": "complete-resource-1",
            "method": "completion/complete",
            "params": {
                "ref": {
                    "type": "ref/resource",
                    "uri": "secondbrain://context/search{?query,limit}",
                },
                "argument": {"name": "limit", "value": "2"},
            },
        },
    )
    assert resource_completion.status_code == 200
    assert resource_completion.json()["result"]["completion"]["values"] == ["20"]

    tool_call = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": "call-1",
            "method": "tools/call",
            "params": {
                "name": "search_local_context",
                "arguments": {"query": "nonexistent", "limit": 2},
            },
        },
    )
    assert tool_call.status_code == 200
    result = tool_call.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["query"] == "nonexistent"
    assert result["structuredContent"]["count"] == 0

    deleted = client.delete(
        "/mcp",
        headers={**_auth_headers(), "MCP-Session-Id": session_id},
    )
    assert deleted.status_code == 204


def test_iter_sse_stream_replays_and_delivers_live_messages() -> None:
    buffer = _SSEBuffer()
    session_id = "session-1"
    initial = buffer.add(
        session_id,
        {
            "jsonrpc": "2.0",
            "method": "notifications/message",
            "params": {"level": "info", "data": "ready"},
        },
    )
    seen_disconnect_checks = 0

    class _FakeRequest:
        async def is_disconnected(self) -> bool:
            nonlocal seen_disconnect_checks
            seen_disconnect_checks += 1
            return False

    async def _exercise() -> list[bytes]:
        stream = iter_sse_stream(
            _FakeRequest(),
            sse_buffer=buffer,
            session_id=session_id,
            last_event_id=None,
            poll_interval_s=0.01,
            keepalive_polls=50,
        )
        primer = await anext(stream)
        replay = await anext(stream)

        async def _publish_later() -> None:
            await asyncio.sleep(0.02)
            buffer.add(
                session_id,
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/message",
                    "params": {"level": "debug", "data": "live"},
                },
            )

        publisher = asyncio.create_task(_publish_later())
        live = await asyncio.wait_for(anext(stream), timeout=1)
        await publisher
        return [primer, replay, live]

    primer, replay, live = asyncio.run(_exercise())

    assert primer.startswith(f"id: {session_id}:primer".encode("utf-8"))
    assert b"ready" in replay
    assert b"live" in live
    assert initial.event_id in replay.decode("utf-8")
    assert seen_disconnect_checks > 0


def test_serve_mcp_rejects_unsupported_protocol_version(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    initialize = client.post(
        "/mcp",
        headers={**_auth_headers(), "Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": "init-legacy",
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-12-01",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0.0"},
            },
        },
    )

    assert initialize.status_code == 400
    payload = initialize.json()
    assert payload["error"]["code"] == -32602
    assert "Unsupported MCP protocol version" in payload["error"]["message"]
    assert payload["error"]["data"]["supported"] == ["2025-11-25"]
    assert "MCP-Session-Id" not in initialize.headers


def test_serve_mcp_returns_cancelled_error_for_inflight_request(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    worker_client = TestClient(app)

    initialize = client.post(
        "/mcp",
        headers={**_auth_headers(), "Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": "init-cancel",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0.0"},
            },
        },
    )
    session_id = initialize.headers["MCP-Session-Id"]
    client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )

    started = Event()
    release = Event()

    def _slow_call_tool(name: str, arguments: dict[str, object]):
        del name, arguments
        started.set()
        assert release.wait(timeout=2)
        return {
            "query": "cancelled",
            "limit": 1,
            "count": 0,
            "results": [],
            "text": "cancelled",
        }

    monkeypatch.setattr("brain.serve.mcp.context_server.call_tool", _slow_call_tool)
    response_holder: dict[str, object] = {}

    def _run_request():
        response_holder["response"] = worker_client.post(
            "/mcp",
            headers={
                **_auth_headers(),
                "MCP-Session-Id": session_id,
                "MCP-Protocol-Version": "2025-11-25",
            },
            json={
                "jsonrpc": "2.0",
                "id": "call-cancel-1",
                "method": "tools/call",
                "params": {
                    "name": "search_local_context",
                    "arguments": {"query": "cancelled", "limit": 1},
                },
            },
        )

    request_thread = Thread(target=_run_request)
    request_thread.start()
    assert started.wait(timeout=2)

    cancel = client.post(
        "/mcp",
        headers={
            **_auth_headers(),
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": "call-cancel-1"},
        },
    )
    assert cancel.status_code == 202

    release.set()
    request_thread.join(timeout=2)
    response = response_holder["response"]
    assert response.status_code == 200
    payload = response.json()
    assert payload["error"]["code"] == -32800
    assert payload["error"]["message"] == "Request cancelled."
