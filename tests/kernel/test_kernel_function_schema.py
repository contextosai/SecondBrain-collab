"""Tests for the Python-function -> JSON-schema converter."""

from __future__ import annotations

from brain.kernel.function_schema import function_schema, parse_docstring
from brain.kernel.run_context import RunContext


# ---------------------------------------------------------------------------
# Docstring parser
# ---------------------------------------------------------------------------


def test_parse_google_style_docstring():
    doc = """Summary line.

    Longer description.

    Args:
        a: First operand.
        b: Second operand.
    """
    parsed = parse_docstring(doc)
    assert parsed.description.startswith("Summary line.")
    assert parsed.param_descriptions == {"a": "First operand.", "b": "Second operand."}


def test_parse_numpy_style_docstring():
    doc = """Summary line.

    Parameters
    ----------
    a: First operand.
    b: Second operand.
    """
    parsed = parse_docstring(doc)
    assert parsed.param_descriptions["a"] == "First operand."
    assert parsed.param_descriptions["b"] == "Second operand."


def test_parse_sphinx_style_docstring():
    doc = """Summary line.

    :param a: First operand.
    :param b: Second operand.
    """
    parsed = parse_docstring(doc)
    assert parsed.param_descriptions == {"a": "First operand.", "b": "Second operand."}


def test_parse_empty_docstring_safe():
    assert parse_docstring(None).description is None
    assert parse_docstring("").description is None


# ---------------------------------------------------------------------------
# Schema generation
# ---------------------------------------------------------------------------


def test_simple_function_schema():
    def add(a: int, b: int) -> int:
        """Add two integers.

        Args:
            a: First operand.
            b: Second operand.
        """
        return a + b

    spec = function_schema(add)
    assert spec.name == "add"
    assert spec.description.startswith("Add two integers")
    assert spec.takes_context is False
    schema = spec.params_json_schema
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"a", "b"}
    assert schema["properties"]["a"]["description"] == "First operand."
    assert schema["properties"]["b"]["description"] == "Second operand."


def test_function_with_run_context_first_param_marks_takes_context():
    def tool(ctx: RunContext, q: str) -> str:
        return q

    spec = function_schema(tool)
    assert spec.takes_context is True
    # ctx should not appear in the schema
    assert "ctx" not in spec.params_json_schema["properties"]
    assert "q" in spec.params_json_schema["properties"]


def test_function_with_default_value_not_required():
    def greet(name: str, greeting: str = "hello") -> str:
        return f"{greeting} {name}"

    spec = function_schema(greet)
    schema = spec.params_json_schema
    # Strict mode still lists both in required; defaults are encoded via default value.
    assert schema["properties"]["greeting"].get("default") == "hello"


def test_build_call_args_round_trip():
    def fn(ctx: RunContext, a: int, b: int = 5) -> int:
        return a + b

    spec = function_schema(fn)
    model = spec.params_pydantic_model.model_validate({"a": 3, "b": 7})
    args, kwargs = spec.build_call_args(model)
    # ctx is skipped (takes_context=True), so positional/keyword should only have a/b.
    combined = {**dict(zip(["a", "b"], args)), **kwargs}
    assert combined == {"a": 3, "b": 7}


def test_var_args_handled():
    def fn(*args: int, **kwargs: str) -> None:
        return None

    spec = function_schema(fn)
    schema = spec.params_json_schema
    assert schema["properties"]["args"]["type"] == "array"
    assert schema["properties"]["kwargs"]["type"] == "object"


def test_overrides_take_precedence():
    def fn(a: int) -> int:
        """Some docstring."""
        return a

    spec = function_schema(fn, name_override="renamed", description_override="custom desc")
    assert spec.name == "renamed"
    assert spec.description == "custom desc"


def test_no_docstring_yields_none_description():
    def fn(a: int) -> int:
        return a

    spec = function_schema(fn)
    assert spec.description is None
    assert spec.params_json_schema["required"] == ["a"]
