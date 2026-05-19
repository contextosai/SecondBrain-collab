"""Tests for the AgentOutputSchema wrapper."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from brain.kernel.output_schema import (
    WRAPPER_KEY,
    AgentOutputSchema,
    AgentOutputSchemaBase,
    OutputValidationError,
)


# ---------------------------------------------------------------------------
# Plain text
# ---------------------------------------------------------------------------


def test_str_output_is_plain_text():
    s = AgentOutputSchema(str)
    assert s.is_plain_text() is True
    assert s.name() == "str"
    assert s.validate_json("hello world") == "hello world"


def test_none_output_is_plain_text():
    s = AgentOutputSchema(None)
    assert s.is_plain_text() is True
    assert s.validate_json("anything") == "anything"


def test_plain_text_json_schema_raises():
    with pytest.raises(OutputValidationError, match="no JSON schema"):
        AgentOutputSchema(str).json_schema()


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class Answer(BaseModel):
    text: str
    confidence: float


def test_pydantic_output_is_not_wrapped():
    s = AgentOutputSchema(Answer)
    assert s.is_plain_text() is False
    assert s.is_wrapped is False
    schema = s.json_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"text", "confidence"}


def test_pydantic_validate_json_returns_instance():
    s = AgentOutputSchema(Answer)
    parsed = s.validate_json('{"text": "hi", "confidence": 0.9}')
    assert isinstance(parsed, Answer)
    assert parsed.text == "hi"
    assert parsed.confidence == 0.9


def test_pydantic_validate_rejects_malformed_json():
    s = AgentOutputSchema(Answer)
    with pytest.raises(OutputValidationError):
        s.validate_json('{"text": "hi"}')  # missing required field


# ---------------------------------------------------------------------------
# Wrapped primitives
# ---------------------------------------------------------------------------


def test_int_output_is_wrapped():
    s = AgentOutputSchema(int)
    assert s.is_wrapped is True
    assert WRAPPER_KEY in s.json_schema()["properties"]
    assert s.validate_json('{"response": 42}') == 42


def test_list_output_is_wrapped():
    s = AgentOutputSchema(list[str])
    assert s.is_wrapped is True
    assert s.validate_json('{"response": ["a", "b"]}') == ["a", "b"]


def test_wrapped_missing_key_rejected():
    s = AgentOutputSchema(int)
    # Pydantic raises "Field required" for the missing wrapper key;
    # either message is fine as long as it surfaces as OutputValidationError.
    with pytest.raises(OutputValidationError):
        s.validate_json('{"value": 42}')


# ---------------------------------------------------------------------------
# Strict mode toggle
# ---------------------------------------------------------------------------


def test_strict_mode_default_on():
    s = AgentOutputSchema(Answer)
    assert s.is_strict_json_schema() is True


def test_strict_mode_can_be_disabled():
    s = AgentOutputSchema(Answer, strict_json_schema=False)
    assert s.is_strict_json_schema() is False


# ---------------------------------------------------------------------------
# Base class contract
# ---------------------------------------------------------------------------


def test_is_subclass_of_base():
    assert issubclass(AgentOutputSchema, AgentOutputSchemaBase)


def test_name_for_generic_type():
    s = AgentOutputSchema(list[str])
    name = s.name()
    assert "list" in name and "str" in name
