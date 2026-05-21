"""TravelAgent — kernel-native travel assistant wrapper.

Uses kernel RunContext and MemoryBundle at entry. Delegates to TravelPocketAssistant
with kernel_context (trace_id, run_id) for decision record lineage.

Supports three execution modes:
- run_query: fast single-intent answers
- run_cognitive: multi-agent Think→Plan→Act→Reflect
- run_antahkarana: Antahkarana runtime responsibility loop
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.kernel import MemoryBundle, RunBudget, RunContext, SafetyMode
from brain.travel.assistant import TravelPocketAssistant

AGENT_NAME = "travel"
AGENT_VERSION = "1.1.0"


class TravelAgent:
    """Kernel-native travel agent. Creates RunContext and MemoryBundle at entry."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        event_log: Any = None,
        web_search_client: Any = None,
    ) -> None:
        self._db_path = resolve_db_path(Path(db_path), StateDatabase.TRAVEL)
        self._event_log = event_log
        self._web_search_client = web_search_client
        self._assistant = TravelPocketAssistant(
            self._db_path,
            event_log=event_log,
            web_search_client=web_search_client,
        )

    def run_query(
        self,
        *,
        query: str,
        origin: str = "",
        destination: str = "",
        date_start: str = "",
        date_end: str = "",
        budget_amount: float = 0.0,
        min_hotel_stars: int = 0,
        max_results: int = 5,
        session_id: str = "",
    ) -> dict[str, Any]:
        """Run a travel query with kernel RunContext and MemoryBundle."""
        ctx = RunContext.create(
            agent_name=AGENT_NAME,
            intent="travel-query",
            user_sid="",
            session_id=session_id or "travel",
            safety_mode=SafetyMode.NORMAL,
            budget=RunBudget(max_tool_calls=50),
        )
        _ = MemoryBundle.create(
            trace_id=ctx.trace_id,
            session_id=ctx.session_id,
            event_log=getattr(self._assistant, "_event_log", None),
        )
        kernel_context = {
            "run_id": ctx.run_id,
            "trace_id": ctx.trace_id,
            "session_id": ctx.session_id or "",
        }
        result = self._assistant.answer_query(
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget_amount,
            min_hotel_stars=min_hotel_stars,
            max_results=max_results,
            kernel_context=kernel_context,
        )
        result["_kernel"] = {"trace_id": ctx.trace_id, "run_id": ctx.run_id}
        return result

    def run_cognitive(
        self,
        *,
        query: str,
        origin: str = "",
        destination: str = "",
        date_start: str = "",
        date_end: str = "",
        budget_amount: float = 0.0,
        min_hotel_stars: int = 0,
        max_results: int = 5,
        session_id: str = "",
        include_runtime_diagnostics: bool = False,
        cognitive_deadline_s: float | None = None,
    ) -> dict[str, Any]:
        """Run cognitive travel planning with kernel RunContext and MemoryBundle."""
        ctx = RunContext.create(
            agent_name=AGENT_NAME,
            intent="travel-cognitive",
            user_sid="",
            session_id=session_id or "travel",
            safety_mode=SafetyMode.NORMAL,
            budget=RunBudget(max_tool_calls=100),
        )
        _ = MemoryBundle.create(
            trace_id=ctx.trace_id,
            session_id=ctx.session_id,
            event_log=getattr(self._assistant, "_event_log", None),
        )
        kernel_context = {
            "run_id": ctx.run_id,
            "trace_id": ctx.trace_id,
            "session_id": ctx.session_id or "",
        }
        result = self._assistant.answer_cognitive(
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget_amount,
            min_hotel_stars=min_hotel_stars,
            max_results=max_results,
            session_id=session_id or ctx.session_id or "",
            include_runtime_diagnostics=include_runtime_diagnostics,
            cognitive_deadline_s=cognitive_deadline_s,
            kernel_context=kernel_context,
        )
        result["_kernel"] = {"trace_id": ctx.trace_id, "run_id": ctx.run_id}
        return result

    def run_antahkarana(
        self,
        *,
        query: str,
        origin: str = "",
        destination: str = "",
        date_start: str = "",
        date_end: str = "",
        budget_amount: float = 0.0,
        min_hotel_stars: int = 0,
        max_results: int = 5,
        session_id: str = "",
        provider_name: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Run travel query through the Antahkarana runtime responsibility loop.

        Flow:  Prana -> Indriya -> Dharana/Dhyana -> Manas ->
               Ahamkara/Sankalpa -> Buddhi -> Viveka -> Travel Execution ->
               Karma -> Chitta -> Witness/Sakshi

        This mode adds cognitive depth: salience scoring, identity-aware
        reasoning, goal alignment, policy gating, action-outcome learning,
        memory consolidation, and witness-style audit reflection.
        """
        ctx = RunContext.create(
            agent_name=AGENT_NAME,
            intent="travel-antahkarana",
            user_sid="",
            session_id=session_id or "travel",
            safety_mode=SafetyMode.NORMAL,
            budget=RunBudget(max_tool_calls=100),
        )
        _ = MemoryBundle.create(
            trace_id=ctx.trace_id,
            session_id=ctx.session_id,
            event_log=self._event_log,
        )

        from brain.travel.antahkarana_bridge import AntahkaranaTravelBridge

        bridge = AntahkaranaTravelBridge(
            self._db_path,
            event_log=self._event_log,
            web_search_client=self._web_search_client,
        )
        atk_result = bridge.process(
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget_amount,
            min_hotel_stars=min_hotel_stars,
            max_results=max_results,
            session_id=session_id or ctx.session_id or "",
            provider_name=provider_name,
            model=model,
        )

        result = atk_result.to_dict()
        result["_kernel"] = {"trace_id": ctx.trace_id, "run_id": ctx.run_id}
        return result
