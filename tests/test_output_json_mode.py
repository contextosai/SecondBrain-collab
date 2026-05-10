"""Tests for structured output utilities."""

from __future__ import annotations

import json

import pytest

from brain.output.json_mode import parse_with_retry, StreamEventType, StreamEvent, print_result


# ---------------------------------------------------------------------------
# parse_with_retry
# ---------------------------------------------------------------------------


def test_parse_with_retry_valid_json():
    """parse_with_retry() returns a dict for valid JSON input."""
    result = parse_with_retry('{"key": "value"}')
    assert result == {"key": "value"}


def test_parse_with_retry_strips_markdown_code_fence():
    """parse_with_retry() strips markdown code fences before parsing."""
    fenced = '```json\n{"answer": 42}\n```'
    result = parse_with_retry(fenced)
    assert result == {"answer": 42}


def test_parse_with_retry_strips_plain_code_fence():
    """parse_with_retry() strips plain ``` fences (no language tag)."""
    fenced = '```\n{"x": 1}\n```'
    result = parse_with_retry(fenced)
    assert result == {"x": 1}


def test_parse_with_retry_raises_for_invalid_json_no_provider():
    """parse_with_retry() raises ValueError for invalid JSON when provider=None."""
    with pytest.raises(ValueError, match="Failed to parse JSON"):
        parse_with_retry("this is not json", provider=None)


def test_parse_with_retry_nested_object():
    """parse_with_retry() handles nested objects."""
    result = parse_with_retry('{"a": {"b": [1, 2, 3]}}')
    assert result["a"]["b"] == [1, 2, 3]


# ---------------------------------------------------------------------------
# StreamEventType
# ---------------------------------------------------------------------------


def test_stream_event_type_has_session_start():
    """StreamEventType has SESSION_START member."""
    assert StreamEventType.SESSION_START == "session_start"


def test_stream_event_type_has_tool_call():
    """StreamEventType has TOOL_CALL member."""
    assert StreamEventType.TOOL_CALL == "tool_call"


def test_stream_event_type_has_text_delta():
    """StreamEventType has TEXT_DELTA member."""
    assert StreamEventType.TEXT_DELTA == "text_delta"


def test_stream_event_type_has_session_end():
    """StreamEventType has SESSION_END member."""
    assert StreamEventType.SESSION_END == "session_end"


# ---------------------------------------------------------------------------
# StreamEvent
# ---------------------------------------------------------------------------


def test_stream_event_to_ndjson_is_valid_json():
    """StreamEvent.to_ndjson() returns a valid JSON string."""
    event = StreamEvent(type=StreamEventType.TEXT_DELTA, data={"text": "hi"})
    line = event.to_ndjson()
    parsed = json.loads(line)  # must not raise
    assert parsed["type"] == "text_delta"
    assert parsed["text"] == "hi"


# ---------------------------------------------------------------------------
# print_result
# ---------------------------------------------------------------------------


def test_print_result_json_mode_dict(capsys):
    """print_result(dict, json_mode=True) writes JSON to stdout."""
    print_result({"a": 1}, json_mode=True)
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data == {"a": 1}


def test_print_result_json_mode_pydantic_model(capsys):
    """print_result handles Pydantic models in json_mode=True."""
    event = StreamEvent(type=StreamEventType.SESSION_END, data={})
    print_result(event, json_mode=True)
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["type"] == "session_end"
