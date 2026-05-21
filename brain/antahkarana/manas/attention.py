"""Manas — AttentionRouter.

The core LayerHandler for the Manas (attention / routing) layer.
Scores incoming impulses for salience, manages focus, and routes
interrupts — all deterministically, no LLM.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.db import get_connection
from brain.antahkarana.manas.focus import FocusObject
from brain.antahkarana.manas.interrupt import InterruptQueue
from brain.antahkarana.manas.salience import SalienceScorer
from brain.antahkarana.manas.working_memory import WorkingMemory
from brain.antahkarana.prompting import complete_json_prompt


class AttentionRouter:
    """Manas attention layer — scores, filters, and focuses impulses."""

    layer_id: LayerID = LayerID.MANAS

    def __init__(
        self,
        config: AntahkaranaConfig,
        salience_scorer: SalienceScorer,
        focus: FocusObject,
        interrupt_queue: InterruptQueue,
        working_memory: WorkingMemory,
        db_path: Path | str | None = None,
        *,
        chitta_store: Any | None = None,
        self_model_layer: Any | None = None,
        goal_registry: Any | None = None,
    ) -> None:
        self._config = config
        self._scorer = salience_scorer
        self._focus = focus
        self._interrupt = interrupt_queue
        self._working_memory = working_memory
        self._db_path = str(db_path) if db_path else None
        self._chitta_store = chitta_store
        self._self_model_layer = self_model_layer
        self._goal_registry = goal_registry

    @property
    def scorer(self) -> SalienceScorer:
        return self._scorer

    @property
    def focus(self) -> FocusObject:
        return self._focus

    @property
    def interrupt_queue(self) -> InterruptQueue:
        return self._interrupt

    @property
    def working_memory(self) -> WorkingMemory:
        return self._working_memory

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Score the impulse and route it (accept / defer / interrupt)."""
        self_model = self._resolve_self_model(ctx)
        goals = self._resolve_goals(ctx)
        budget_tokens = self._resolve_budget(ctx)

        score_details = self._scorer.score_details(
            impulse,
            self_model=self_model,
            goals=goals,
        )
        salience = score_details["final"]

        # Slice 5: goal-directed attention steering — boost for goal-aligned impulses
        goal_boost = self._goal_attention_boost(impulse)
        if goal_boost > 0.0:
            salience = min(1.0, salience + goal_boost)
            score_details["goal_steering_boost"] = goal_boost
            score_details["final"] = salience

        # Witness/Sakshi narrative — boost for impulses the audit layer flagged
        # as relevant.
        narrative_boost = self._narrative_boost(impulse)
        if narrative_boost > 0.0:
            salience = min(1.0, salience + narrative_boost)
            score_details["narrative_boost"] = narrative_boost
            score_details["final"] = salience

        # Gap #6: decision history salience — query rejection/regret stats
        decision_signal = self._resolve_decision_salience(impulse, ctx)

        prompt_invocation = complete_json_prompt(
            "antahkarana.manas.attention",
            variables={
                "impulse_content": str(
                    impulse.payload.get("content") or impulse.payload.get("raw_text") or ""
                ),
                "priority": f"{impulse.priority:.2f}",
                "current_focus": str(
                    self._focus.current.payload.get("content")
                    or self._focus.current.payload.get("raw_text")
                    or ""
                )
                if self._focus.current
                else "none",
                "active_goals": ", ".join(goals) if goals else "none",
                "identity_themes": ", ".join(getattr(self_model, "current_themes", []) or [])
                or "none",
                "deterministic_score": f"{salience:.4f}",
                "decision_history_signal": decision_signal,
            },
            ctx=ctx,
        )
        prompt_response = prompt_invocation.response or {}
        adjustment = max(
            -0.2,
            min(0.2, float(prompt_response.get("salience_adjustment", 0.0) or 0.0)),
        )
        salience = min(1.0, max(0.0, salience + adjustment))
        score_details["llm_adjustment"] = adjustment
        score_details["final"] = salience
        previous_focus = self._focus.current
        previous_focus_id = previous_focus.impulse_id if previous_focus is not None else None

        # Determine outcome.
        if salience < self._config.salience_threshold:
            outcome = "deferred"
        elif (
            previous_focus is not None
            and previous_focus.impulse_id != impulse.impulse_id
            and self._interrupt.push(impulse, salience)
        ):
            outcome = "interrupt"
        else:
            self._focus.update(impulse, salience)
            outcome = "accepted"
            self._log_focus_transition(
                impulse=impulse,
                score=salience,
                displaced_by=None if previous_focus_id == impulse.impulse_id else previous_focus_id,
            )

        # Persist salience log.
        self._log_salience(impulse, score_details, outcome)

        working_context = self._working_memory.assemble(
            self._focus.current if outcome != "deferred" else impulse,
            focus_score=salience,
            chitta=self._resolve_chitta(ctx),
            self_model=self_model,
            goals=goals,
            budget_tokens=budget_tokens,
        )

        # Predictive context loading — pre-fetch anticipated context
        predicted_items = self._predictive_load(impulse, ctx)

        # Build residue.
        residue: dict[str, Any] = {
            "attention_state": outcome,
            "predicted_context": predicted_items,
            "salience": round(salience, 4),
            "score": round(salience, 4),
            "salience_signals": {key: round(value, 4) for key, value in score_details.items()},
            "threshold": self._config.salience_threshold,
            "focus": self._focus.to_dict(),
            "context_items": working_context.context_items,
            "working_memory": working_context.to_dict(),
            "sources": working_context.sources,
            "identity_context": working_context.identity_context,
            "active_goals": working_context.active_goals,
            "goal_alignment": round(score_details.get("goal_align", 0.0), 4),
            "memory_hits": working_context.memory_hits,
            "llm_reasoning": prompt_response.get("reasoning"),
            "focus_suggestion": prompt_response.get("focus_suggestion"),
            "recommended_action": prompt_response.get("recommended_action"),
            "prompt_id": prompt_invocation.prompt_id,
            "prompt_render_hash": prompt_invocation.render_hash,
        }

        confidence = salience  # use salience as confidence proxy

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=LayerID.MANAS,
            outcome=outcome,
            residue=residue,
            confidence=confidence,
        )

    def health(self) -> dict[str, Any]:
        """Return layer health snapshot."""
        return {
            "layer": self.layer_id.value,
            "enabled": self._config.manas_enabled,
            "focus": self._focus.to_dict(),
            "pending_interrupts": self._interrupt.pending_count(),
            "salience_threshold": self._config.salience_threshold,
            "preemption_threshold": self._config.preemption_threshold,
            "working_memory_items": len(self._working_memory.history[-1].context_items)
            if self._working_memory.history
            else 0,
        }

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def from_config(
        cls,
        config: AntahkaranaConfig,
        db_path: Path | str | None = None,
        *,
        chitta_store: Any | None = None,
        self_model_layer: Any | None = None,
        goal_registry: Any | None = None,
    ) -> AttentionRouter:
        """Convenience factory that wires up sub-components from config."""
        scorer = SalienceScorer(weights=config.salience_weights)
        focus = FocusObject()
        interrupt_q = InterruptQueue(preemption_threshold=config.preemption_threshold)
        working_memory = WorkingMemory()
        return cls(
            config,
            scorer,
            focus,
            interrupt_q,
            working_memory,
            db_path=db_path,
            chitta_store=chitta_store,
            self_model_layer=self_model_layer,
            goal_registry=goal_registry,
        )

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------

    def _log_salience(self, impulse: Impulse, scores: dict[str, float], outcome: str) -> None:
        """Write a row to manas_salience_log (best-effort, no-throw)."""
        if not self._db_path:
            return
        try:
            with get_connection(self._db_path) as conn:
                conn.execute(
                    "INSERT INTO manas_salience_log (id, impulse_id, scores_json, final_score, outcome) "  # noqa: E501
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        uuid.uuid4().hex[:16],
                        impulse.impulse_id,
                        json.dumps({k: round(v, 4) for k, v in scores.items()}),
                        round(scores.get("final", 0.0), 4),
                        outcome,
                    ),
                )
                conn.commit()
        except Exception:
            pass  # best-effort logging — don't break the pipeline

    def _log_focus_transition(
        self,
        *,
        impulse: Impulse,
        score: float,
        displaced_by: str | None,
    ) -> None:
        if not self._db_path:
            return
        try:
            with get_connection(self._db_path) as conn:
                conn.execute(
                    "INSERT INTO manas_focus_history (id, impulse_id, score, started_at, displaced_by) "  # noqa: E501
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        uuid.uuid4().hex[:16],
                        impulse.impulse_id,
                        round(score, 4),
                        datetime.now(timezone.utc).isoformat(),
                        displaced_by,
                    ),
                )
                conn.commit()
        except Exception:
            pass

    def _resolve_self_model(self, ctx: Any) -> Any | None:
        if isinstance(ctx, dict) and ctx.get("self_model") is not None:
            return ctx["self_model"]
        if self._self_model_layer is not None:
            return getattr(self._self_model_layer, "self_model", None)
        return None

    def _resolve_goals(self, ctx: Any) -> list[str]:
        if isinstance(ctx, dict) and ctx.get("goals") is not None:
            supplied = ctx["goals"]
            return [str(goal) for goal in supplied]
        if self._goal_registry is None or not hasattr(self._goal_registry, "active_goals"):
            return []
        return [goal.title for goal in self._goal_registry.active_goals()]

    def _resolve_chitta(self, ctx: Any) -> Any | None:
        if isinstance(ctx, dict) and ctx.get("chitta") is not None:
            return ctx["chitta"]
        return self._chitta_store

    def _resolve_budget(self, ctx: Any) -> int:
        if isinstance(ctx, dict):
            for key in ("budget_tokens", "max_prompt_tokens"):
                value = ctx.get(key)
                if isinstance(value, int) and value > 0:
                    return value
        return 1200

    def _predictive_load(self, impulse: Any, ctx: Any) -> list[dict]:
        """Pre-load predicted context items based on current focus trajectory."""
        if not self._config.manas_predictive_enabled:
            return []

        chitta = self._resolve_chitta(ctx)
        if chitta is None:
            return []

        decision_store = ctx.get("decision_store") if isinstance(ctx, dict) else None

        try:
            from brain.antahkarana.manas.prediction import PredictiveContextLoader

            loader = PredictiveContextLoader(
                self._config,
                max_predicted=self._config.manas_predictive_max_items,
            )
            return loader.preload(impulse, chitta, decision_store=decision_store)
        except Exception:
            return []

    def _resolve_decision_salience(self, impulse: Any, ctx: Any) -> str:
        """Return a short natural-language signal about past decision outcomes.

        Gap #6 — feeds decision history into the Manas attention LLM prompt
        so the model can adjust salience based on historical regret/rejection.
        """
        decision_store = None
        if isinstance(ctx, dict):
            decision_store = ctx.get("decision_store")
        if decision_store is None:
            return "no decision history available"

        action_type = str(
            impulse.payload.get("action_type")
            or impulse.payload.get("decision")
            or impulse.payload.get("content", "")[:60]
        ).strip()
        if not action_type:
            return "no action type to look up"

        try:
            records = decision_store.query(strategy=action_type, limit=20)
        except Exception:
            return "decision history unavailable"

        if not records:
            return f"no past decisions for '{action_type}'"

        total = len(records)
        rejected = sum(1 for r in records if str(r.get("status", "")).upper() == "REJECTED")
        regrets = sum(1 for r in records if r.get("regret_check"))
        avg_conf = sum(float(r.get("confidence", 0.5)) for r in records) / total

        return (
            f"past_decisions={total} rejected={rejected} "
            f"regrets={regrets} avg_confidence={avg_conf:.2f}"
        )

    def _narrative_boost(self, impulse: Any) -> float:
        """Bounded salience boost from current Witness/Sakshi narrative priors."""
        if not self._config.atman_narrative_enabled:
            return 0.0
        priors = impulse.payload.get("self_narrative_priors")
        if priors is None:
            envelope = impulse.payload.get("self_narrative") or {}
            priors = envelope.get("priors") if isinstance(envelope, dict) else None
        if not priors:
            return 0.0
        text = " ".join(
            [
                str(impulse.payload.get("content") or ""),
                str(impulse.payload.get("raw_text") or ""),
                str(impulse.payload.get("query") or ""),
            ]
        )
        try:
            from brain.antahkarana.atman.narrative import compute_narrative_boost

            return compute_narrative_boost(
                text,
                priors,
                max_boost=self._config.atman_narrative_max_prior_boost,
            )
        except Exception:
            return 0.0

    def _goal_attention_boost(self, impulse: Any) -> float:
        """Compute Sankalpa-driven salience boost for goal-aligned impulses (Slice 5)."""
        if not self._config.sankalpa_attention_steering_enabled:
            return 0.0
        if self._goal_registry is None:
            return 0.0
        try:
            from brain.antahkarana.sankalpa.attention_steering import GoalAttentionSteerer

            steerer = GoalAttentionSteerer(
                self._goal_registry,
                self._config,
                max_boost=self._config.sankalpa_steering_max_boost,
            )
            return steerer.compute_boost(impulse)
        except Exception:
            return 0.0
