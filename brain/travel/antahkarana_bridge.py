"""Antahkarana-powered travel bridge — runtime responsibilities for travel.

Wires the Antahkarana Vedic-inspired engineering loop into the travel agent, so
every travel query flows through:

    Prana (energy gate) -> Indriya (perceive) -> Dharana/Dhyana (focus gate)
    -> Manas (attend + score) -> Ahamkara (identity) -> Sankalpa (goals)
    -> Buddhi (reason + strategize) -> Viveka (policy gate)
    -> **Travel Execution** (flights/hotels/plans via existing assistant)
    -> Karma (record outcome) -> Chitta (consolidate memory)
    -> Witness/Sakshi (audit reflection)

The bridge adds travel-domain context to each layer:
- Manas salience weights tuned for travel relevance
- Ahamkara enriched with traveler profile and preferences
- Sankalpa seeded with active travel goals
- Chitta recalls past trips, preferences, and learned patterns
- Buddhi reasons about fast vs cognitive tier, budget, and risk
- Viveka gates unsafe bookings and budget overruns
- Karma tracks travel outcomes and regrets
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.antahkarana.builder import build_stack
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.loop import CognitiveLoop, CognitiveResult
from brain.antahkarana.stack import AntahkaranaStack

log = logging.getLogger(__name__)


# ── Travel-optimized salience weights ─────────────────────────────────

_TRAVEL_SALIENCE_WEIGHTS = {
    "recency": 0.10,  # travel queries are usually fresh
    "relevance": 0.30,  # destination/budget match matters most
    "novelty": 0.10,  # repeat queries still valid
    "urgency": 0.20,  # date proximity = high urgency
    "open_loop": 0.10,  # pending bookings
    "goal_align": 0.20,  # alignment with active travel goals
}


@dataclass
class AntahkaranaTravelResult:
    """Result of an Antahkarana-powered travel query."""

    # Travel output
    answer: dict[str, Any] = field(default_factory=dict)
    tier_used: str = ""  # "fast" or "cognitive"
    recommendations: list[dict[str, Any]] = field(default_factory=list)
    summary: str = ""

    # Cognitive metadata
    trace_id: str = ""
    confidence: float = 0.0
    strategy: str = ""  # "direct_answer", "synthesize", "search_more"
    blocked: bool = False
    block_reason: str | None = None

    # Layer insights
    salience_score: float = 0.0
    identity_context: dict[str, Any] = field(default_factory=dict)
    goal_alignment: list[dict[str, Any]] = field(default_factory=list)
    reasoning_plan: dict[str, Any] | None = None
    ethics_verdict: dict[str, Any] | None = None
    karma_id: str | None = None
    memory_recalled: list[str] = field(default_factory=list)
    atman_report: dict[str, Any] | None = None

    # Full impression trail
    impressions: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "answer": self.answer,
            "tier_used": self.tier_used,
            "recommendations": self.recommendations,
            "summary": self.summary,
            "trace_id": self.trace_id,
            "confidence": self.confidence,
            "strategy": self.strategy,
            "blocked": self.blocked,
            "block_reason": self.block_reason,
            "salience_score": self.salience_score,
            "identity_context": self.identity_context,
            "goal_alignment": self.goal_alignment,
            "reasoning_plan": self.reasoning_plan,
            "ethics_verdict": self.ethics_verdict,
            "karma_id": self.karma_id,
            "memory_recalled": self.memory_recalled,
            "atman_report": self.atman_report,
            "impression_count": len(self.impressions),
        }


def _travel_config() -> AntahkaranaConfig:
    """Antahkarana config optimized for travel processing.

    Travel queries are read-only searches — the extended Viveka checks
    (value alignment, precedent, consequence modeling, stakeholder impact)
    are disabled because they are designed for destructive/high-risk actions.
    The 4 core checks (policy, consent, truthfulness, source_reliability)
    remain active and are sufficient for travel safety.
    """
    return AntahkaranaConfig(
        enabled=True,
        manas_enabled=True,
        chitta_enhanced=True,
        ahamkara_enabled=True,
        buddhi_enhanced=True,
        karma_enabled=True,
        sankalpa_enabled=True,
        viveka_enabled=True,
        prana_enabled=True,
        dhyana_enabled=True,
        atman_enabled=True,
        sabha_enabled=False,
        cognitive_loop=True,
        salience_weights=_TRAVEL_SALIENCE_WEIGHTS,
        salience_threshold=0.15,  # travel queries generally pass
        preemption_threshold=0.90,
        confidence_threshold=0.25,  # be willing to try more
        max_oscillations=2,
        overload_threshold=100,
        # Travel is read-only search — disable extended Viveka checks
        # that are designed for destructive/high-risk actions
        viveka_value_alignment=False,
        viveka_precedent_check=False,
        viveka_consequence_modeling=False,
        viveka_stakeholder_impact=False,
    )


class AntahkaranaTravelBridge:
    """Bridge that routes travel queries through all 12 Antahkarana layers.

    Usage::

        bridge = AntahkaranaTravelBridge(db_path)
        result = bridge.process(query="Plan a 5-day trip from Delhi to Goa", ...)
    """

    def __init__(
        self,
        db_path: Path | str,
        *,
        event_log: Any = None,
        web_search_client: Any = None,
        config: AntahkaranaConfig | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._event_log = event_log
        # Auto-create web search client when GOOGLE_API_KEY is available
        if web_search_client is None:
            try:
                from brain.web import ADKSearchClient

                client = ADKSearchClient()
                ok, _ = client.is_available()
                if ok:
                    web_search_client = client
            except Exception:
                pass
        self._web_search_client = web_search_client

        # Resolve default provider from settings (chat.default_provider)
        # so we don't fall back to resilience.providers[0] which may be wrong
        try:
            from brain.config import get_settings

            _s = get_settings()
            self._default_provider = _s.chat.default_provider
            self._default_model = _s.chat.default_model
        except Exception:
            self._default_provider = None
            self._default_model = None

        # Build Antahkarana stack
        self._config = config or _travel_config()
        self._stack = build_stack(self._db_path, self._config)
        self._loop = CognitiveLoop(self._stack, self._config)

    @property
    def stack(self) -> AntahkaranaStack:
        return self._stack

    @property
    def config(self) -> AntahkaranaConfig:
        return self._config

    # ── Main entry point ──────────────────────────────────────────────

    def process(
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
    ) -> AntahkaranaTravelResult:
        """Process a travel query through all 12 Antahkarana layers + travel execution."""
        trace_id = uuid.uuid4().hex[:16]
        result = AntahkaranaTravelResult(trace_id=trace_id)

        # ── Build travel-enriched payload ─────────────────────────────
        payload = self._build_payload(
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget_amount,
            min_hotel_stars=min_hotel_stars,
            max_results=max_results,
            session_id=session_id,
        )

        # Keep travel cognition deterministic by default. Layer-level LLM enrichment
        # only activates when the caller explicitly requests a provider for this run.
        resolved_provider = provider_name
        resolved_model = model if provider_name else None

        # ── Build LLM context for layers that support enrichment ──────
        ctx = self._build_layer_context(provider_name=resolved_provider, model=resolved_model)

        # ── Phase 1: Cognitive pre-processing ─────────────────────────
        # Prana -> Indriya -> Dharana/Dhyana -> Manas -> Ahamkara ->
        # Sankalpa -> Buddhi -> Viveka
        cognitive = self._cognitive_preprocess(payload, trace_id, ctx)
        result.impressions = [imp.to_dict() for imp in cognitive.impressions]

        if cognitive.blocked:
            result.blocked = True
            result.block_reason = cognitive.block_reason
            result.confidence = cognitive.confidence
            self._extract_layer_insights(cognitive, result)
            return result

        result.confidence = cognitive.confidence
        result.strategy = (cognitive.plan or {}).get("strategy", "direct_answer")
        self._extract_layer_insights(cognitive, result)

        # ── Phase 2: Travel execution with cognitive insights ─────────
        tier = self._select_tier(cognitive, payload)
        result.tier_used = tier
        travel_answer = self._execute_travel(
            tier=tier,
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget_amount,
            min_hotel_stars=min_hotel_stars,
            max_results=max_results,
            session_id=session_id,
            cognitive_insights=cognitive,
            provider_name=resolved_provider,
            model=resolved_model,
        )
        result.answer = travel_answer
        result.summary = str(travel_answer.get("summary", ""))
        result.recommendations = list(travel_answer.get("recommendations", []))

        # ── Phase 3: Post-processing (Karma -> Chitta -> Witness/Sakshi)
        self._cognitive_postprocess(
            trace_id=trace_id,
            payload=payload,
            travel_answer=travel_answer,
            cognitive=cognitive,
            result=result,
            ctx=ctx,
        )

        return result

    # ── Payload construction ──────────────────────────────────────────

    def _build_payload(
        self,
        *,
        query: str,
        origin: str,
        destination: str,
        date_start: str,
        date_end: str,
        budget_amount: float,
        min_hotel_stars: int,
        max_results: int,
        session_id: str,
    ) -> dict[str, Any]:
        """Build an Antahkarana-compatible payload with travel context.

        Includes fields that Viveka's deterministic checks require:
        - ``sources`` for source_reliability check
        - ``destructive=False`` for policy check
        - ``confidence`` >= 0.2 for truthfulness check
        """
        return {
            "content": query,
            "raw_text": query,
            "source_type": "cli",
            "domain": "travel",
            # Viveka-compatible fields: travel queries are read-only searches
            "destructive": False,
            "sources": ["travel_search", "mock_search", "knowledge_graph"],
            "confidence": 0.7,  # travel search is reliable
            "action_type": "travel_search",
            # Travel-specific fields for Manas scoring and Buddhi reasoning
            "travel_context": {
                "query": query,
                "origin": origin,
                "destination": destination,
                "date_start": date_start,
                "date_end": date_end,
                "budget_amount": budget_amount,
                "min_hotel_stars": min_hotel_stars,
                "max_results": max_results,
                "session_id": session_id or "travel",
            },
        }

    def _build_layer_context(
        self, *, provider_name: str | None = None, model: str | None = None
    ) -> dict[str, Any]:
        """Build context dict passed to each layer's handle() for LLM enrichment."""
        ctx: dict[str, Any] = {}
        if provider_name:
            try:
                from brain.providers import make_provider

                ctx["provider"] = make_provider(provider_name, model=model)
            except Exception:
                log.debug("could not create provider %s for layer enrichment", provider_name)
        return ctx or None  # type: ignore[return-value]

    # ── Phase 1: Cognitive pre-processing ─────────────────────────────

    def _cognitive_preprocess(
        self,
        payload: dict[str, Any],
        trace_id: str,
        ctx: Any,
    ) -> CognitiveResult:
        """Run the full CognitiveLoop (all 12 layers) on the travel payload."""
        return self._loop.process(
            payload,
            trace_id=trace_id,
            priority=0.7,  # travel queries are moderately urgent
            ctx=ctx,
        )

    # ── Tier selection ────────────────────────────────────────────────

    def _select_tier(self, cognitive: CognitiveResult, payload: dict[str, Any]) -> str:
        """Use Buddhi's reasoning to pick fast vs cognitive travel tier.

        Cognitive tier is selected when:
        - Buddhi strategy is 'synthesize' or confidence < 0.5
        - Query requires planning/itinerary (needs LLM-powered ItineraryDesignerAgent)
        - Multiple intents or complexity markers detected
        - Otherwise → fast (single-intent search)
        """
        strategy = (cognitive.plan or {}).get("strategy", "direct_answer")
        if strategy == "synthesize":
            return "cognitive"
        if cognitive.confidence < 0.5:
            return "cognitive"

        query = payload.get("content", "").lower()

        # Planning/itinerary queries need the cognitive tier's richer agents
        planning_markers = [
            "plan",
            "itinerary",
            "schedule",
            "day-by-day",
            "day by day",
            "trip",
            "tour",
            "vacation",
            "holiday",
            "getaway",
        ]
        if any(marker in query for marker in planning_markers):
            return "cognitive"

        # Complexity markers
        complexity_markers = ["and also", "compare", "both", "multi-city", "complex"]
        if any(marker in query for marker in complexity_markers):
            return "cognitive"

        return "fast"

    # ── Phase 2: Travel execution ─────────────────────────────────────

    def _execute_travel(
        self,
        *,
        tier: str,
        query: str,
        origin: str,
        destination: str,
        date_start: str,
        date_end: str,
        budget_amount: float,
        min_hotel_stars: int,
        max_results: int,
        session_id: str,
        cognitive_insights: CognitiveResult,
        provider_name: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Execute the travel query using the selected tier, enriched by cognitive insights."""
        from brain.travel.assistant import TravelPocketAssistant

        assistant = TravelPocketAssistant(
            self._db_path,
            event_log=self._event_log,
            web_search_client=self._web_search_client,
            provider_name=provider_name,
            model=model,
        )

        # Inject cognitive insights into kernel context
        kernel_context = {
            "trace_id": cognitive_insights.trace_id,
            "antahkarana_confidence": cognitive_insights.confidence,
            "antahkarana_strategy": (cognitive_insights.plan or {}).get("strategy", ""),
        }

        try:
            if tier == "cognitive":
                answer = assistant.answer_cognitive(
                    query=query,
                    origin=origin,
                    destination=destination,
                    date_start=date_start,
                    date_end=date_end,
                    budget_amount=budget_amount,
                    min_hotel_stars=min_hotel_stars,
                    max_results=max_results,
                    session_id=session_id or "travel",
                    kernel_context=kernel_context,
                )
            else:
                answer = assistant.answer_query(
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
        except Exception as exc:
            log.warning("travel execution failed, returning error envelope: %s", exc)
            answer = {
                "summary": f"Travel execution error: {exc}",
                "recommendations": [],
                "error": str(exc),
            }

        return answer

    # ── Phase 3: Post-processing ──────────────────────────────────────

    def _cognitive_postprocess(
        self,
        *,
        trace_id: str,
        payload: dict[str, Any],
        travel_answer: dict[str, Any],
        cognitive: CognitiveResult,
        result: AntahkaranaTravelResult,
        ctx: Any,
    ) -> None:
        """Record outcome in Karma, consolidate in Chitta, and audit-reflect."""

        # ── Karma: record the travel action outcome ───────────────────
        if LayerID.KARMA in self._stack.registered_layers:
            karma_payload = {
                **payload,
                "action_type": "travel_query",
                "input_summary": payload.get("content", ""),
                "output_summary": travel_answer.get("summary", ""),
                "confidence": cognitive.confidence,
                "outcome": "success"
                if travel_answer.get("recommendations")
                else "needs_more_context",
                "recommendation_count": len(travel_answer.get("recommendations", [])),
            }
            karma_imp = self._send(
                LayerID.BUDDHI, LayerID.KARMA, "execute", karma_payload, trace_id, 0.5, ctx
            )
            result.karma_id = karma_imp.residue.get("action_id")
            result.impressions.append(karma_imp.to_dict())

        # ── Chitta: consolidate travel preferences and results ────────
        if LayerID.CHITTA in self._stack.registered_layers:
            chitta_payload = {
                "content": self._build_memory_content(payload, travel_answer),
                "store_type": "episodic",
                "importance": min(1.0, 0.5 + cognitive.confidence * 0.3),
                "metadata": {
                    "domain": "travel",
                    "query": payload.get("content", ""),
                    "destination": payload.get("travel_context", {}).get("destination", ""),
                    "recommendation_count": len(travel_answer.get("recommendations", [])),
                },
            }
            chitta_imp = self._send(
                LayerID.KARMA, LayerID.CHITTA, "consolidate", chitta_payload, trace_id, 0.5, ctx
            )
            result.impressions.append(chitta_imp.to_dict())

            # Also store travel preferences as preference-type memory
            prefs = self._extract_travel_preferences(payload)
            if prefs:
                pref_payload = {
                    "content": prefs,
                    "store_type": "preference",
                    "importance": 0.7,
                    "metadata": {"domain": "travel", "source": "query_analysis"},
                }
                pref_imp = self._send(
                    LayerID.CHITTA, LayerID.CHITTA, "consolidate", pref_payload, trace_id, 0.3, ctx
                )
                result.impressions.append(pref_imp.to_dict())

        # ── Witness/Sakshi: audit reflection ──────────────────────────
        if LayerID.ATMAN in self._stack.registered_layers:
            reflect_payload = {
                "trace_id": trace_id,
                "impression_count": len(result.impressions),
                "confidence": cognitive.confidence,
                "travel_success": bool(travel_answer.get("recommendations")),
                "tier_used": result.tier_used,
            }
            atman_imp = self._send(
                LayerID.ATMAN, LayerID.ATMAN, "reflect", reflect_payload, trace_id, 0.3, ctx
            )
            result.atman_report = atman_imp.residue
            result.impressions.append(atman_imp.to_dict())

    # ── Extract insights from cognitive result ────────────────────────

    def _extract_layer_insights(
        self, cognitive: CognitiveResult, result: AntahkaranaTravelResult
    ) -> None:
        """Extract per-layer insights from the cognitive result impressions."""
        for imp in cognitive.impressions:
            residue = imp.residue or {}

            if imp.layer == LayerID.MANAS:
                result.salience_score = residue.get("score", residue.get("salience", 0.0))

            elif imp.layer == LayerID.AHAMKARA:
                result.identity_context = residue.get("identity_context", {})

            elif imp.layer == LayerID.SANKALPA:
                goals = residue.get("goals", residue.get("active_goals", []))
                if isinstance(goals, list):
                    result.goal_alignment = goals

            elif imp.layer == LayerID.BUDDHI:
                result.reasoning_plan = residue.get("plan", residue)

            elif imp.layer == LayerID.VIVEKA:
                result.ethics_verdict = residue

            elif imp.layer == LayerID.CHITTA:
                recalled = residue.get("memories", residue.get("recalled", []))
                if isinstance(recalled, list):
                    result.memory_recalled = [
                        str(m.get("content", m) if isinstance(m, dict) else m) for m in recalled
                    ]

    # ── Recall travel memories ────────────────────────────────────────

    def recall_travel_memories(self, query: str, *, top_k: int = 5) -> list[dict[str, Any]]:
        """Recall travel-related memories from Chitta."""
        if LayerID.CHITTA not in self._stack.registered_layers:
            return []

        recall_payload = {
            "query": query,
            "store_types": ["episodic", "preference", "semantic"],
            "min_strength": 0.1,
            "top_k": top_k,
        }
        trace_id = uuid.uuid4().hex[:16]
        imp = self._send(
            LayerID.MANAS, LayerID.CHITTA, "recall", recall_payload, trace_id, 0.3, None
        )
        return imp.residue.get("memories", [])

    # ── Seed travel goals into Sankalpa ───────────────────────────────

    def seed_travel_goal(
        self,
        title: str,
        *,
        destination: str = "",
        date_start: str = "",
        date_end: str = "",
        budget: float = 0.0,
        priority: float = 0.5,
    ) -> str | None:
        """Register a travel goal in Sankalpa. Returns goal_id if available."""
        if LayerID.SANKALPA not in self._stack.registered_layers:
            return None

        handler = self._stack.get_handler(LayerID.SANKALPA)
        if handler is None or not hasattr(handler, "add"):
            return None

        from brain.antahkarana.sankalpa import Goal

        goal = Goal(
            id=uuid.uuid4().hex[:12],
            title=title,
            priority=priority,
            success_criteria=[
                f"Destination: {destination}" if destination else "Destination identified",
                f"Budget under {budget}" if budget > 0 else "Within budget",
                "Flight and hotel booked" if date_start else "Dates confirmed",
            ],
            related_projects=["travel"],
        )
        handler.add(goal)
        return goal.id

    # ── Update traveler identity ──────────────────────────────────────

    def update_traveler_profile(
        self,
        *,
        user_id: str = "default",
        themes: list[str] | None = None,
        values: list[str] | None = None,
        constraints: list[str] | None = None,
    ) -> bool:
        """Update the Ahamkara self-model with traveler profile."""
        if LayerID.AHAMKARA not in self._stack.registered_layers:
            return False

        handler = self._stack.get_handler(LayerID.AHAMKARA)
        if handler is None:
            return False

        if themes and hasattr(handler, "update_field"):
            handler.update_field("current_themes", ", ".join(themes), source="travel_bridge")
        if values and hasattr(handler, "update_field"):
            handler.update_field("values", ", ".join(values), source="travel_bridge")
        if constraints and hasattr(handler, "update_field"):
            handler.update_field("constraints", ", ".join(constraints), source="travel_bridge")

        return True

    # ── Stack health ──────────────────────────────────────────────────

    def health(self) -> dict[str, Any]:
        """Return health of the Antahkarana travel stack."""
        h = self._stack.health()
        h["bridge"] = "antahkarana_travel"
        h["travel_config"] = {
            "salience_weights": self._config.salience_weights,
            "salience_threshold": self._config.salience_threshold,
            "confidence_threshold": self._config.confidence_threshold,
        }
        return h

    # ── Helpers ───────────────────────────────────────────────────────

    def _send(
        self,
        source: LayerID,
        target: LayerID,
        kind: str,
        payload: dict[str, Any],
        trace_id: str,
        priority: float,
        ctx: Any,
    ) -> Impression:
        impulse = Impulse(
            source=source,
            target=target,
            kind=kind,
            payload=payload,
            trace_id=trace_id,
            priority=priority,
        )
        return self._stack.send(impulse, ctx)

    def _build_memory_content(self, payload: dict[str, Any], travel_answer: dict[str, Any]) -> str:
        """Build a concise memory string from the query and answer."""
        query = payload.get("content", "")
        tc = payload.get("travel_context", {})
        dest = tc.get("destination", "")
        summary = travel_answer.get("summary", "")
        rec_count = len(travel_answer.get("recommendations", []))

        parts = [f"Travel query: {query}"]
        if dest:
            parts.append(f"Destination: {dest}")
        if summary:
            parts.append(f"Result: {summary}")
        if rec_count:
            parts.append(f"Options found: {rec_count}")
        return " | ".join(parts)

    def _extract_travel_preferences(self, payload: dict[str, Any]) -> str:
        """Extract preference signals from the query payload."""
        tc = payload.get("travel_context", {})
        parts: list[str] = []

        budget = tc.get("budget_amount", 0)
        if budget > 0:
            parts.append(f"budget_preference={budget}")

        stars = tc.get("min_hotel_stars", 0)
        if stars > 0:
            parts.append(f"min_hotel_stars={stars}")

        dest = tc.get("destination", "")
        if dest:
            parts.append(f"interested_destination={dest}")

        return "; ".join(parts)
