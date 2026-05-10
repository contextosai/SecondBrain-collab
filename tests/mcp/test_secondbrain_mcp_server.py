from __future__ import annotations

import json

from brain.mcp import server


def test_tool_inventory_exposes_first_class_brain_tools() -> None:
    names = {tool["name"] for tool in server.TOOL_DEFS}

    assert names == {
        "sb_ask",
        "sb_ingest",
        "sb_pack",
        "sb_open_loops",
        "sb_decision_extract",
        "sb_grounded_answer",
        "sb_recall",
        "sb_meeting_extract",
    }


def test_initialize_returns_mcp_capabilities() -> None:
    response = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": "init-1",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "pytest"},
            },
        }
    )

    assert response is not None
    assert response["id"] == "init-1"
    result = response["result"]
    assert result["protocolVersion"] == "2025-11-25"
    assert result["capabilities"]["tools"]["listChanged"] is False
    assert result["serverInfo"]["name"] == "secondbrain"
    assert "sb_ingest" in result["instructions"]


def test_tools_list_returns_inventory() -> None:
    response = server.handle_message(
        {"jsonrpc": "2.0", "id": "tools-1", "method": "tools/list", "params": {}}
    )

    assert response is not None
    tools = response["result"]["tools"]
    assert [tool["name"] for tool in tools[:3]] == ["sb_ask", "sb_ingest", "sb_pack"]
    assert response["result"]["nextCursor"] is None


def test_tools_call_wraps_structured_content(monkeypatch) -> None:
    monkeypatch.setitem(
        server.TOOL_HANDLERS,
        "sb_ask",
        lambda args: {
            "question": args["question"],
            "answer": "Use the context pack.",
            "text": "Use the context pack.",
        },
    )

    response = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": "call-1",
            "method": "tools/call",
            "params": {"name": "sb_ask", "arguments": {"question": "What matters?"}},
        }
    )

    assert response is not None
    result = response["result"]
    assert result["isError"] is False
    assert result["content"] == [{"type": "text", "text": "Use the context pack."}]
    assert result["structuredContent"]["question"] == "What matters?"


def test_decision_extract_handles_plain_labeled_lines() -> None:
    payload = server.call_tool(
        "sb_decision_extract",
        {"content": ("Decision: ship the MCP server.\nAction: @alex to add tests by 2026-04-25")},
    )

    assert payload["decision_count"] == 1
    assert payload["action_count"] == 1
    assert payload["decisions"][0]["text"] == "ship the MCP server."
    assert payload["actions"][0]["owner"] == "alex"
    assert payload["actions"][0]["due_date"] == "2026-04-25"


def test_notification_does_not_emit_response() -> None:
    assert server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_stdio_line_protocol_smoke(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "sys.stdin",
        iter(
            [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": "ping-1",
                        "method": "ping",
                        "params": {},
                    }
                )
                + "\n"
            ]
        ),
    )

    server.main()

    output = json.loads(capsys.readouterr().out)
    assert output == {"jsonrpc": "2.0", "id": "ping-1", "result": {}}
