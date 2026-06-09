"""strict_tool_use opt-in survives FunctionTool → provider serialization."""

from __future__ import annotations

from brain.kernel.anthropic_adapter import function_tools_to_provider_schema
from brain.kernel.tool import tool


def test_strict_flag_defaults_off_and_is_omitted_from_wire():
    @tool
    def plain(x: int) -> int:
        """Echo x.

        Args:
            x: A number.
        """
        return x

    assert plain.strict_tool_use is False
    wire = function_tools_to_provider_schema([plain])[0]
    assert "strict" not in wire


def test_strict_flag_propagates_to_provider_schema():
    @tool(strict_tool_use=True)
    def constrained(x: int) -> int:
        """Echo x.

        Args:
            x: A number.
        """
        return x

    assert constrained.strict_tool_use is True
    wire = function_tools_to_provider_schema([constrained])[0]
    assert wire["strict"] is True
    # The params schema is already strict-shaped by the function_schema pipeline.
    assert wire["parameters"].get("additionalProperties") is False
