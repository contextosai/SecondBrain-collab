"""DuckDB-backed analytics tools for local datasets."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from brain.kernel.tools.platform_catalog import PLATFORM_TOOL_DEFINITIONS
from brain.query_runtime import execute_duckdb_query

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def register_analytics_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    run_query_definition = next(
        definition for definition in PLATFORM_TOOL_DEFINITIONS if definition.name == "run_query"
    )
    registry.tools["duckdb_query"] = ToolSpec(
        name="duckdb_query",
        description="Compatibility alias for run_query over local CSV/Parquet/SQLite DuckDB sources.",  # noqa: E501
        parameters=run_query_definition.parameters,
        fn=lambda args: _duckdb_query(args),
        kernel_tool_id=run_query_definition.kernel_tool_id,
        metadata={"alias_for": "run_query", "tool_family": "platform_compat"},
    )


def _duckdb_query(arguments: dict[str, Any]) -> dict[str, Any]:
    return execute_duckdb_query(arguments)
