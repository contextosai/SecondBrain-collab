"""Thin adapter to wrap any agent response into a TurnReport.

Agents that don't yet produce 4-C data get a minimal TurnReport with only
``final_answer`` (and optionally tool_trace / decisions) populated.
The renderer skips None sections automatically.
"""

from __future__ import annotations

from typing import Any

from brain.travel.turn_report import (
    CompositionBlock,
    ConsiderationBlock,
    ToolCallTrace,
    TurnReport,
)


def wrap_agent_response(
    text: str,
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    decisions: list[dict[str, Any]] | None = None,
    run_id: str = "",
) -> TurnReport:
    """Minimal TurnReport wrapper for agents that don't have 4-C layers yet."""
    comp: CompositionBlock | None = None
    if tool_calls:
        comp = CompositionBlock(
            tool_trace=[
                ToolCallTrace(
                    tool=t["tool"],
                    input=t.get("input", {}),
                    ok=t.get("ok", True),
                )
                for t in tool_calls
            ]
        )

    consid: ConsiderationBlock | None = None
    if decisions:
        consid = ConsiderationBlock(decisions=decisions)

    return TurnReport(
        final_answer=text,
        composition=comp,
        consideration=consid,
        meta={"run_id": run_id},
    )
