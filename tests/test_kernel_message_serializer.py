"""Tests for the provider-neutral message serializers."""

from __future__ import annotations

import json

from brain.kernel.items import (
    GuardrailItem,
    HandoffItem,
    MessageItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
)
from brain.kernel.message_serializer import (
    items_to_anthropic_messages,
    items_to_openai_messages,
    parse_anthropic_response_to_reply,
    parse_openai_response_to_reply,
)


# ---------------------------------------------------------------------------
# Anthropic serialiser
# ---------------------------------------------------------------------------


def test_anthropic_serialises_user_and_assistant_text():
    items = [
        UserMessageItem(agent_name="u", content="hi"),
        MessageItem(agent_name="a", content="hello"),
    ]
    msgs = items_to_anthropic_messages(items)
    assert msgs == [
        {"role": "user", "content": [{"type": "text", "text": "hi"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "hello"}]},
    ]


def test_anthropic_serialises_tool_use_block():
    items = [
        ToolCallItem(
            agent_name="a",
            tool_name="search",
            arguments={"q": "x"},
            call_id="c1",
        ),
    ]
    msgs = items_to_anthropic_messages(items)
    block = msgs[0]["content"][0]
    assert block["type"] == "tool_use"
    assert block["id"] == "c1"
    assert block["name"] == "search"
    assert block["input"] == {"q": "x"}


def test_anthropic_serialises_tool_result_block():
    items = [
        ToolOutputItem(
            agent_name="a",
            tool_name="search",
            output={"hits": 3},
            success=True,
            call_id="c1",
        ),
    ]
    msgs = items_to_anthropic_messages(items)
    block = msgs[0]["content"][0]
    assert msgs[0]["role"] == "user"
    assert block["type"] == "tool_result"
    assert block["tool_use_id"] == "c1"
    # Tool output is JSON-encoded.
    assert "hits" in block["content"]


def test_anthropic_serialises_tool_failure_as_error_block():
    items = [
        ToolOutputItem(
            agent_name="a",
            tool_name="search",
            success=False,
            error="boom",
            call_id="c1",
        ),
    ]
    msgs = items_to_anthropic_messages(items)
    block = msgs[0]["content"][0]
    assert block["is_error"] is True
    assert "boom" in block["content"]


def test_anthropic_skips_system_handoff_guardrail():
    items = [
        MessageItem(agent_name="a", content="sys", role="system"),
        HandoffItem(agent_name="framework", from_agent="a", to_agent="b"),
        GuardrailItem(agent_name="g", guardrail_name="g", stage="input", tripped=False),
        UserMessageItem(agent_name="u", content="hi"),
    ]
    msgs = items_to_anthropic_messages(items)
    assert len(msgs) == 1
    assert msgs[0]["role"] == "user"


# ---------------------------------------------------------------------------
# Anthropic parser
# ---------------------------------------------------------------------------


def test_parse_anthropic_text_only():
    response = {
        "content": [{"type": "text", "text": "hello"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 100, "output_tokens": 5},
    }
    reply = parse_anthropic_response_to_reply(response)
    assert reply.content == "hello"
    assert reply.finish_reason == "stop"
    assert reply.usage.input_tokens == 100
    assert reply.usage.output_tokens == 5
    assert reply.tool_calls == []


def test_parse_anthropic_tool_use():
    response = {
        "content": [
            {"type": "text", "text": "calling..."},
            {
                "type": "tool_use",
                "id": "tu_1",
                "name": "search",
                "input": {"q": "x"},
            },
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 50, "output_tokens": 10},
    }
    reply = parse_anthropic_response_to_reply(response)
    assert reply.finish_reason == "tool_calls"
    assert reply.content == "calling..."
    assert len(reply.tool_calls) == 1
    call = reply.tool_calls[0]
    assert call.name == "search"
    assert call.arguments == {"q": "x"}
    assert call.call_id == "tu_1"


def test_parse_anthropic_picks_up_cache_read_tokens():
    response = {
        "content": [],
        "stop_reason": "end_turn",
        "usage": {
            "input_tokens": 1000,
            "output_tokens": 50,
            "cache_read_input_tokens": 800,
        },
    }
    reply = parse_anthropic_response_to_reply(response)
    assert reply.usage.cached_input_tokens == 800


def test_parse_anthropic_max_tokens_finish():
    response = {"content": [{"type": "text", "text": "truncated"}], "stop_reason": "max_tokens"}
    reply = parse_anthropic_response_to_reply(response)
    assert reply.finish_reason == "length"


# ---------------------------------------------------------------------------
# OpenAI serialiser
# ---------------------------------------------------------------------------


def test_openai_serialises_user_and_assistant():
    items = [
        UserMessageItem(agent_name="u", content="hi"),
        MessageItem(agent_name="a", content="hello"),
    ]
    msgs = items_to_openai_messages(items)
    assert msgs == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]


def test_openai_serialises_tool_calls_on_assistant_then_tool_message():
    items = [
        ToolCallItem(agent_name="a", tool_name="search", arguments={"q": "x"}, call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="search", output="hit", call_id="c1"),
    ]
    msgs = items_to_openai_messages(items)
    # Assistant message has tool_calls, then a tool-role message follows.
    assert msgs[0]["role"] == "assistant"
    assert msgs[0]["tool_calls"][0]["function"]["name"] == "search"
    assert json.loads(msgs[0]["tool_calls"][0]["function"]["arguments"]) == {"q": "x"}
    assert msgs[1]["role"] == "tool"
    assert msgs[1]["tool_call_id"] == "c1"
    assert msgs[1]["content"] == "hit"


def test_openai_serialises_failed_tool_as_error_string():
    items = [
        ToolCallItem(agent_name="a", tool_name="t", call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="t", success=False, error="boom", call_id="c1"),
    ]
    msgs = items_to_openai_messages(items)
    tool_msg = msgs[1]
    assert tool_msg["content"] == "boom"


def test_openai_groups_multiple_tool_calls_into_one_assistant_message():
    items = [
        ToolCallItem(agent_name="a", tool_name="t1", call_id="c1"),
        ToolCallItem(agent_name="a", tool_name="t2", call_id="c2"),
        ToolOutputItem(agent_name="a", tool_name="t1", output="x", call_id="c1"),
    ]
    msgs = items_to_openai_messages(items)
    assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    assert len(assistant_msgs[0]["tool_calls"]) == 2


# ---------------------------------------------------------------------------
# OpenAI parser
# ---------------------------------------------------------------------------


def test_parse_openai_text_response():
    response = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "hello", "tool_calls": []},
            }
        ],
        "usage": {"prompt_tokens": 100, "completion_tokens": 5},
    }
    reply = parse_openai_response_to_reply(response)
    assert reply.content == "hello"
    assert reply.finish_reason == "stop"
    assert reply.usage.input_tokens == 100
    assert reply.usage.output_tokens == 5
    assert reply.tool_calls == []


def test_parse_openai_tool_call_response():
    response = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "search",
                                "arguments": json.dumps({"q": "x"}),
                            },
                        }
                    ],
                },
            }
        ],
    }
    reply = parse_openai_response_to_reply(response)
    assert reply.finish_reason == "tool_calls"
    assert len(reply.tool_calls) == 1
    assert reply.tool_calls[0].name == "search"
    assert reply.tool_calls[0].arguments == {"q": "x"}
    assert reply.tool_calls[0].call_id == "call_1"


def test_parse_openai_cached_and_reasoning_tokens():
    response = {
        "choices": [{"message": {"content": "x"}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 1000,
            "completion_tokens": 50,
            "prompt_tokens_details": {"cached_tokens": 700},
            "completion_tokens_details": {"reasoning_tokens": 20},
        },
    }
    reply = parse_openai_response_to_reply(response)
    assert reply.usage.cached_input_tokens == 700
    assert reply.usage.reasoning_tokens == 20


def test_parse_openai_content_filter_to_refusal():
    response = {
        "choices": [
            {"finish_reason": "content_filter", "message": {"content": "", "refusal": "blocked"}}
        ]
    }
    reply = parse_openai_response_to_reply(response)
    assert reply.finish_reason == "refusal"
    assert reply.refusal == "blocked"


def test_parse_openai_handles_malformed_tool_arguments():
    response = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c",
                            "type": "function",
                            "function": {"name": "t", "arguments": "not json"},
                        }
                    ],
                },
            }
        ]
    }
    reply = parse_openai_response_to_reply(response)
    # Malformed JSON stashed under _raw for adapter handling.
    assert reply.tool_calls[0].arguments == {"_raw": "not json"}
