"""Tests for structured output, tool validation, and semantic tool selection."""

from __future__ import annotations

from typing import Any

import pytest

from brain.agent.structured_output import (
    StructuredOutputEngine,
    _inject_before_last_user,
    _parse_json,
    _validate_required_keys,
)
from brain.agent.tool_selector import SemanticToolSelector, _tokenize, _tool_name
from brain.agent.tool_validator import ToolArgValidator, ValidationResult, _coerce

pytestmark = [pytest.mark.integration]


class _MockProvider:
    name = "mock"

    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self._call_count = 0

    def generate(self, messages, tools, tool_choice="auto", **kwargs):
        from brain.providers.base import ProviderResult

        resp = self._responses[min(self._call_count, len(self._responses) - 1)]
        self._call_count += 1
        return ProviderResult(text=resp)


class _AnthropicMockProvider:
    name = "anthropic:claude"

    def __init__(self, tool_call_args: dict | None = None):
        self._tool_call_args = tool_call_args or {}

    def generate(self, messages, tools, tool_choice="auto", **kwargs):
        from brain.providers.base import ProviderResult, ToolCall

        tc = ToolCall(
            id="tc_001",
            name=tools[0]["name"] if tools else "output",
            arguments=self._tool_call_args,
        )
        return ProviderResult(tool_calls=[tc])


class TestStructuredOutputEngine:
    _schema = {
        "type": "object",
        "properties": {
            "items": {"type": "array"},
            "count": {"type": "integer"},
        },
        "required": ["items", "count"],
    }

    def test_fallback_valid_json(self):
        provider = _MockProvider(['{"items": ["a", "b"], "count": 2}'])
        engine = StructuredOutputEngine(provider)
        result = engine.generate([{"role": "user", "content": "extract"}], self._schema)
        assert result.ok
        assert result.data == {"items": ["a", "b"], "count": 2}
        assert result.attempts == 1

    def test_fallback_json_in_markdown_fence(self):
        provider = _MockProvider(['```json\n{"items": [], "count": 0}\n```'])
        engine = StructuredOutputEngine(provider)
        result = engine.generate([{"role": "user", "content": "q"}], self._schema)
        assert result.ok
        assert result.data["count"] == 0

    def test_fallback_retries_on_bad_json(self):
        provider = _MockProvider(["not json at all", '{"items": [1], "count": 1}'])
        engine = StructuredOutputEngine(provider)
        result = engine.generate([{"role": "user", "content": "q"}], self._schema)
        assert result.ok
        assert result.attempts == 2

    def test_fallback_fails_after_max_attempts(self):
        provider = _MockProvider(["bad", "also bad", "still bad"])
        engine = StructuredOutputEngine(provider)
        result = engine.generate([{"role": "user", "content": "q"}], self._schema)
        assert not result.ok
        assert result.data is None

    def test_anthropic_strategy_uses_tool(self):
        provider = _AnthropicMockProvider({"items": ["x"], "count": 1})
        engine = StructuredOutputEngine(provider)
        result = engine.generate([{"role": "user", "content": "go"}], self._schema)
        assert result.ok
        assert result.data["count"] == 1
        assert result.provider_strategy == "anthropic_tool"

    def test_missing_required_field_causes_retry(self):
        # First response missing 'count', second has both
        provider = _MockProvider(['{"items": []}', '{"items": [], "count": 0}'])
        engine = StructuredOutputEngine(provider)
        result = engine.generate([{"role": "user", "content": "q"}], self._schema)
        assert result.ok
        assert result.attempts == 2


class TestParseJson:
    def test_direct_parse(self):
        data, err = _parse_json('{"a": 1}')
        assert data == {"a": 1}
        assert err is None

    def test_markdown_fence(self):
        data, err = _parse_json('Some text\n```json\n{"a": 2}\n```\nmore text')
        assert data == {"a": 2}

    def test_embedded_object(self):
        data, err = _parse_json('The answer is: {"x": true} — end')
        assert data == {"x": True}

    def test_empty_string(self):
        data, err = _parse_json("")
        assert data is None
        assert err is not None

    def test_non_object(self):
        data, err = _parse_json("[1, 2, 3]")
        assert data is None

    def test_required_keys_pass(self):
        err = _validate_required_keys({"a": 1, "b": [1]}, {"required": ["a", "b"]})
        assert err is None

    def test_required_keys_fail(self):
        err = _validate_required_keys({"a": 1}, {"required": ["a", "b"]})
        assert err is not None
        assert "b" in err

    def test_inject_before_last_user(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "user msg"},
        ]
        result = _inject_before_last_user(messages, "SCHEMA")
        assert result[1]["role"] == "system"
        assert result[1]["content"] == "SCHEMA"
        assert result[2]["role"] == "user"


class _FakeArgSchema:
    def __init__(self, name, type_, required=True, default=None):
        self.name = name
        self.type = type_
        self.required = required
        self.default = default


class _FakeSpec:
    def __init__(self, args_schema):
        self.args_schema = args_schema


class TestToolArgValidator:
    def _validator(self, schema):
        return ToolArgValidator(), _FakeSpec(schema)

    def test_required_arg_present(self):
        v, spec = self._validator([_FakeArgSchema("query", "string")])
        result = ToolArgValidator().validate("my_tool", {"query": "hello"}, spec)
        assert result.ok
        assert not result.errors

    def test_required_arg_missing(self):
        v, spec = self._validator([_FakeArgSchema("query", "string")])
        result = ToolArgValidator().validate("my_tool", {}, spec)
        assert not result.ok
        assert any("query" in e for e in result.errors)

    def test_optional_arg_missing_ok(self):
        v, spec = self._validator([_FakeArgSchema("limit", "integer", required=False, default=10)])
        result = ToolArgValidator().validate("my_tool", {}, spec)
        assert result.ok
        assert result.coerced_args is None or result.coerced_args.get("limit") == 10

    def test_type_coercion_str_to_int(self):
        v, spec = self._validator([_FakeArgSchema("n", "integer")])
        result = ToolArgValidator().validate("my_tool", {"n": "5"}, spec)
        assert result.ok
        assert result.coerced_args is not None
        assert result.coerced_args["n"] == 5

    def test_type_coercion_str_to_bool(self):
        v, spec = self._validator([_FakeArgSchema("flag", "boolean")])
        result = ToolArgValidator().validate("my_tool", {"flag": "true"}, spec)
        assert result.ok
        assert result.coerced_args["flag"] is True

    def test_type_error_non_numeric_to_int(self):
        v, spec = self._validator([_FakeArgSchema("n", "integer")])
        result = ToolArgValidator().validate("my_tool", {"n": "abc"}, spec)
        assert not result.ok
        assert any("integer" in e for e in result.errors)

    def test_unknown_arg_warns(self):
        v, spec = self._validator([_FakeArgSchema("known", "string")])
        result = ToolArgValidator().validate("my_tool", {"known": "x", "extra": "y"}, spec)
        assert result.ok  # unknown args are warnings, not errors
        assert any("extra" in w for w in result.warnings)

    def test_repair_message_format(self):
        result = ValidationResult(ok=False, errors=["Missing 'x'"], warnings=["Unknown 'y'"])
        msg = result.repair_message
        assert "Missing 'x'" in msg
        assert "Unknown 'y'" in msg

    def test_as_tool_result_format(self):
        result = ValidationResult(ok=False, errors=["e1", "e2"])
        d = result.as_tool_result
        assert d["error"] == "argument_validation_failed"
        assert "e1" in d["details"]

    def test_no_spec_returns_ok(self):
        result = ToolArgValidator().validate("unknown_tool", {"x": 1}, spec=None)
        assert result.ok

    def test_empty_schema_returns_ok(self):
        spec = _FakeSpec(args_schema=[])
        result = ToolArgValidator().validate("tool", {"anything": "goes"}, spec=spec)
        assert result.ok


class TestCoerce:
    def test_int_passthrough(self):
        val, err = _coerce(5, "integer", "n")
        assert val == 5 and err is None

    def test_float_to_int(self):
        val, err = _coerce(3.0, "integer", "n")
        assert val == 3 and err is None

    def test_string_to_float(self):
        val, err = _coerce("3.14", "number", "f")
        assert abs(val - 3.14) < 1e-9 and err is None

    def test_bool_string_true(self):
        val, err = _coerce("yes", "boolean", "b")
        assert val is True and err is None

    def test_bool_string_false(self):
        val, err = _coerce("0", "boolean", "b")
        assert val is False and err is None

    def test_str_coerced_from_int(self):
        val, err = _coerce(42, "string", "s")
        assert val == "42" and err is None

    def test_array_json_string(self):
        val, err = _coerce('["a","b"]', "array", "arr")
        assert val == ["a", "b"] and err is None

    def test_invalid_int(self):
        val, err = _coerce("not_a_number", "integer", "n")
        assert err is not None
        assert "integer" in err


def _make_schemas(names_descs: list[tuple[str, str]]) -> list[dict[str, Any]]:
    return [
        {"type": "function", "name": n, "description": d, "parameters": {}} for n, d in names_descs
    ]


class TestSemanticToolSelector:
    _SCHEMAS = _make_schemas(
        [
            ("local_search", "search vault documents by keyword or semantic query"),
            ("get_context_pack", "retrieve context pack facts for the current session"),
            ("web_search", "search the web for recent news and information"),
            ("calendar_create", "create a calendar event for a specific date and time"),
            ("email_send", "compose and send an email message to recipients"),
            ("sql_query", "execute a SQL query on the local database"),
            ("memory_recall", "recall memories stored in long term memory"),
            ("decision_record", "record a decision with rationale and alternatives"),
            ("file_read", "read the contents of a local file"),
            ("github_commit", "create a git commit in the repository"),
        ]
    )

    def test_fast_path_under_budget(self):
        sel = SemanticToolSelector(max_tools=20)
        result = sel.select("anything", self._SCHEMAS[:5])
        assert len(result.selected) == 5
        assert result.total_available == 5

    def test_top_k_filters(self):
        sel = SemanticToolSelector(max_tools=3, pinned=set())
        result = sel.select("search for documents", self._SCHEMAS)
        assert len(result.selected) <= 3

    def test_relevant_tools_selected(self):
        sel = SemanticToolSelector(max_tools=4, pinned=set())
        result = sel.select("search the web for AI news", self._SCHEMAS)
        names = [_tool_name(s) for s in result.selected]
        # web_search should score highly for this query
        assert "web_search" in names or "local_search" in names

    def test_pinned_always_included(self):
        sel = SemanticToolSelector(max_tools=3, pinned={"calendar_create"})
        result = sel.select("some unrelated query xyz123", self._SCHEMAS)
        names = [_tool_name(s) for s in result.selected]
        assert "calendar_create" in names

    def test_web_mode_pins_web_search(self):
        sel = SemanticToolSelector(max_tools=3, pinned=set())
        result = sel.select("query", self._SCHEMAS, web_mode="on")
        names = [_tool_name(s) for s in result.selected]
        assert "web_search" in names

    def test_scores_populated(self):
        sel = SemanticToolSelector(max_tools=5, pinned=set())
        result = sel.select("sql database query", self._SCHEMAS)
        assert len(result.scores) > 0
        assert "sql_query" in result.scores

    def test_explain(self):
        sel = SemanticToolSelector(max_tools=5, pinned=set())
        pairs = sel.explain("database query", self._SCHEMAS, top_n=3)
        assert len(pairs) == 3
        # Each pair is (name, score)
        assert all(isinstance(s, float) for _, s in pairs)

    def test_empty_schemas(self):
        sel = SemanticToolSelector(max_tools=5)
        result = sel.select("anything", [])
        assert result.selected == []

    def test_total_available_set(self):
        sel = SemanticToolSelector(max_tools=3, pinned=set())
        result = sel.select("q", self._SCHEMAS)
        assert result.total_available == len(self._SCHEMAS)


class TestTokenize:
    def test_lowercase_and_split(self):
        tokens = _tokenize("Search Vault Documents")
        assert "search" in tokens
        assert "vault" in tokens
        assert "documents" in tokens

    def test_snake_case_split(self):
        tokens = _tokenize("get_context_pack")
        assert "context" in tokens
        assert "pack" in tokens

    def test_stop_words_removed(self):
        tokens = _tokenize("the quick brown fox")
        assert "the" not in tokens

    def test_empty_string(self):
        assert _tokenize("") == []
