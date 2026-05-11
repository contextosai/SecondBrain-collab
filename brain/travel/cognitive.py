"""Cognitive Travel Coordinator — Think → Plan → Act → Reflect loop.

Implements a multi-agent cognitive architecture where the coordinator
decomposes user travel requests into sub-tasks, dispatches them to
specialized sub-agents (concurrently where possible), and iterates
until a high-confidence answer is produced.

Integration points with SecondBrain:
- ``brain.agent.lanes.LaneManager`` for concurrent sub-agent execution.
- ``brain.agent.thinking.ThinkingManager`` for reflection prompts.
- ``brain.state.EventLog`` for audit trail.
- ``brain.obs.span`` / ``brain.obs.GLOBAL_METRICS`` for observability.
- ``brain.memory.MemoryRetriever`` for cross-session preference recall.
- ``brain.memory.MemoryExtractor`` for learning from travel interactions.
"""

from __future__ import annotations

import copy
import dataclasses as _dataclasses
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.agent.lanes import LaneConfig, LaneManager, LanePriority
from brain.agent.thinking import ThinkingConfig, ThinkingManager, ThinkLevel
from brain.obs.metrics import GLOBAL_METRICS
from brain.obs.tracing import span
from brain.travel.agents import (
    TRAVEL_SUB_AGENTS,
    SubAgentContext,
    SubAgentOutput,
    TravelSubAgent,
)

logger = logging.getLogger(__name__)

# ── Configuration ────────────────────────────────────────────────────

MAX_COGNITIVE_ITERATIONS = 3
MIN_CONFIDENCE_THRESHOLD = 0.6
CONCURRENT_LANE_NAME = "travel_agents"
_NON_RECOVERABLE_INFRA_GAPS = frozenset(
    {
        "flights_mcp_unavailable_or_empty",
        "hotels_mcp_unavailable_or_empty",
        "web_search_unavailable",
        "using_mock_data",
    }
)

# ── Typed lanes (Claude Code pattern: specialized executor per subagent type) ─

_TRAVEL_LANES: dict[str, LaneConfig] = {
    "research": LaneConfig(
        name="research", max_concurrent=6, timeout_s=60, priority=LanePriority.HIGH
    ),
    "synthesis": LaneConfig(
        name="synthesis", max_concurrent=4, timeout_s=180, priority=LanePriority.NORMAL
    ),
    "fast": LaneConfig(name="fast", max_concurrent=8, timeout_s=30, priority=LanePriority.HIGH),
    "background": LaneConfig(
        name="background", max_concurrent=2, timeout_s=300, priority=LanePriority.LOW
    ),
}

# Maps each agent name to its typed lane; unknown agents fall back to "synthesis".
AGENT_LANE_MAP: dict[str, str] = {
    # IO-bound MCP clients → research (high concurrency, short timeout)
    "flight_researcher": "research",
    "hotel_researcher": "research",
    "route_researcher": "research",
    "destination_discoverer": "research",
    "web_verifier": "research",
    # LLM-heavy reasoning → synthesis
    "plan_combiner": "synthesis",
    "synthesizer": "synthesis",
    "itinerary_designer": "synthesis",
    "policy_advisor": "synthesis",
    "disruption_recovery": "synthesis",
    # Quick classification / arithmetic → fast
    "intent_analyzer": "fast",
    "budget_optimizer": "fast",
    # Lower-priority enrichment → background
    "risk_assessor": "background",
}


# ── Memory helpers ───────────────────────────────────────────────────

_AIRLINE_CANON: dict[str, str] = {
    "indigo": "IndiGo",
    "air india express": "Air India Express",
    "air india": "Air India",
    "spicejet": "SpiceJet",
    "akasa": "Akasa Air",
    "vistara": "Vistara",
    "emirates": "Emirates",
    "qatar": "Qatar Airways",
}


def _memory_to_travel_prefs(recalled: list[str]) -> dict[str, Any]:
    """Parse recalled memory strings into structured travel preference signals.

    Returns a partial preferences dict that the coordinator merges into
    SubAgentContext.preferences *before* sub-agents run, so every agent
    benefits automatically through the preferences dict they already check.
    Only keys that are unambiguously signalled in memory are returned.
    """
    if not recalled:
        return {}
    text = " ".join(recalled).lower()
    prefs: dict[str, Any] = {}

    # Preferred airline — check longest keys first (air india express > air india)
    for key in sorted(_AIRLINE_CANON, key=len, reverse=True):
        if any(
            p in text
            for p in (
                f"prefer {key}",
                f"always fly {key}",
                f"{key} is my preferred",
                f"prefer to fly {key}",
                f"fly {key} always",
            )
        ):
            prefs["preferred_airline"] = _AIRLINE_CANON[key]
            break

    # Cabin/seat class
    if any(
        p in text
        for p in ("business class", "prefer business", "always fly business", "fly business")
    ):
        prefs.setdefault("seat_class", "business")
    elif any(p in text for p in ("premium economy", "prefer premium economy")):
        prefs.setdefault("seat_class", "premium_economy")

    # Hotel star rating
    if any(p in text for p in ("5-star", "five-star", "five star", "5 star", "luxury hotel")):
        prefs.setdefault("min_hotel_stars", 5)
    elif any(p in text for p in ("4-star", "four-star", "four star", "4 star")):
        prefs.setdefault("min_hotel_stars", 4)
    elif any(p in text for p in ("3-star", "three-star", "three star", "3 star")):
        prefs.setdefault("min_hotel_stars", 3)

    # Flight comfort preferences
    if any(
        p in text for p in ("direct flight", "nonstop", "non-stop", "no layover", "no stopover")
    ):
        prefs.setdefault("direct_flights_only", True)
    if any(
        p in text
        for p in (
            "refundable ticket",
            "flexible ticket",
            "prefer refundable",
            "always book refundable",
        )
    ):
        prefs.setdefault("refundable_only", True)

    return prefs


def _write_travel_working_memory(
    store: Any,
    *,
    session_id: str,
    trace_id: str,
    origin: str,
    destination: str,
    date_start: str,
    date_end: str,
    budget: float,
    preferences: dict[str, Any],
) -> None:
    """Write key travel slots into working memory for this session.

    Stored as ``entity`` / ``fact`` items so the retriever surfaces them on
    follow-up turns within the same session (e.g. 'optimize for comfort and
    choose' can see the plan already produced this session).
    """
    try:
        from brain.memory.models import WorkingMemoryItem

        travel_slots = [
            ("entity", "travel_origin", origin or ""),
            ("entity", "travel_destination", destination or ""),
            ("fact", "travel_date_start", date_start or ""),
            ("fact", "travel_date_end", date_end or ""),
            ("fact", "travel_budget", f"INR {budget:,.0f}" if budget else ""),
        ]
        for mem_type, key, content in travel_slots:
            if not content:
                continue
            store.wm_upsert(
                WorkingMemoryItem(
                    session_id=session_id,
                    memory_type=mem_type,
                    key=key,
                    content=content,
                    confidence=0.95,
                    metadata={"source": "travel_cognitive", "trace_id": trace_id},
                )
            )

        # Store explicit preference signals from this query
        pref_map = {
            "preferred_airline": ("preference_signal", "travel_preferred_airline"),
            "seat_class": ("preference_signal", "travel_seat_class"),
            "min_hotel_stars": ("preference_signal", "travel_min_hotel_stars"),
            "direct_flights_only": ("preference_signal", "travel_direct_flights"),
            "refundable_only": ("preference_signal", "travel_refundable"),
        }
        for pref_key, (mem_type, wm_key) in pref_map.items():
            val = preferences.get(pref_key)
            if val is not None:
                store.wm_upsert(
                    WorkingMemoryItem(
                        session_id=session_id,
                        memory_type=mem_type,
                        key=wm_key,
                        content=str(val),
                        confidence=0.8,
                        metadata={"source": "travel_cognitive", "trace_id": trace_id},
                    )
                )
    except Exception as exc:
        logger.debug("travel.cognitive: working memory write failed (non-fatal): %s", exc)


def _build_rich_extraction_text(
    *,
    summary: str,
    top_rec: dict[str, Any],
    destination: str,
    budget: float,
) -> str:
    """Build a fact-rich assistant message for memory extraction.

    The extractor's rule patterns and LLM extraction both work better when
    the assistant message explicitly names entities (airline, hotel, city).
    """
    lines = [summary]
    if top_rec and "flight" in top_rec:
        fl = top_rec.get("flight", {})
        ht = top_rec.get("hotel", {})
        total = float(top_rec.get("total_cost", 0))
        lines.append(
            f"Top recommendation: {fl.get('airline', '')} "
            f"({fl.get('seat_class', 'economy')} class) to {destination} "
            f"with {ht.get('name', '')} hotel ({ht.get('stars', 0)}-star). "
            f"Total cost: INR {total:,.0f}."
        )
        if budget > 0:
            utilization = (total / budget * 100) if budget else 0
            lines.append(f"Budget utilization: {utilization:.0f}% of INR {budget:,.0f}.")
    return " ".join(lines)


# ── Data Models ──────────────────────────────────────────────────────


@dataclass
class CognitivePhase:
    """Record of a single cognitive phase execution."""

    phase: str  # think | plan | act | reflect | synthesize
    duration_ms: int = 0
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"phase": self.phase, "duration_ms": self.duration_ms, "data": self.data}


@dataclass
class CognitiveTrace:
    """Full audit trace of the cognitive loop."""

    trace_id: str
    query: str
    iterations: int = 0
    phases: list[CognitivePhase] = field(default_factory=list)
    sub_agent_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    final_confidence: float = 0.0
    total_duration_ms: int = 0
    memory_items_recalled: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "query": self.query,
            "iterations": self.iterations,
            "phases": [p.to_dict() for p in self.phases],
            "sub_agent_results": {k: v for k, v in self.sub_agent_results.items()},
            "final_confidence": self.final_confidence,
            "total_duration_ms": self.total_duration_ms,
            "memory_items_recalled": self.memory_items_recalled,
        }


@dataclass
class CognitiveResult:
    """Final result from the cognitive coordinator."""

    intent: str
    summary: str
    recommendations: list[dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.0
    assumptions: list[str] = field(default_factory=list)
    follow_up_questions: list[str] = field(default_factory=list)
    applied_preferences: dict[str, Any] = field(default_factory=dict)
    cognitive_trace: CognitiveTrace | None = None
    sub_agent_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "summary": self.summary,
            "recommendations": self.recommendations,
            "confidence": self.confidence,
            "assumptions": self.assumptions,
            "follow_up_questions": self.follow_up_questions,
            "applied_preferences": self.applied_preferences,
            "cognitive_trace": self.cognitive_trace.to_dict() if self.cognitive_trace else None,
            "sub_agent_outputs": self.sub_agent_outputs,
        }


# ── Execution Plan Models ────────────────────────────────────────────


@dataclass
class SubAgentTask:
    """A task to dispatch to a sub-agent."""

    agent_name: str
    depends_on: list[str] = field(default_factory=list)
    priority: int = 1  # higher = earlier in sequence
    metadata: dict[str, Any] = field(default_factory=dict)
    lane: str = ""  # explicit lane override; empty = use AGENT_LANE_MAP


@dataclass
class ExecutionPlan:
    """Ordered plan of sub-agent tasks with dependency tracking."""

    plan_id: str
    intent: str
    waves: list[list[SubAgentTask]] = field(default_factory=list)
    rationale: str = ""
    all_intents: list[str] = field(default_factory=list)
    complexity: str = "simple"

    def all_agent_names(self) -> list[str]:
        return [task.agent_name for wave in self.waves for task in wave]


# ── Cognitive Coordinator ────────────────────────────────────────────


class CognitiveTravelCoordinator:
    """Multi-agent cognitive coordinator implementing Think → Plan → Act → Reflect.

    This is the core intelligence layer that transforms a travel request
    into a high-confidence, multi-perspective response by orchestrating
    specialized sub-agents.

    Usage::

        coordinator = CognitiveTravelCoordinator()
        result = coordinator.process(
            query="plan a 5-day beach trip from Delhi under 60000",
            origin="DEL",
            destination="Goa",
            date_start="2026-12-20",
            date_end="2026-12-25",
            budget=60000.0,
        )
    """

    def __init__(
        self,
        *,
        sub_agents: dict[str, TravelSubAgent] | None = None,
        lane_manager: LaneManager | None = None,
        think_level: ThinkLevel = ThinkLevel.MEDIUM,
        max_iterations: int = MAX_COGNITIVE_ITERATIONS,
        confidence_threshold: float = MIN_CONFIDENCE_THRESHOLD,
        event_log: Any | None = None,
        db_path: Path | None = None,
        web_search_client: Any | None = None,
        message_bus: Any | None = None,
        provider_name: str | None = None,
        model: str | None = None,
    ):
        agents = sub_agents or dict(TRAVEL_SUB_AGENTS)
        # Inject web search client into the web_verifier agent
        if web_search_client is not None and "web_verifier" in agents:
            from brain.travel.agents import WebVerificationAgent

            agents["web_verifier"] = WebVerificationAgent(web_search_client=web_search_client)
        # Inject LLM provider into the synthesizer agent if available
        if db_path is not None and "synthesizer" in agents:
            try:
                from brain.config import get_settings
                from brain.providers import make_provider
                from brain.travel.agents import SynthesisAgent

                settings = get_settings()
                resolved_provider = provider_name or (
                    settings.resilience.providers[0] if settings.resilience.providers else "openai"
                )
                llm = make_provider(resolved_provider, model=model)
                agents["synthesizer"] = SynthesisAgent(llm=llm)
            except Exception as exc:
                logger.debug(
                    "travel.cognitive: LLM synthesizer injection failed, using template: %s", exc
                )
        self._llm_provider = getattr(agents.get("synthesizer"), "llm", None)
        self._agents = agents
        self._lane_manager = lane_manager or LaneManager(_TRAVEL_LANES)
        self._thinking = ThinkingManager(
            ThinkingConfig(
                level=think_level,
                reflect_every=1,
                reflect_on_tool_error=True,
            )
        )
        self._max_iterations = max_iterations
        self._confidence_threshold = confidence_threshold
        self._event_log = event_log
        self._db_path = db_path

        # Inter-agent message bus — optional; falls back to prior_results snapshot
        if message_bus is not None:
            self._message_bus = message_bus
        else:
            from brain.travel.message_bus import AgentMessageBus

            self._message_bus = AgentMessageBus()

        # Memory integration — optional, gracefully degrades
        self._memory_retriever = None
        self._memory_extractor = None
        if db_path is not None:
            try:
                from brain.config import get_settings
                from brain.memory.extractor import MemoryExtractor
                from brain.memory.policy import MemoryPolicy
                from brain.memory.retriever import MemoryRetriever
                from brain.memory.store import MemoryStore

                settings = get_settings()
                if not settings.memory.enabled:
                    raise RuntimeError("memory disabled by configuration")
                store = MemoryStore(db_path)
                policy = MemoryPolicy(settings.memory)
                self._memory_retriever = MemoryRetriever(
                    store,
                    policy=policy,
                    token_budget=settings.memory.token_budget,
                    topk_semantic=settings.memory.retrieval.topk_semantic,
                    topk_fts=settings.memory.retrieval.topk_fts,
                )
                self._memory_extractor = MemoryExtractor(store)
            except Exception as exc:
                logger.warning(
                    "travel.cognitive: memory subsystem unavailable, continuing without it: %s", exc
                )

    def process(
        self,
        *,
        query: str,
        origin: str = "",
        destination: str = "",
        date_start: str = "",
        date_end: str = "",
        budget: float = 0.0,
        min_stars: int = 0,
        max_results: int = 5,
        preferences: dict[str, Any] | None = None,
        constraints: dict[str, Any] | None = None,
        memory_context: list[str] | None = None,
        session_id: str | None = None,
        deadline_s: float = 60.0,
    ) -> CognitiveResult:
        """Run the full cognitive loop and return a multi-agent result.

        Args:
            deadline_s: Hard wall-clock time limit for the entire call (default 60 s).
                        When exceeded the best result accumulated so far is returned.
        """
        GLOBAL_METRICS.incr("travel.cognitive.process")
        loop_start = time.perf_counter()
        trace_id = f"cog_{uuid.uuid4().hex[:12]}"
        trace = CognitiveTrace(
            trace_id=trace_id,
            query=query,
        )

        # ── Memory recall: enrich context with past travel preferences ──
        recalled_memory: list[str] = list(memory_context or [])
        if self._memory_retriever is not None:
            try:
                mem_ctx = self._memory_retriever.retrieve_for_context(
                    query,
                    session_id=session_id or "travel_cognitive",
                    top_k=8,
                )
                for item in mem_ctx.items:
                    content = getattr(item, "content", "")
                    if content:
                        recalled_memory.append(str(content))
                trace.memory_items_recalled = len(recalled_memory)
            except Exception as exc:
                logger.debug("travel.cognitive: memory recall failed (non-fatal): %s", exc)

        # Parse recalled memories into structured travel preferences and merge.
        # Explicit caller preferences take precedence; memory fills in missing keys.
        memory_prefs = _memory_to_travel_prefs(recalled_memory)
        merged_preferences: dict[str, Any] = dict(memory_prefs)
        merged_preferences.update(preferences or {})

        # Also pull working memory preference signals for this session
        if self._memory_extractor is not None and session_id:
            try:
                wm_items = self._memory_extractor.store.wm_list(session_id)
                for wm in wm_items:
                    if wm.memory_type == "preference_signal":
                        k = wm.key.replace("travel_", "")
                        if k == "min_hotel_stars":
                            merged_preferences.setdefault(k, int(wm.content))
                        elif k in ("direct_flights", "refundable"):
                            pref_key = (
                                "direct_flights_only"
                                if k == "direct_flights"
                                else "refundable_only"
                            )
                            merged_preferences.setdefault(pref_key, wm.content.lower() == "true")
                        elif k in ("preferred_airline", "seat_class"):
                            merged_preferences.setdefault(k, wm.content)
            except Exception as exc:
                logger.debug(
                    "travel.cognitive: working memory preference load failed (non-fatal): %s", exc
                )

        ctx = SubAgentContext(
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget=budget,
            min_stars=min_stars or int(merged_preferences.get("min_hotel_stars", 0)),
            max_results=max_results,
            preferences=merged_preferences,
            constraints=constraints or {},
            memory_context=recalled_memory,
            llm_provider=self._llm_provider,
            event_log=self._event_log,
        )

        # Write key travel slots + preference signals into working memory
        # so follow-up turns within this session can recall them.
        if self._memory_extractor is not None and session_id:
            _write_travel_working_memory(
                self._memory_extractor.store,
                session_id=session_id,
                trace_id=trace_id,
                origin=origin,
                destination=destination,
                date_start=date_start,
                date_end=date_end,
                budget=budget,
                preferences=merged_preferences,
            )

        best_result: CognitiveResult | None = None
        _prev_gaps: frozenset[str] = frozenset()

        with span("travel.cognitive.loop", trace_id=trace_id):
            for iteration in range(self._max_iterations):
                ctx.iteration = iteration
                trace.iterations = iteration + 1

                # ── Hard deadline check (before starting a new iteration) ──
                elapsed = time.perf_counter() - loop_start
                if elapsed >= deadline_s:
                    logger.warning(
                        "travel.cognitive: deadline exceeded (%.1fs / %.1fs) after %d iteration(s) — "  # noqa: E501
                        "returning best result so far",
                        elapsed,
                        deadline_s,
                        iteration,
                    )
                    break

                # ── THINK ──
                with span("travel.cognitive.think", trace_id=trace_id):
                    think_output = self._think(ctx, trace)

                # ── PLAN ──
                with span("travel.cognitive.plan", trace_id=trace_id):
                    plan = self._plan(ctx, think_output, trace)

                # ── ACT ──
                with span("travel.cognitive.act", trace_id=trace_id):
                    agent_outputs = self._act(ctx, plan, trace)

                # ── REFLECT ──
                with span("travel.cognitive.reflect", trace_id=trace_id):
                    reflection = self._reflect(ctx, agent_outputs, trace)

                # ── SYNTHESIZE ──
                with span("travel.cognitive.synthesize", trace_id=trace_id):
                    result = self._synthesize(ctx, plan, agent_outputs, trace)
                best_result = result

                if result.confidence >= self._confidence_threshold:
                    break

                # ── Adaptive iteration based on reflection action ──
                action = reflection.get("action", "sufficient")
                if action == "sufficient":
                    break

                all_gaps: list[str] = reflection.get("gaps_remaining", [])
                if not all_gaps:
                    break  # No gaps to address

                current_gaps = frozenset(all_gaps)
                if current_gaps == _prev_gaps:
                    # Same gaps as previous iteration — no progress, accept best result
                    break
                _prev_gaps = current_gaps

                if action == "retry_failed":
                    # Only re-run failed agents next iteration
                    failed = reflection.get("failed_agents", [])
                    if failed:
                        plan.waves = [[SubAgentTask(agent_name=a, priority=1) for a in failed]]
                elif action == "relax_constraints":
                    # Relax constraints that may be too tight.
                    # Track whether any constraint was actually changed; if not,
                    # there is nothing more to try — accept the best result so far.
                    relaxed_anything = False
                    if "max_price_per_night" in ctx.constraints:
                        ctx.constraints["max_price_per_night"] = int(
                            ctx.constraints["max_price_per_night"] * 1.5
                        )
                        relaxed_anything = True
                    if "total_budget" in ctx.constraints:
                        ctx.constraints["total_budget"] = int(ctx.constraints["total_budget"] * 1.3)
                        relaxed_anything = True
                    # Remove strict hotel filters one at a time
                    hotel_filters = ctx.constraints.get("hotel_filters", [])
                    star_filters = [f for f in hotel_filters if f.endswith("_star")]
                    if star_filters:
                        ctx.constraints["hotel_filters"] = [
                            f for f in hotel_filters if f not in star_filters
                        ]
                        relaxed_anything = True
                    if not relaxed_anything:
                        # No constraints to relax — return the best result we have.
                        break
                elif action == "add_agents":
                    # Add web_verifier or synthesizer if not already present
                    existing = set(plan.all_agent_names())
                    extras: list[SubAgentTask] = []
                    if "web_verifier" not in existing:
                        extras.append(SubAgentTask(agent_name="web_verifier", priority=3))
                    if "synthesizer" not in existing:
                        extras.append(SubAgentTask(agent_name="synthesizer", priority=3))
                    if extras:
                        plan.waves.append(extras)

                # Enrich context for next iteration
                ctx.prior_results["_iteration_feedback"] = {
                    "iteration": iteration,
                    "gaps": list(set(all_gaps)),
                    "action": action,
                    "suggestions": reflection.get("suggestions", [])[:5],
                    "confidence": result.confidence,
                }

        trace.total_duration_ms = int((time.perf_counter() - loop_start) * 1000)
        GLOBAL_METRICS.timing("travel.cognitive.latency_ms", trace.total_duration_ms)

        if best_result is not None:
            best_result.cognitive_trace = trace
            trace.final_confidence = best_result.confidence
        else:
            best_result = CognitiveResult(
                intent="clarification_needed",
                summary="I couldn't process this travel request. Please provide more details.",
                confidence=0.2,
                follow_up_questions=[
                    "What is your origin and destination?",
                    "What dates and budget?",
                ],
                cognitive_trace=trace,
            )

        # ── Event log: persist cognitive event for audit ──
        if self._event_log is not None:
            try:
                self._event_log.log_event(
                    event_type="travel.cognitive.completed",
                    actor="cognitive_coordinator",
                    session_id=session_id,
                    inputs={"query": query, "origin": origin, "destination": destination},
                    outputs={
                        "intent": best_result.intent,
                        "confidence": best_result.confidence,
                        "recommendation_count": len(best_result.recommendations),
                        "iterations": trace.iterations,
                        "agents_used": list(best_result.sub_agent_outputs.keys()),
                    },
                    status="completed",
                    latency_ms=trace.total_duration_ms,
                    trace_id=trace_id,
                    metadata={
                        "source": "CognitiveTravelCoordinator",
                        "memory_items_recalled": len(recalled_memory),
                    },
                )
            except Exception as exc:
                logger.warning("travel.cognitive: event log write failed (non-fatal): %s", exc)

        # ── Memory extraction: learn from this interaction ──
        # Use a richer assistant message so the extractor captures concrete
        # facts (airline, hotel, destination, budget) for future recall.
        if self._memory_extractor is not None and session_id:
            try:
                top_rec = best_result.recommendations[0] if best_result.recommendations else {}
                rich_summary = _build_rich_extraction_text(
                    summary=best_result.summary,
                    top_rec=top_rec,
                    destination=destination,
                    budget=budget,
                )
                self._memory_extractor.extract_turn(
                    session_id=session_id,
                    user_message=query,
                    assistant_message=rich_summary,
                    tool_results=[
                        {
                            "tool_name": f"subagent:{name}",
                            "status": data.get("status", "ok"),
                            "trace_id": trace_id,
                            "latency_ms": 0,
                        }
                        for name, data in best_result.sub_agent_outputs.items()
                    ],
                    trace_id=trace_id,
                    turn_id=f"travel_{trace_id[:8]}",
                )
            except Exception as exc:
                logger.warning("travel.cognitive: memory extraction failed (non-fatal): %s", exc)

        return best_result

    # ── THINK Phase ──────────────────────────────────────────────────

    def _think(self, ctx: SubAgentContext, trace: CognitiveTrace) -> dict[str, Any]:
        """Analyze query to understand intent, extract entities, and identify gaps."""
        start = time.perf_counter()
        self._thinking.on_turn_start()

        # Always run intent analyzer first
        intent_agent = self._agents.get("intent_analyzer")
        if intent_agent is None:
            think_data: dict[str, Any] = {"analysis": "No intent analyzer available."}
        else:
            intent_output = intent_agent.execute(ctx)
            ctx.prior_results["intent_analyzer"] = intent_output.to_dict()
            think_data = intent_output.to_dict()
            # Propagate intent-extracted constraints back (don't overwrite caller-supplied ones)
            ec = intent_output.data.get("extracted_constraints", {})
            for k, v in ec.items():
                if k not in ctx.constraints:
                    ctx.constraints[k] = v

        phase = CognitivePhase(
            phase="think",
            duration_ms=int((time.perf_counter() - start) * 1000),
            data=think_data,
        )
        trace.phases.append(phase)
        return think_data

    # ── PLAN Phase ───────────────────────────────────────────────────

    def _plan(
        self,
        ctx: SubAgentContext,
        think_output: dict[str, Any],
        trace: CognitiveTrace,
    ) -> ExecutionPlan:
        """Decompose the request into an execution plan of sub-agent tasks."""
        start = time.perf_counter()

        intent_data = think_output.get("data", {})
        complexity = intent_data.get("complexity", "simple")
        slots_missing = intent_data.get("slots_missing", [])

        # Auto-detect multi-city queries even if intent analyzer didn't classify them.
        # Heuristic: 3+ cities in query pattern (arrow / "X to Y to Z" / comma list).
        if complexity != "multi_city":
            mc_legs = self._decompose_multi_city(ctx.query, ctx)
            if len(mc_legs) >= 2:
                complexity = "multi_city"
                logger.debug(
                    "travel.cognitive: auto-detected multi_city (%d legs) from query", len(mc_legs)
                )

        # Decompose intents (may return multiple for compound queries)
        lowered = ctx.query.lower()
        intents = self._decompose_intents(lowered, ctx, intent_data)

        if len(intents) > 1:
            primary_intent = "compound"
        else:
            primary_intent = intents[0] if intents else "clarification_needed"

        # Build execution plan based on intent(s)
        plan = self._build_execution_plan(intents, ctx, complexity, slots_missing)
        plan.all_intents = intents
        plan.complexity = complexity

        phase = CognitivePhase(
            phase="plan",
            duration_ms=int((time.perf_counter() - start) * 1000),
            data={
                "intent": primary_intent,
                "all_intents": intents,
                "complexity": complexity,
                "waves": len(plan.waves),
                "total_agents": len(plan.all_agent_names()),
                "rationale": plan.rationale,
            },
        )
        trace.phases.append(phase)
        return plan

    def _decompose_intents(
        self,
        lowered: str,
        ctx: SubAgentContext,
        intent_data: dict[str, Any],
    ) -> list[str]:
        """Decompose query into one or more intents.

        Priority intents (disruption, booking, policy) are exclusive — if
        detected they are returned as the sole intent.  Planning intents
        (flight, hotel, itinerary, budget, midway, discovery) are collected
        together for compound execution.
        """
        # ── Exclusive / priority intents ──
        if any(
            tok in lowered
            for tok in ("cancel", "delayed", "missed connection", "disruption", "rebook")
        ):
            return ["disruption_support"]
        if any(tok in lowered for tok in ("book", "reserve", "confirm booking")):
            return ["booking_assistance"]
        if any(tok in lowered for tok in ("visa", "refund", "baggage", "policy", "rules")):
            return ["policy_guidance"]
        # Midway/stopover routing is exclusive — "find hotels between A and B" is
        # purely a corridor search, not a compound flight+hotel plan.
        if any(tok in lowered for tok in ("midway", "halfway", "stopover")):
            return ["midway_stay"]

        # ── Composable planning intents ──
        detected: list[str] = []

        has_flight = any(
            tok in lowered for tok in ("flight", "airfare", "airline", "fare", "ticket")
        )
        has_hotel = any(tok in lowered for tok in ("hotel", "stay", "accommodation", "resort"))
        has_itinerary = any(
            tok in lowered for tok in ("itinerary", "day plan", "things to do", "what to do")
        )
        has_budget = any(tok in lowered for tok in ("budget", "under", "below", "how much"))
        has_discovery = any(
            tok in lowered for tok in ("where should", "recommend destination", "vacation ideas")
        )

        # "plan" / "trip" signals imply flight + hotel + itinerary
        has_plan = any(tok in lowered for tok in ("plan", "trip", "vacation", "holiday"))

        # When a full trip is implied (plan/trip keyword + explicit origin + destination)
        # and the user has not explicitly asked for individual components, route to the
        # single "trip_plan" intent which runs the complete pipeline
        # (flight_researcher → hotel_researcher → plan_combiner → budget_optimizer →
        # risk_assessor → synthesizer → web_verifier) in an ordered wave plan.
        # Budget-only language still qualifies for trip_plan.
        if has_plan and ctx.origin and ctx.destination:
            if not (has_flight or has_hotel or has_itinerary):
                return ["trip_plan"]

        if has_flight or (has_plan and ctx.origin):
            detected.append("flight_search")
        if has_hotel or (has_plan and ctx.destination):
            detected.append("hotel_search")
        if has_itinerary or (has_plan and ctx.destination):
            detected.append("itinerary_builder")
        if has_budget:
            detected.append("budget_split")
        if has_discovery:
            detected.append("destination_discovery")

        # Deduplicate while preserving order
        seen: set[str] = set()
        unique: list[str] = []
        for intent in detected:
            if intent not in seen:
                seen.add(intent)
                unique.append(intent)

        if not unique:
            # Fallback: origin+destination → trip_plan (single intent)
            if ctx.origin and ctx.destination:
                return ["flight_search", "hotel_search"]
            return ["clarification_needed"]

        # Single detected intent — return as-is
        if len(unique) == 1:
            return unique

        return unique

    def _decompose_multi_city(
        self,
        query: str,
        ctx: SubAgentContext,
    ) -> list[tuple[str, str]]:
        """Parse a multi-city query into ordered city-pair legs.

        Handles patterns like:
        - "Jaipur to Udaipur to Jodhpur"
        - "Jaipur, Udaipur, Jodhpur circuit"
        - "Jaipur → Udaipur → Jodhpur"
        """
        lowered = query.lower()

        # Try arrow patterns: "X → Y → Z" or "X -> Y -> Z"
        arrow_parts = re.split(r"\s*[→➜⟶]\s*|\s*->\s*", query)
        if len(arrow_parts) >= 2:
            cities = [p.strip().title() for p in arrow_parts if p.strip()]
            if len(cities) >= 2:
                return [(cities[i], cities[i + 1]) for i in range(len(cities) - 1)]

        # Try "X to Y to Z" pattern
        to_parts = re.split(r"\s+to\s+", lowered)
        if len(to_parts) >= 3:
            cities = [p.strip().title() for p in to_parts if p.strip()]
            # Clean up — first/last may have extra words
            cleaned: list[str] = []
            for c in cities:
                # Take last word as city name (heuristic for "flights delhi" → "Delhi")
                words = c.split()
                cleaned.append(words[-1] if words else c)
            if len(cleaned) >= 2:
                return [(cleaned[i], cleaned[i + 1]) for i in range(len(cleaned) - 1)]

        # Try comma-separated: "X, Y, Z circuit/trip"
        if "," in query:
            comma_parts = [p.strip() for p in query.split(",")]
            cities = []
            for part in comma_parts:
                # Strip trailing keywords like "circuit", "trip"
                cleaned_part = re.sub(
                    r"\s*(circuit|trip|tour|road trip)\s*$", "", part, flags=re.I
                ).strip()
                if cleaned_part:
                    cities.append(cleaned_part.title())
            if len(cities) >= 2:
                return [(cities[i], cities[i + 1]) for i in range(len(cities) - 1)]

        return []

    def _build_execution_plan(
        self,
        intents: list[str],
        ctx: SubAgentContext,
        complexity: str = "simple",
        slots_missing: list[str] | None = None,
    ) -> ExecutionPlan:
        """Build a multi-wave execution plan for the given intent(s).

        Accepts a list of intents. For single intents, builds a focused plan.
        For compound intents, merges waves from each sub-intent, de-duplicates
        agents, and respects dependencies.
        """
        plan_id = f"eplan_{uuid.uuid4().hex[:8]}"

        # ── Multi-city decomposition ──
        if complexity == "multi_city":
            return self._build_multi_city_plan(plan_id, intents, ctx)

        # ── Single intent fast-path (preserves original behavior) ──
        if len(intents) == 1:
            return self._build_single_intent_plan(plan_id, intents[0], ctx)

        # ── Compound intent: merge wave plans from each sub-intent ──
        return self._build_compound_plan(plan_id, intents, ctx)

    def _build_single_intent_plan(
        self,
        plan_id: str,
        intent: str,
        ctx: SubAgentContext,
    ) -> ExecutionPlan:
        """Build a plan for a single intent (original behavior)."""

        if intent == "booking_assistance":
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=[
                    [SubAgentTask(agent_name="policy_advisor", priority=1)],
                ],
                rationale="Booking assistance: policy check before confirming high-risk action.",
            )

        if intent in ("trip_plan",):
            waves: list[list[SubAgentTask]] = [
                [
                    SubAgentTask(agent_name="flight_researcher", priority=1),
                    SubAgentTask(agent_name="hotel_researcher", priority=1),
                ],
                [
                    SubAgentTask(
                        agent_name="plan_combiner",
                        depends_on=["flight_researcher", "hotel_researcher"],
                        priority=2,
                    ),
                    SubAgentTask(
                        agent_name="budget_optimizer",
                        depends_on=["intent_analyzer"],
                        priority=2,
                    ),
                ],
                [
                    SubAgentTask(
                        agent_name="risk_assessor",
                        depends_on=["plan_combiner"],
                        priority=3,
                    ),
                    SubAgentTask(
                        agent_name="synthesizer",
                        depends_on=["plan_combiner", "budget_optimizer"],
                        priority=3,
                    ),
                    SubAgentTask(
                        agent_name="web_verifier",
                        depends_on=["flight_researcher", "hotel_researcher"],
                        priority=3,
                    ),
                ],
            ]
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=waves,
                rationale=(
                    "Full trip plan: research flights and hotels in parallel, "
                    "combine into packages, assess risk, verify against live web, "
                    "and synthesize narrative."
                ),
            )

        if intent == "midway_stay":
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=[
                    [SubAgentTask(agent_name="route_researcher", priority=1)],
                ],
                rationale="Midway stay: route corridor research only.",
            )

        if intent == "hotel_search":
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=[
                    [SubAgentTask(agent_name="hotel_researcher", priority=1)],
                    [
                        SubAgentTask(
                            agent_name="web_verifier",
                            depends_on=["hotel_researcher"],
                            priority=2,
                        ),
                    ],
                ],
                rationale="Hotel search: research + live web verification.",
            )

        if intent == "flight_search":
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=[
                    [SubAgentTask(agent_name="flight_researcher", priority=1)],
                ],
                rationale="Flight search: dedicated flight research agent.",
            )

        if intent == "itinerary_builder":
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=[
                    [SubAgentTask(agent_name="itinerary_designer", priority=1)],
                    [
                        SubAgentTask(
                            agent_name="budget_optimizer",
                            depends_on=["intent_analyzer"],
                            priority=2,
                        ),
                        SubAgentTask(
                            agent_name="synthesizer",
                            depends_on=["itinerary_designer"],
                            priority=2,
                        ),
                    ],
                ],
                rationale="Itinerary: design day plan, budget + synthesize.",
            )

        if intent == "budget_split":
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=[
                    [SubAgentTask(agent_name="budget_optimizer", priority=1)],
                ],
                rationale="Budget split: dedicated budget optimizer.",
            )

        if intent == "policy_guidance":
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=[
                    [SubAgentTask(agent_name="policy_advisor", priority=1)],
                ],
                rationale="Policy guidance: dedicated policy advisor.",
            )

        if intent == "disruption_support":
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=[
                    [SubAgentTask(agent_name="disruption_recovery", priority=1)],
                ],
                rationale="Disruption support: immediate recovery planning.",
            )

        if intent == "destination_discovery":
            return ExecutionPlan(
                plan_id=plan_id,
                intent=intent,
                waves=[
                    [
                        SubAgentTask(agent_name="destination_discoverer", priority=1),
                        SubAgentTask(agent_name="budget_optimizer", priority=1),
                    ],
                ],
                rationale="Destination discovery: rank destinations + budget guidance.",
            )

        return ExecutionPlan(
            plan_id=plan_id,
            intent="clarification_needed",
            waves=[],
            rationale="Insufficient context — need clarification from user.",
        )

    def _build_compound_plan(
        self,
        plan_id: str,
        intents: list[str],
        ctx: SubAgentContext,
    ) -> ExecutionPlan:
        """Build a merged execution plan for multiple intents.

        Wave 1: all research agents in parallel (flight_researcher, hotel_researcher, etc.)
        Wave 2: dependent agents (itinerary_designer, plan_combiner, budget_optimizer)
        Wave 3: finalization (risk_assessor, synthesizer, web_verifier)
        """
        # Collect agents needed by intent
        wave1_agents: list[str] = []  # research / independent
        wave2_agents: list[str] = []  # dependent on wave 1
        wave3_agents: list[str] = []  # finalization

        for intent in intents:
            if intent == "flight_search":
                wave1_agents.append("flight_researcher")
            elif intent == "hotel_search":
                wave1_agents.append("hotel_researcher")
            elif intent == "itinerary_builder":
                wave2_agents.append("itinerary_designer")
            elif intent == "budget_split":
                wave2_agents.append("budget_optimizer")
            elif intent == "midway_stay":
                wave1_agents.append("route_researcher")
            elif intent == "destination_discovery":
                wave1_agents.append("destination_discoverer")

        # Deduplicate
        wave1_agents = list(dict.fromkeys(wave1_agents))
        wave2_agents = list(dict.fromkeys(wave2_agents))

        # If we have both flights and hotels, add plan_combiner + budget
        has_flights = "flight_researcher" in wave1_agents
        has_hotels = "hotel_researcher" in wave1_agents
        if has_flights and has_hotels:
            if "plan_combiner" not in wave2_agents:
                wave2_agents.append("plan_combiner")
            if "budget_optimizer" not in wave2_agents:
                wave2_agents.append("budget_optimizer")
            wave3_agents.extend(["risk_assessor", "synthesizer", "web_verifier"])
        elif has_flights or has_hotels:
            if "budget_optimizer" not in wave2_agents:
                wave2_agents.append("budget_optimizer")
            wave3_agents.append("synthesizer")

        # Build waves
        waves: list[list[SubAgentTask]] = []
        if wave1_agents:
            waves.append([SubAgentTask(agent_name=a, priority=1) for a in wave1_agents])
        if wave2_agents:
            waves.append(
                [
                    SubAgentTask(agent_name=a, depends_on=wave1_agents, priority=2)
                    for a in wave2_agents
                ]
            )
        if wave3_agents:
            wave3_agents = list(dict.fromkeys(wave3_agents))
            waves.append(
                [
                    SubAgentTask(agent_name=a, depends_on=wave2_agents + wave1_agents, priority=3)
                    for a in wave3_agents
                ]
            )

        return ExecutionPlan(
            plan_id=plan_id,
            intent="compound",
            waves=waves,
            rationale=(
                f"Compound plan for {len(intents)} intents: {', '.join(intents)}. "
                f"Wave 1: {wave1_agents}, Wave 2: {wave2_agents}, Wave 3: {wave3_agents}."
            ),
            all_intents=intents,
        )

    def _build_multi_city_plan(
        self,
        plan_id: str,
        intents: list[str],
        ctx: SubAgentContext,
    ) -> ExecutionPlan:
        """Build a plan for multi-city trips with per-leg agents."""
        legs = self._decompose_multi_city(ctx.query, ctx)
        if not legs:
            # Couldn't parse city legs — fall back to compound plan
            return self._build_compound_plan(plan_id, intents, ctx)

        # Wave 1: flight_researcher + hotel_researcher for EACH leg (all parallel)
        wave1: list[SubAgentTask] = []
        for i, (origin, dest) in enumerate(legs):
            leg_meta = {"leg_index": i, "leg_origin": origin, "leg_destination": dest}
            wave1.append(
                SubAgentTask(
                    agent_name="flight_researcher",
                    priority=1,
                    metadata={**leg_meta, "role": "flight"},
                )
            )
            wave1.append(
                SubAgentTask(
                    agent_name="hotel_researcher",
                    priority=1,
                    metadata={**leg_meta, "role": "hotel"},
                )
            )

        # Wave 2: plan_combiner merges all legs
        wave2: list[SubAgentTask] = [
            SubAgentTask(
                agent_name="plan_combiner",
                depends_on=["flight_researcher", "hotel_researcher"],
                priority=2,
                metadata={"legs": [{"origin": o, "destination": d} for o, d in legs]},
            ),
        ]

        # Wave 3: budget + risk + synthesizer
        wave3: list[SubAgentTask] = [
            SubAgentTask(agent_name="budget_optimizer", depends_on=["plan_combiner"], priority=3),
            SubAgentTask(agent_name="risk_assessor", depends_on=["plan_combiner"], priority=3),
            SubAgentTask(agent_name="synthesizer", depends_on=["plan_combiner"], priority=3),
        ]

        leg_desc = " → ".join(f"{o}-{d}" for o, d in legs)
        return ExecutionPlan(
            plan_id=plan_id,
            intent="compound",
            waves=[wave1, wave2, wave3],
            rationale=f"Multi-city plan: {leg_desc} with per-leg flight+hotel research.",
            all_intents=intents,
            complexity="multi_city",
        )

    # ── ACT Phase ────────────────────────────────────────────────────

    def _act(
        self,
        ctx: SubAgentContext,
        plan: ExecutionPlan,
        trace: CognitiveTrace,
    ) -> dict[str, SubAgentOutput]:
        """Execute sub-agents as a DAG — thin wrapper around _run_dag()."""
        start = time.perf_counter()
        all_outputs = self._run_dag(plan, ctx, trace)

        # Propagate outputs to shared context and trace for next iteration / synthesize
        for output_key, output in all_outputs.items():
            output_dict = output.to_dict()
            ctx.prior_results[output_key] = output_dict
            trace.sub_agent_results[output_key] = output_dict

        phase = CognitivePhase(
            phase="act",
            duration_ms=int((time.perf_counter() - start) * 1000),
            data={
                "agents_executed": list(all_outputs.keys()),
                "waves_executed": len(plan.waves),
                "statuses": {name: out.status for name, out in all_outputs.items()},
            },
        )
        trace.phases.append(phase)
        return all_outputs

    @staticmethod
    def _agent_output_key(task: SubAgentTask) -> str:
        """Return a unique output key for a task, incorporating leg index for multi-city."""
        if task.metadata.get("leg_index") is not None:
            return f"{task.agent_name}_leg{task.metadata['leg_index']}"
        return task.agent_name

    def _prepare_agent_ctx(
        self,
        ctx: SubAgentContext,
        task: SubAgentTask,
    ) -> SubAgentContext:
        """Prepare a per-agent context, overriding origin/dest for multi-city legs."""
        if not task.metadata:
            return ctx
        leg_origin = task.metadata.get("leg_origin")
        leg_dest = task.metadata.get("leg_destination")
        if leg_origin or leg_dest:
            return _dataclasses.replace(
                ctx,
                origin=leg_origin or ctx.origin,
                destination=leg_dest or ctx.destination,
                prior_results=copy.deepcopy(ctx.prior_results),
            )
        return ctx

    def _run_wave_concurrent(
        self,
        wave: list[SubAgentTask],
        ctx: SubAgentContext,
    ) -> dict[str, SubAgentOutput]:
        """Run a wave of sub-agents concurrently using LaneManager.

        Each agent receives a shallow copy of the context so concurrent
        writes to ``prior_results`` don't race against each other.
        """
        import copy

        results: dict[str, SubAgentOutput] = {}
        futures: dict[str, Any] = {}

        # Snapshot prior_results so concurrent agents see the same state
        frozen_prior = copy.deepcopy(ctx.prior_results)

        for task in wave:
            agent = self._agents.get(task.agent_name)
            if agent is None:
                continue

            output_key = self._agent_output_key(task)

            # Each agent gets its own ctx copy with frozen prior_results
            # and leg-specific origin/destination for multi-city
            def _execute(
                a: Any = agent,
                frozen: dict = frozen_prior,
                t: SubAgentTask = task,
            ) -> SubAgentOutput:
                import dataclasses

                agent_ctx = dataclasses.replace(ctx, prior_results=dict(frozen))
                # Override origin/dest for multi-city legs
                leg_origin = t.metadata.get("leg_origin")
                leg_dest = t.metadata.get("leg_destination")
                if leg_origin:
                    agent_ctx = dataclasses.replace(agent_ctx, origin=leg_origin)
                if leg_dest:
                    agent_ctx = dataclasses.replace(agent_ctx, destination=leg_dest)
                return a.execute(agent_ctx)

            task_id = f"{output_key}_{uuid.uuid4().hex[:6]}"
            lane_task = self._lane_manager.submit(
                task_id=task_id,
                fn=_execute,
                lane=CONCURRENT_LANE_NAME,
            )
            futures[output_key] = lane_task

        lane_timeout = self._lane_manager.get_lane(CONCURRENT_LANE_NAME).config.timeout_s
        for agent_name, lane_task in futures.items():
            try:
                if lane_task.future is not None:
                    raw = lane_task.future.result(timeout=lane_timeout)
                    if isinstance(raw, SubAgentOutput):
                        results[agent_name] = raw
                    else:
                        results[agent_name] = SubAgentOutput(
                            agent_name=agent_name,
                            status="ok",
                            confidence=0.5,
                            data={"raw": str(raw)},
                        )
            except Exception as exc:
                results[agent_name] = SubAgentOutput(
                    agent_name=agent_name,
                    status="failed",
                    confidence=0.0,
                    reasoning=f"Sub-agent execution failed: {exc}",
                )

        return results

    def _run_dag(
        self,
        plan: ExecutionPlan,
        ctx: SubAgentContext,
        trace: CognitiveTrace,
    ) -> dict[str, SubAgentOutput]:
        """Execute sub-agents as a true dependency DAG with typed-lane routing.

        Claude Code analogy:
        - ``_dispatch_eligible()`` → multiple Task() calls in one message (parallel fire)
        - ``_on_done`` callback    → completed task unlocks dependents (cascade)
        - lane routing             → specialized executor per subagent type
        - deep-copy snapshot       → isolation per subagent context

        Key improvement over the old wave loop:
        - ``budget_optimizer`` (depends only on ``intent_analyzer``, already in
          ``ctx.prior_results``) fires immediately alongside the research agents.
        - ``web_verifier`` fires as soon as ``flight_researcher`` + ``hotel_researcher``
          finish, without waiting for ``plan_combiner``.
        """
        # Flatten plan waves into {output_key: SubAgentTask}
        all_tasks: dict[str, SubAgentTask] = {}
        for wave in plan.waves:
            for task in wave:
                output_key = self._agent_output_key(task)
                all_tasks[output_key] = task

        if not all_tasks:
            return {}

        completed: dict[str, SubAgentOutput] = {}
        submitted: set[str] = set()
        gate = threading.Event()
        lock = threading.Lock()

        def _is_ready(output_key: str, task: SubAgentTask, done_keys: frozenset) -> bool:
            """True when all deps are satisfied (done in this plan or absent = already in prior_results)."""  # noqa: E501
            for dep_name in task.depends_on:
                # Any task in this plan matching dep_name (direct or leg-based)
                matching = [
                    k for k in all_tasks if k == dep_name or k.startswith(dep_name + "_leg")
                ]
                if matching and not all(k in done_keys for k in matching):
                    return False
                # If not in plan, treat as satisfied (was run in _think or is irrelevant)
            return True

        def _build_agent_ctx(task: SubAgentTask) -> SubAgentContext:
            """Deep-copy snapshot of completed results at dispatch time (isolation).

            Stores full ``output.to_dict()`` so agents that read
            ``ctx.prior_results["X"]["data"]["flights"]`` find the expected shape.
            """
            with lock:
                snap = dict(completed)  # shallow copy of dict; values are immutable once set
            snap_data = {k: copy.deepcopy(v.to_dict()) for k, v in snap.items()}
            agent_ctx = _dataclasses.replace(
                ctx,
                prior_results={**copy.deepcopy(ctx.prior_results), **snap_data},
            )
            leg_origin = task.metadata.get("leg_origin")
            leg_dest = task.metadata.get("leg_destination")
            if leg_origin:
                agent_ctx = _dataclasses.replace(agent_ctx, origin=leg_origin)
            if leg_dest:
                agent_ctx = _dataclasses.replace(agent_ctx, destination=leg_dest)
            return agent_ctx

        def _on_done(future: Any, output_key: str) -> None:
            """Callback: record result, publish to bus, wake scheduler."""
            try:
                result = future.result()
                output = (
                    result
                    if isinstance(result, SubAgentOutput)
                    else SubAgentOutput(
                        agent_name=output_key,
                        status="ok",
                        confidence=0.5,
                        data={"raw": str(result)},
                    )
                )
            except Exception as exc:
                output = SubAgentOutput(
                    agent_name=output_key,
                    status="failed",
                    confidence=0.0,
                    reasoning=f"Sub-agent execution failed: {exc}",
                )
            with lock:
                completed[output_key] = output
            agent_base = output_key.split("_leg")[0] if "_leg" in output_key else output_key
            self._message_bus.publish(agent_base, output.to_dict(), topic=output_key)
            GLOBAL_METRICS.incr(f"travel.agent.{agent_base}")
            gate.set()  # wake scheduler → cascade newly-unblocked agents

        def _dispatch_eligible() -> None:
            """Fire all tasks whose dependencies are now satisfied."""
            with lock:
                done_keys = frozenset(completed.keys())
            newly = [
                (k, t)
                for k, t in all_tasks.items()
                if k not in submitted and _is_ready(k, t, done_keys)
            ]
            for output_key, task in newly:
                submitted.add(output_key)
                agent = self._agents.get(task.agent_name)
                if agent is None:
                    with lock:
                        completed[output_key] = SubAgentOutput(
                            agent_name=task.agent_name,
                            status="failed",
                            confidence=0.0,
                            reasoning=f"Agent '{task.agent_name}' not found",
                        )
                    gate.set()
                    continue
                agent_ctx = _build_agent_ctx(task)
                lane_name = task.lane or AGENT_LANE_MAP.get(task.agent_name, "synthesis")
                task_id = f"{output_key}_{uuid.uuid4().hex[:6]}"
                tname = task.agent_name  # capture for closure

                def _execute(a: Any = agent, c: Any = agent_ctx, n: str = tname) -> SubAgentOutput:
                    with span(f"travel.agent.{n}", trace_id=trace.trace_id):
                        return a.execute(c)

                lane_task = self._lane_manager.submit(task_id=task_id, fn=_execute, lane=lane_name)
                if lane_task.future is not None:
                    _ok = output_key  # capture
                    lane_task.future.add_done_callback(lambda f, ok=_ok: _on_done(f, ok))

        # Fire all root agents immediately (parallel, like multiple Task() calls in one message)
        _dispatch_eligible()

        deadline = time.perf_counter() + 120.0
        while True:
            with lock:
                n_done = len(completed)
            if n_done >= len(all_tasks):
                break
            if time.perf_counter() > deadline:
                logger.warning(
                    "travel.cognitive._run_dag: deadline exceeded (%d/%d tasks completed)",
                    n_done,
                    len(all_tasks),
                )
                break
            gate.wait(timeout=2.0)
            gate.clear()
            _dispatch_eligible()

        with lock:
            return dict(completed)

    # ── REFLECT Phase ────────────────────────────────────────────────

    def _reflect(
        self,
        ctx: SubAgentContext,
        agent_outputs: dict[str, SubAgentOutput],
        trace: CognitiveTrace,
    ) -> dict[str, Any]:
        """Evaluate sub-agent results and identify improvement opportunities.

        Returns an enhanced reflection dict with an ``action`` key:
        - ``sufficient``: confidence met, stop iterating
        - ``retry_failed``: re-run only failed agents
        - ``add_agents``: add specific agents to address identified gaps
        - ``relax_constraints``: relax constraints that may be too tight
        """
        start = time.perf_counter()

        all_gaps: list[str] = []
        all_suggestions: list[str] = []
        confidence_scores: list[float] = []
        failed_agents: list[str] = []

        for name, output in agent_outputs.items():
            confidence_scores.append(output.confidence)
            all_gaps.extend(output.gaps)
            all_suggestions.extend(output.suggestions)
            if output.status == "failed":
                failed_agents.append(name)

        avg_confidence = sum(confidence_scores) / max(len(confidence_scores), 1)
        unique_gaps = set(all_gaps)
        derived_infra_gaps: set[str] = set()
        if "hotels_mcp_unavailable_or_empty" in unique_gaps:
            derived_infra_gaps.update({"hotels", "plans"})
        if "flights_mcp_unavailable_or_empty" in unique_gaps or "using_mock_data" in unique_gaps:
            derived_infra_gaps.update({"flights", "plans"})
        infra_only_gaps = bool(unique_gaps) and unique_gaps.issubset(
            _NON_RECOVERABLE_INFRA_GAPS | derived_infra_gaps
        )
        needs_iteration = (
            avg_confidence < self._confidence_threshold
            or len(failed_agents) > 0
            or len(all_gaps) > 2
        )

        # Determine adaptive action
        if infra_only_gaps and not failed_agents:
            action = "sufficient"
            needs_iteration = False
        elif not needs_iteration:
            action = "sufficient"
        elif failed_agents:
            action = "retry_failed"
        elif any(
            g in ("no_matching_hotels", "no_matching_flights", "no_valid_combinations")
            for g in all_gaps
        ):
            # Results came back empty — constraints may be too tight
            action = "relax_constraints"
        elif any(g in ("no_flights", "no_hotels", "no_corridor_match") for g in all_gaps):
            action = "add_agents"
        else:
            action = "retry_failed"

        reflection = {
            "avg_confidence": round(avg_confidence, 3),
            "gaps_remaining": list(set(all_gaps)),
            "suggestions": list(set(all_suggestions))[:5],
            "failed_agents": failed_agents,
            "needs_iteration": needs_iteration,
            "action": action,
            "recommendation": (
                "Results look sufficient."
                if not needs_iteration
                else f"Action: {action}. Addressing: {', '.join(sorted(set(all_gaps))[:3])}"
            ),
        }

        phase = CognitivePhase(
            phase="reflect",
            duration_ms=int((time.perf_counter() - start) * 1000),
            data=reflection,
        )
        trace.phases.append(phase)
        return reflection

    # ── SYNTHESIZE Phase ─────────────────────────────────────────────

    def _synthesize(
        self,
        ctx: SubAgentContext,
        plan: ExecutionPlan,
        agent_outputs: dict[str, SubAgentOutput],
        trace: CognitiveTrace,
    ) -> CognitiveResult:
        """Merge all sub-agent outputs into a coherent final response."""
        start = time.perf_counter()

        intent = plan.intent
        sub_agent_dicts = {name: out.to_dict() for name, out in agent_outputs.items()}
        # Include intent_analyzer from Think phase (runs outside act waves)
        if "intent_analyzer" not in sub_agent_dicts and "intent_analyzer" in ctx.prior_results:
            sub_agent_dicts["intent_analyzer"] = ctx.prior_results["intent_analyzer"]

        # Compute aggregate confidence
        confidences = [out.confidence for out in agent_outputs.values() if out.status != "failed"]
        avg_confidence = sum(confidences) / max(len(confidences), 1) if confidences else 0.3

        # Collect all gaps and suggestions
        all_gaps: list[str] = []
        all_suggestions: list[str] = []
        all_assumptions: list[str] = []
        for out in agent_outputs.values():
            all_gaps.extend(out.gaps)
            all_suggestions.extend(out.suggestions)
            if out.reasoning:
                all_assumptions.append(f"[{out.agent_name}] {out.reasoning}")

        # Build intent-specific recommendations
        if plan.all_intents and len(plan.all_intents) > 1:
            recommendations, summary = self._synthesize_compound(plan, agent_outputs, ctx)
        else:
            recommendations, summary = self._build_recommendations(intent, agent_outputs, ctx)

        # Override summary with synthesizer narrative if available
        synth = agent_outputs.get("synthesizer")
        if synth is not None and synth.status == "ok":
            synth_summary = synth.data.get("summary", "")
            if synth_summary:
                summary = synth_summary

        # Follow-up questions from gaps and suggestions
        follow_ups: list[str] = []
        for gap in set(all_gaps):
            if gap in ("origin", "destination"):
                follow_ups.append("What is your origin and destination?")
            elif gap in ("date_start", "date_end"):
                follow_ups.append("What are your travel dates?")
            elif gap == "budget":
                follow_ups.append("What is your budget?")
            elif gap == "budget_assumed":
                follow_ups.append("I used a default budget — can you provide your actual budget?")
        for suggestion in sorted(set(all_suggestions))[:3]:
            if suggestion not in follow_ups:
                follow_ups.append(suggestion)

        if not follow_ups:
            follow_ups = [
                "Should I optimize for cost or comfort?",
                "Do you need refundable-only options?",
            ]

        phase = CognitivePhase(
            phase="synthesize",
            duration_ms=int((time.perf_counter() - start) * 1000),
            data={
                "intent": intent,
                "recommendations_count": len(recommendations),
                "avg_confidence": round(avg_confidence, 3),
                "agents_synthesized": list(agent_outputs.keys()),
            },
        )
        trace.phases.append(phase)

        return CognitiveResult(
            intent=intent,
            summary=summary,
            recommendations=recommendations,
            confidence=round(avg_confidence, 3),
            assumptions=all_assumptions[:8],
            follow_up_questions=follow_ups[:5],
            applied_preferences=ctx.preferences,
            sub_agent_outputs=sub_agent_dicts,
        )

    def _synthesize_compound(
        self,
        plan: ExecutionPlan,
        agent_outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        """Synthesize results from multiple intents into a unified trip package."""
        sections: dict[str, Any] = {}

        # Group outputs by type
        flight_outputs: list[dict[str, Any]] = []
        hotel_outputs: list[dict[str, Any]] = []
        itinerary_data: dict[str, Any] = {}
        budget_data: dict[str, Any] = {}
        risk_data: list[dict[str, Any]] = []

        for key, output in agent_outputs.items():
            if output.status == "failed":
                continue
            if key.startswith("flight_researcher"):
                flights = output.data.get("flights", [])
                leg_label = key.replace("flight_researcher", "").strip("_") or "main"
                flight_outputs.append({"leg": leg_label, "flights": flights})
            elif key.startswith("hotel_researcher"):
                hotels = output.data.get("hotels", [])
                leg_label = key.replace("hotel_researcher", "").strip("_") or "main"
                hotel_outputs.append({"leg": leg_label, "hotels": hotels})
            elif key == "itinerary_designer":
                itinerary_data = output.data
            elif key == "budget_optimizer":
                budget_data = output.data
            elif key == "risk_assessor":
                risk_data = output.data.get("risk_assessments", [])
            elif key == "plan_combiner":
                sections["plans"] = output.data.get("plans", [])

        # Build unified package
        package: dict[str, Any] = {}
        summary_parts: list[str] = []

        if flight_outputs:
            all_flights: list[dict[str, Any]] = []
            for fo in flight_outputs:
                for f in fo["flights"]:
                    f_copy = dict(f)
                    if fo["leg"] != "main":
                        f_copy["leg"] = fo["leg"]
                    all_flights.append(f_copy)
            package["flights"] = all_flights
            sections["flights"] = all_flights
            summary_parts.append(f"{len(all_flights)} flight option(s)")

        if hotel_outputs:
            all_hotels: list[dict[str, Any]] = []
            for ho in hotel_outputs:
                for h in ho["hotels"]:
                    h_copy = dict(h)
                    if ho["leg"] != "main":
                        h_copy["leg"] = ho["leg"]
                    all_hotels.append(h_copy)
            package["hotels"] = all_hotels
            sections["hotels"] = all_hotels
            summary_parts.append(f"{len(all_hotels)} hotel option(s)")

        if itinerary_data:
            package["itinerary"] = itinerary_data.get("itinerary", [])
            sections["itinerary"] = itinerary_data
            days = itinerary_data.get("days", 0)
            if days:
                summary_parts.append(f"{days}-day itinerary")

        if budget_data:
            package["budget"] = budget_data
            sections["budget"] = budget_data
            total = budget_data.get("total_budget", 0)
            if total:
                summary_parts.append(f"budget INR {total:,.0f}")

        if risk_data:
            package["risks"] = risk_data
            sections["risks"] = risk_data

        # Compute combined cost for top flight+hotel combo
        if flight_outputs and hotel_outputs:
            top_flight_price = 0.0
            top_hotel_price = 0.0
            if flight_outputs[0]["flights"]:
                top_flight_price = float(flight_outputs[0]["flights"][0].get("price", 0))
            if hotel_outputs[0]["hotels"]:
                top_hotel_price = float(hotel_outputs[0]["hotels"][0].get("total_price", 0))
            combined_cost = top_flight_price + top_hotel_price
            if combined_cost > 0:
                package["estimated_total_cost"] = round(combined_cost, 2)
                summary_parts.append(f"est. total INR {combined_cost:,.0f}")

        dest = ctx.destination or "your destination"
        origin = ctx.origin
        route = f"{origin} → {dest}" if origin else dest

        summary = (
            f"Compound trip analysis for {route}: " + ", ".join(summary_parts) + "."
            if summary_parts
            else f"Processed compound request for {route}."
        )

        # Prefer plan_combiner plans (have flight/hotel keys the display expects).
        # Fall back to the raw package when no combined plans exist.
        combiner_plans = sections.get("plans", [])
        if combiner_plans:
            recommendations = list(combiner_plans)
            if budget_data:
                for p in recommendations:
                    p.setdefault("budget_guidance", budget_data.get("budget_split", []))
            if itinerary_data:
                for p in recommendations:
                    p.setdefault("itinerary", itinerary_data.get("itinerary", []))
        elif not flight_outputs and hotel_outputs:
            # Hotel-only compound (e.g. hotel_search + budget_split): return individual
            # hotel dicts so the renderer can display each row with name / cost / score,
            # instead of wrapping everything in a single opaque package dict.
            flat: list[dict[str, Any]] = []
            for ho in hotel_outputs:
                flat.extend(ho["hotels"])
            recommendations = flat if flat else []
        else:
            recommendations = [package] if package else []
        return recommendations, summary

    def _build_recommendations(
        self,
        intent: str,
        agent_outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        """Build intent-specific recommendation list and summary."""

        if intent == "compound":
            # Should not reach here (routed above), but handle gracefully
            return self._synthesize_compound(
                ExecutionPlan(plan_id="", intent="compound"),
                agent_outputs,
                ctx,
            )
        if intent == "trip_plan":
            return self._synthesize_trip_plan(agent_outputs, ctx)
        if intent == "midway_stay":
            return self._synthesize_midway(agent_outputs, ctx)
        if intent == "hotel_search":
            return self._synthesize_hotels(agent_outputs, ctx)
        if intent == "flight_search":
            return self._synthesize_flights(agent_outputs, ctx)
        if intent == "itinerary_builder":
            return self._synthesize_itinerary(agent_outputs, ctx)
        if intent == "budget_split":
            return self._synthesize_budget(agent_outputs, ctx)
        if intent == "policy_guidance":
            return self._synthesize_policy(agent_outputs)
        if intent == "disruption_support":
            return self._synthesize_disruption(agent_outputs)
        if intent == "destination_discovery":
            return self._synthesize_discovery(agent_outputs, ctx)
        if intent == "booking_assistance":
            return self._synthesize_booking(agent_outputs, ctx)

        return [], "I need more information to help with your travel request."

    def _synthesize_trip_plan(
        self,
        outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        plans = outputs.get("plan_combiner", SubAgentOutput(agent_name="", status="")).data.get(
            "plans", []
        )
        flights = outputs.get(
            "flight_researcher", SubAgentOutput(agent_name="", status="")
        ).data.get("flights", [])
        hotels = outputs.get("hotel_researcher", SubAgentOutput(agent_name="", status="")).data.get(
            "hotels", []
        )
        risks = outputs.get("risk_assessor", SubAgentOutput(agent_name="", status="")).data.get(
            "risk_assessments", []
        )
        budget = outputs.get("budget_optimizer", SubAgentOutput(agent_name="", status="")).data.get(
            "budget_split", []
        )

        # Merge risk info into plans
        risk_map = {r.get("plan_id", ""): r for r in risks}
        for plan in plans:
            pid = plan.get("plan_id", "")
            if pid in risk_map:
                plan["risk"] = risk_map[pid]

        if budget:
            for plan in plans:
                plan["budget_guidance"] = budget

        if plans:
            summary = (
                f"Generated {len(plans)} trip plan(s) for {ctx.origin} → {ctx.destination} "
                f"with multi-agent analysis (flights, hotels, risk, budget)."
            )
            return plans, summary

        # Degrade gracefully when one research layer succeeds but the combiner
        # cannot build full packages (for example, flight options exist while
        # hotel MCP inventory is unavailable).
        fallback_recommendations = list(flights) if flights else list(hotels)
        if budget and fallback_recommendations:
            for item in fallback_recommendations:
                item.setdefault("budget_guidance", budget)
        if fallback_recommendations:
            available = []
            if flights:
                available.append(f"{len(flights)} flight option(s)")
            if hotels:
                available.append(f"{len(hotels)} hotel option(s)")
            summary = (
                f"Built a partial trip recommendation set for {ctx.origin} → {ctx.destination}: "
                + ", ".join(available)
                + "."
            )
            return fallback_recommendations, summary

        return [], f"Could not generate trip plans for {ctx.origin} → {ctx.destination}."

    def _synthesize_midway(
        self,
        outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        route_data = outputs.get("route_researcher", SubAgentOutput(agent_name="", status="")).data
        options = route_data.get("options", [])
        corridor = route_data.get("corridor", "")
        summary = (
            f"Found {len(options)} midpoint stay(s) on {corridor} corridor "
            f"({ctx.origin} → {ctx.destination})."
            if options
            else f"No midpoint options found for {ctx.origin} → {ctx.destination}."
        )
        return options, summary

    def _synthesize_hotels(
        self,
        outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        hotel_output = outputs.get("hotel_researcher", SubAgentOutput(agent_name="", status=""))
        hotels = hotel_output.data.get("hotels", [])
        if hotels:
            return hotels, f"Found {len(hotels)} hotel(s) for {ctx.destination}."

        follow_up_recommendations = [
            {
                "type": "next_step",
                "title": suggestion,
                "source": hotel_output.data.get("source", "hotel_researcher"),
                "score": round(max(0.2, hotel_output.confidence), 2),
            }
            for suggestion in hotel_output.suggestions[:3]
        ]
        summary = f"No hotels found matching criteria for {ctx.destination}."
        return follow_up_recommendations, summary

    def _synthesize_flights(
        self,
        outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        flights = outputs.get(
            "flight_researcher", SubAgentOutput(agent_name="", status="")
        ).data.get("flights", [])
        summary = (
            f"Found {len(flights)} flight(s) for {ctx.origin} → {ctx.destination}."
            if flights
            else f"No flights found for {ctx.origin} → {ctx.destination}."
        )
        return flights, summary

    def _synthesize_itinerary(
        self,
        outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        itin_data = outputs.get("itinerary_designer", SubAgentOutput(agent_name="", status="")).data
        itinerary = itin_data.get("itinerary", [])
        days = itin_data.get("days", 0)
        pace = itin_data.get("pace", "balanced")
        summary = (
            f"Designed a {days}-day {pace} itinerary for {ctx.destination}."
            if itinerary
            else "Could not generate itinerary."
        )
        return itinerary, summary

    def _synthesize_budget(
        self,
        outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        budget_data = outputs.get("budget_optimizer", SubAgentOutput(agent_name="", status="")).data
        split = budget_data.get("budget_split", [])
        total = budget_data.get("total_budget", 0)
        summary = (
            f"Optimized budget of INR {total:.0f} across {len(split)} categories."
            if split
            else "Could not optimize budget."
        )
        return split, summary

    def _synthesize_policy(
        self,
        outputs: dict[str, SubAgentOutput],
    ) -> tuple[list[dict[str, Any]], str]:
        topics = outputs.get("policy_advisor", SubAgentOutput(agent_name="", status="")).data.get(
            "policy_topics", []
        )
        summary = (
            f"Prepared guidance on {len(topics)} policy topic(s)."
            if topics
            else "No policy guidance available."
        )
        return topics, summary

    def _synthesize_disruption(
        self,
        outputs: dict[str, SubAgentOutput],
    ) -> tuple[list[dict[str, Any]], str]:
        data = outputs.get("disruption_recovery", SubAgentOutput(agent_name="", status="")).data
        steps = data.get("recovery_steps", [])
        scenario = data.get("scenario", "disruption")
        summary = (
            f"Prepared {scenario} recovery plan with {len(steps)} steps."
            if steps
            else "No recovery plan available."
        )
        return steps, summary

    def _synthesize_discovery(
        self,
        outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        disc = outputs.get("destination_discoverer", SubAgentOutput(agent_name="", status=""))
        destinations = disc.data.get("destinations", [])
        styles = disc.data.get("style_signals_used", [])
        if destinations:
            summary = (
                f"Recommended {len(destinations)} destinations for "
                f"{', '.join(styles) if styles else 'your'} travel style."
            )
            return destinations, summary
        budget_data = outputs.get("budget_optimizer", SubAgentOutput(agent_name="", status="")).data
        split = budget_data.get("budget_split", [])
        summary = (
            "Budget-aware destination recommendations prepared."
            if split
            else "Destination discovery processed."
        )
        return split, summary

    def _synthesize_booking(
        self,
        outputs: dict[str, SubAgentOutput],
        ctx: SubAgentContext,
    ) -> tuple[list[dict[str, Any]], str]:
        policy = outputs.get("policy_advisor", SubAgentOutput(agent_name="", status=""))
        topics = policy.data.get("policy_topics", [])
        steps: list[dict[str, Any]] = [
            {"step": 1, "action": "Ensure goal and plan exist (use travel_list_goals)"},
            {"step": 2, "action": "Simulate and recommend (travel_simulate → travel_recommend)"},
            {"step": 3, "action": "Review policy checks below before confirming"},
            {"step": 4, "action": "Book with explicit confirmation (travel_book --confirm)"},
        ]
        if topics:
            steps.append({"step": 5, "action": f"Policy notes: {topics[0].get('guidance', '')}"})
        summary = (
            "Booking requires explicit confirmation. "
            "Review the policy checklist and confirm when ready."
        )
        return steps, summary

    def shutdown(self) -> None:
        """Shutdown the lane manager and clean up resources."""
        self._lane_manager.shutdown(wait=True)
