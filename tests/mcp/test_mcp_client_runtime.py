"""Tests for optional MCP client capability handling."""

from __future__ import annotations

from threading import Timer

from brain.providers.base import ProviderResult
from brain.adapters.mcp.client_runtime import MCPClientRuntime

from tests.mcp.helpers import settings


def test_mcp_client_runtime_lists_allowed_roots(test_env, tmp_path) -> None:
    _ = test_env
    configured = settings()
    root_a = tmp_path / "workspace-a"
    root_b = tmp_path / "workspace-b"
    root_a.mkdir()
    root_b.mkdir()
    configured.allowed_file_roots = [str(root_a), str(root_b), str(root_a)]
    runtime = MCPClientRuntime(server_name="demo", settings=configured)

    response = runtime.handle_request(
        {"jsonrpc": "2.0", "id": "roots-1", "method": "roots/list", "params": {}}
    )

    assert response["result"]["roots"] == [
        {"uri": root_a.resolve().as_uri(), "name": "workspace-a"},
        {"uri": root_b.resolve().as_uri(), "name": "workspace-b"},
    ]


def test_mcp_client_runtime_sampling_uses_provider_and_returns_assistant_message(
    test_env,
) -> None:
    _ = test_env
    configured = settings()
    configured.chat.default_provider = "openai"
    configured.chat.default_model = "gpt-4.1-mini"

    class _FakeProvider:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return ProviderResult(text="Sampled answer", input_tokens=12, output_tokens=7)

    provider = _FakeProvider()
    runtime = MCPClientRuntime(
        server_name="demo",
        settings=configured,
        provider_factory=lambda provider_name, model_name: provider,
    )

    response = runtime.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "sample-1",
            "method": "sampling/createMessage",
            "params": {
                "systemPrompt": "You are helpful.",
                "messages": [
                    {"role": "user", "content": {"type": "text", "text": "Hello there"}},
                ],
            },
        }
    )

    assert provider.calls[0]["messages"] == [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Hello there"},
    ]
    assert response["result"] == {
        "model": "gpt-4.1-mini",
        "stopReason": "endTurn",
        "role": "assistant",
        "content": {"type": "text", "text": "Sampled answer"},
        "usage": {"inputTokens": 12, "outputTokens": 7},
    }


def test_mcp_client_runtime_form_elicitation_collects_content(test_env) -> None:
    _ = test_env
    responses = iter(["accept", "octocat", "42", "accept"])
    runtime = MCPClientRuntime(
        server_name="demo",
        settings=settings(),
        prompt_text_fn=lambda **kwargs: next(responses),
        prompt_confirm_fn=lambda **kwargs: True,
    )

    response = runtime.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "elicitation-1",
            "method": "elicitation/create",
            "params": {
                "mode": "form",
                "message": "Please provide details.",
                "requestedSchema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "title": "Name"},
                        "age": {"type": "integer", "title": "Age", "minimum": 18},
                    },
                    "required": ["name", "age"],
                },
            },
        }
    )

    assert response["result"] == {"action": "accept", "content": {"name": "octocat", "age": 42}}


def test_mcp_client_runtime_url_elicitation_requires_accept_and_opens_browser(test_env) -> None:
    _ = test_env
    opened: list[str] = []
    runtime = MCPClientRuntime(
        server_name="demo",
        settings=settings(),
        prompt_text_fn=lambda **kwargs: "accept",
        prompt_confirm_fn=lambda **kwargs: True,
        browser_open_fn=lambda url, **kwargs: opened.append(url) or True,
    )

    response = runtime.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "elicitation-2",
            "method": "elicitation/create",
            "params": {
                "mode": "url",
                "message": "Authorize access.",
                "elicitationId": "elicitation-123",
                "url": "https://example.com/connect",
            },
        }
    )

    assert response["result"] == {"action": "accept"}
    assert opened == ["https://example.com/connect"]


def test_mcp_client_runtime_waits_for_url_elicitation_completion(test_env) -> None:
    _ = test_env
    runtime = MCPClientRuntime(
        server_name="demo",
        settings=settings(),
        prompt_text_fn=lambda **kwargs: "accept",
        prompt_confirm_fn=lambda **kwargs: True,
        browser_open_fn=lambda url, **kwargs: True,
    )

    response = runtime.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "elicitation-3",
            "method": "elicitation/create",
            "params": {
                "mode": "url",
                "message": "Authorize access.",
                "elicitationId": "elicitation-456",
                "url": "https://example.com/connect",
            },
        }
    )
    assert response["result"] == {"action": "accept"}
    assert runtime.has_completed_elicitation("elicitation-456") is False

    runtime.handle_notification(
        {
            "jsonrpc": "2.0",
            "method": "notifications/elicitation/complete",
            "params": {"elicitationId": "elicitation-456"},
        }
    )

    assert runtime.wait_for_elicitation_completion("elicitation-456", timeout_s=0.01) is True
    assert runtime.has_completed_elicitation("elicitation-456") is True


def test_mcp_client_runtime_processes_url_elicitation_required_error(test_env) -> None:
    _ = test_env
    opened: list[str] = []
    runtime = MCPClientRuntime(
        server_name="demo",
        settings=settings(),
        prompt_text_fn=lambda **kwargs: "accept",
        prompt_confirm_fn=lambda **kwargs: True,
        browser_open_fn=lambda url, **kwargs: opened.append(url) or True,
    )
    error_payload = {
        "jsonrpc": "2.0",
        "id": "request-1",
        "error": {
            "code": -32042,
            "message": "This request requires more information.",
            "data": {
                "elicitations": [
                    {
                        "mode": "url",
                        "elicitationId": "elicitation-789",
                        "url": "https://example.com/authorize",
                        "message": "Authorize access.",
                    }
                ]
            },
        },
    }

    def _complete() -> None:
        runtime.handle_notification(
            {
                "jsonrpc": "2.0",
                "method": "notifications/elicitation/complete",
                "params": {"elicitationId": "elicitation-789"},
            }
        )

    timer = Timer(0.01, _complete)
    timer.start()
    try:
        assert runtime.process_url_elicitation_requirement(error_payload, timeout_s=0.5) is True
    finally:
        timer.join(timeout=0.1)

    assert opened == ["https://example.com/authorize"]
