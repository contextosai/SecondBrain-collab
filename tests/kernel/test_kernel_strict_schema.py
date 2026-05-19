"""Tests for the strict JSON-schema normaliser."""

from __future__ import annotations

import pytest

from brain.kernel.strict_schema import StrictSchemaError, ensure_strict_json_schema, resolve_ref


def test_empty_schema_returns_canonical_empty_object():
    result = ensure_strict_json_schema({})
    assert result == {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    }


def test_object_schema_gets_additional_properties_false():
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    result = ensure_strict_json_schema(schema)
    assert result["additionalProperties"] is False
    assert result["required"] == ["a"]


def test_required_array_rebuilt_from_properties():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}, "b": {"type": "integer"}},
        "required": ["a"],  # incomplete — should be replaced
    }
    result = ensure_strict_json_schema(schema)
    assert set(result["required"]) == {"a", "b"}


def test_explicit_additional_properties_true_rejected():
    schema = {"type": "object", "additionalProperties": True, "properties": {}}
    with pytest.raises(StrictSchemaError):
        ensure_strict_json_schema(schema)


def test_one_of_converted_to_any_of():
    schema = {
        "type": "object",
        "properties": {"value": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
    }
    result = ensure_strict_json_schema(schema)
    value = result["properties"]["value"]
    assert "oneOf" not in value
    assert {"type": "string"} in value["anyOf"]
    assert {"type": "integer"} in value["anyOf"]


def test_single_entry_all_of_inlined():
    schema = {
        "type": "object",
        "properties": {"x": {"allOf": [{"type": "string"}]}},
    }
    result = ensure_strict_json_schema(schema)
    x = result["properties"]["x"]
    assert "allOf" not in x
    assert x["type"] == "string"


def test_nested_items_walked():
    schema = {
        "type": "object",
        "properties": {
            "tags": {
                "type": "array",
                "items": {"type": "object", "properties": {"name": {"type": "string"}}},
            }
        },
    }
    result = ensure_strict_json_schema(schema)
    inner = result["properties"]["tags"]["items"]
    assert inner["additionalProperties"] is False
    assert inner["required"] == ["name"]


def test_ref_inlined_when_combined_with_peers():
    schema = {
        "type": "object",
        "properties": {
            "user": {"$ref": "#/$defs/User", "description": "the user"},
        },
        "$defs": {
            "User": {
                "type": "object",
                "properties": {"id": {"type": "string"}},
            }
        },
    }
    result = ensure_strict_json_schema(schema)
    user = result["properties"]["user"]
    assert "$ref" not in user
    assert user["description"] == "the user"
    assert user["type"] == "object"
    assert user["additionalProperties"] is False
    assert user["required"] == ["id"]


def test_default_null_stripped():
    schema = {"type": "object", "properties": {"x": {"type": "string", "default": None}}}
    result = ensure_strict_json_schema(schema)
    assert "default" not in result["properties"]["x"]


def test_input_not_mutated():
    original = {"type": "object", "properties": {"a": {"type": "string"}}}
    snapshot = dict(original)
    ensure_strict_json_schema(original)
    assert original == snapshot


def test_resolve_ref_rejects_external_refs():
    with pytest.raises(StrictSchemaError):
        resolve_ref(root={}, ref="https://example.com/schema.json")
