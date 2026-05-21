"""Cognitive Loop — Shravana-Manana-Nididhyasana.

The living loop that turns information into wisdom:

    Shravana      = capture and perceive  (Indriya)
    Manana        = attend, reason, judge  (Manas → Buddhi, with Ahamkara + Chitta)
    Nididhyasana  = consolidate into memory and update behavior  (Karma → Chitta)

Every input flows:  perceive → attend → reason → gate → act → consolidate → reflect
With Manas↔Buddhi oscillation when confidence is low (sankalpa-vikalpa).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Guna, Impression, Impulse, LayerID
from brain.antahkarana.stack import AntahkaranaStack

if TYPE_CHECKING:
    from brain.antahkarana.ahamkara.capability_tracker import CapabilityReport
    from brain.antahkarana.autotune import TuneReport
    from brain.antahkarana.chitta.consolidation_pipeline import ConsolidationResult
    from brain.antahkarana.chitta.forgetting import ForgetReport
    from brain.antahkarana.chitta.pattern_detector import PatternReport
    from brain.antahkarana.gap_detector import GapReport
    from brain.antahkarana.karma.replay import ReplayResult
    from brain.antahkarana.prana.load_balancer import LoadBalanceReport
    from brain.antahkarana.tracer import CausalChain

log = logging.getLogger(__name__)


@dataclass
class CognitiveResult:
    """Result of processing one input through the full cognitive loop."""

    answer: str | None = None
    confidence: float = 0.0
    plan: dict[str, Any] | None = None
    karma_id: str | None = None
    blocked: bool = False
    block_reason: str | None = None
    trace_id: str = ""
    impressions: list[Impression] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "answer": self.answer,
            "confidence": self.confidence,
            "plan": self.plan,
            "karma_id": self.karma_id,
            "blocked": self.blocked,
            "block_reason": self.block_reason,
            "trace_id": self.trace_id,
            "impression_count": len(self.impressions),
        }


class CognitiveLoop:
    """The Antahkarana runtime responsibility loop.

    Orchestrates the canonical flow through the Antahkarana Stack:
        Indriya -> Manas -> Buddhi -> Witness/Sakshi(decide)
        -> Viveka -> Karma -> Chitta -> Witness/Sakshi(reflect)
    With Manas↔Buddhi oscillation for low-confidence situations.

    The historical ``atman_decide`` step is gated by
    ``config.atman_decide_enabled``. When enabled, Buddhi's plan is reviewed by
    the Witness/Sakshi audit layer. The code keeps compatibility field names
    such as ``moksha_index`` while exposing operator-facing aliases such as
    ``detachment_index`` and ``clarity_threshold_reached``.
    """

    def __init__(self, stack: AntahkaranaStack, config: AntahkaranaConfig | None = None):
        self.stack = stack
        self.config = config or stack.config
        self._loop_count = 0
        self._narrator: Any | None = None
        self._calibration_tracker: Any | None = None

    def process(
        self,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        priority: float = 0.5,
        ctx: Any = None,
    ) -> CognitiveResult:
        """Run a single input through the full cognitive loop."""
        trace_id = trace_id or uuid.uuid4().hex[:16]
        result = CognitiveResult(trace_id=trace_id)
        current_payload = dict(payload)

        ctx = self._enrich_ctx(ctx)

        # ── Witness/Sakshi narrative — prime the loop with prior audit state ─
        self._inject_self_narrative(current_payload)

        prana_percentage = 1.0
        prana_critical = False

        # ── 0. PRANA — Energy gate ──────────────────────────────────
        if LayerID.PRANA in self.stack.registered_layers:
            prana_manager = self.stack.get_handler(LayerID.PRANA)
            if hasattr(prana_manager, "get_prana_percentage"):
                prana_percentage = prana_manager.get_prana_percentage()
                prana_critical = prana_percentage < 0.2

            # Inject prana info so subsequent layers can shed load
            current_payload["prana_percentage"] = prana_percentage
            current_payload["prana_critical"] = prana_critical

            energy = self._send(
                LayerID.PRANA,
                LayerID.PRANA,
                "energy_check",
                current_payload,
                trace_id,
                priority,
                ctx,
            )
            result.impressions.append(energy)
            if energy.outcome == "deferred":
                result.blocked = True
                result.block_reason = str(energy.residue.get("reason", "prana gate blocked"))
                return result
            if energy.residue:
                current_payload = {**current_payload, **energy.residue}

        # ── 1. SHRAVANA — Perception (Indriya) ──────────────────────
        percept = self._send(
            LayerID.INDRIYA, LayerID.INDRIYA, "percept", current_payload, trace_id, priority, ctx
        )
        result.impressions.append(percept)
        if percept.residue:
            current_payload = {**current_payload, **percept.residue}

        # ── 1b. DHYANA — Focus gate ─────────────────────────────────
        if LayerID.DHYANA in self.stack.registered_layers:
            focus_gate = self._send(
                LayerID.INDRIYA,
                LayerID.DHYANA,
                "focus_gate",
                current_payload,
                trace_id,
                priority,
                ctx,
            )
            result.impressions.append(focus_gate)
            if focus_gate.outcome == "deferred":
                result.blocked = True
                result.block_reason = str(focus_gate.residue.get("reason", "dhyana blocked"))
                return result
            if focus_gate.residue:
                current_payload = {**current_payload, **focus_gate.residue}

        # ── 2. MANANA — Attention (Manas) ───────────────────────────
        attended = self._send(
            LayerID.INDRIYA, LayerID.MANAS, "attended", current_payload, trace_id, priority, ctx
        )
        result.impressions.append(attended)
        if attended.residue:
            current_payload = {**current_payload, **attended.residue}

        # If Manas deferred (below salience threshold), return early
        if attended.outcome == "deferred":
            result.confidence = attended.residue.get("score", 0.0)
            result.answer = None
            return result

        # ── 2b. Ahamkara enrichment ─────────────────────────────────
        # Skip under critical Prana (load-shedding)
        if LayerID.AHAMKARA in self.stack.registered_layers and not prana_critical:
            identity = self._send(
                LayerID.MANAS, LayerID.AHAMKARA, "enrich", current_payload, trace_id, priority, ctx
            )
            result.impressions.append(identity)
            if identity.residue:
                current_payload = {**current_payload, **identity.residue}

        # ── 2c. Sankalpa enrichment ─────────────────────────────────
        if LayerID.SANKALPA in self.stack.registered_layers:
            intention = self._send(
                LayerID.MANAS, LayerID.SANKALPA, "align", current_payload, trace_id, priority, ctx
            )
            result.impressions.append(intention)
            if intention.residue:
                current_payload = {**current_payload, **intention.residue}

        # ── 2d. Karma pending-action enrichment ─────────────────────
        if LayerID.KARMA in self.stack.registered_layers:
            karma_handler = self.stack.get_handler(LayerID.KARMA)
            if karma_handler is not None and hasattr(karma_handler, "get_pending_actions"):
                try:
                    pending_actions = karma_handler.get_pending_actions(limit=5)
                    current_payload["pending_actions"] = [
                        {
                            "id": getattr(action, "id", ""),
                            "description": getattr(action, "description", ""),
                            "source": getattr(action, "source", ""),
                            "due_date": getattr(action, "due_date", None),
                            "goal_id": getattr(action, "goal_id", None),
                        }
                        for action in pending_actions
                    ]
                except Exception:
                    pass

        # ── 3. MANANA — Reasoning (Buddhi) with oscillation ─────────
        judgment = self._send(
            LayerID.MANAS, LayerID.BUDDHI, "reason", current_payload, trace_id, priority, ctx
        )
        result.impressions.append(judgment)

        # Manas↔Buddhi oscillation (sankalpa-vikalpa)
        oscillations = 0
        while judgment.outcome == "deferred" and oscillations < self.config.max_oscillations:
            oscillations += 1
            log.debug("oscillation %d: Buddhi deferred, refining attention", oscillations)

            # Back to Manas for refined attention
            refine_payload = {
                **current_payload,
                **(judgment.residue or {}),
                "refinement": oscillations,
            }
            refined = self._send(
                LayerID.BUDDHI,
                LayerID.MANAS,
                "refine_attention",
                refine_payload,
                trace_id,
                priority,
                ctx,
            )
            result.impressions.append(refined)
            if refined.residue:
                current_payload = {**current_payload, **refined.residue}

            # Back to Buddhi with refined context
            judgment = self._send(
                LayerID.MANAS, LayerID.BUDDHI, "reason", current_payload, trace_id, priority, ctx
            )
            result.impressions.append(judgment)

        if judgment.residue:
            current_payload = {**current_payload, **judgment.residue}

        result.confidence = judgment.residue.get("confidence", judgment.confidence)
        result.plan = judgment.residue.get("plan")

        # Propagate oscillation count so BhavaMonitor can read it
        current_payload["oscillation_count"] = oscillations

        # ── 3a. WITNESS/SAKSHI — audit Buddhi's proposal ─────────────
        # Compatibility note: this branch still uses LayerID.ATMAN and
        # atman_* config names, but operator-facing semantics are a witness
        # audit gate, not a claim about machine consciousness.
        if self.config.atman_decide_enabled and LayerID.ATMAN in self.stack.registered_layers:
            decide_payload = {
                **current_payload,
                "plan": result.plan,
                "confidence": result.confidence,
                "trace_id": trace_id,
            }
            decision = self._send(
                LayerID.BUDDHI,
                LayerID.ATMAN,
                "decide",
                decide_payload,
                trace_id,
                priority,
                ctx,
            )
            result.impressions.append(decision)
            if decision.outcome == "rejected":
                result.blocked = True
                result.block_reason = str(
                    decision.residue.get("veto_reason", "witness audit vetoed")
                )
                return result
            if decision.residue:
                # Surface ratified state to all downstream layers
                ratified_plan = decision.residue.get("ratified_plan")
                if ratified_plan is not None:
                    result.plan = ratified_plan
                    current_payload["plan"] = ratified_plan
                ratified_conf = decision.residue.get("ratified_confidence")
                if ratified_conf is not None:
                    result.confidence = float(ratified_conf)
                    current_payload["confidence"] = float(ratified_conf)
                current_payload["chitta_vritti_pull"] = decision.residue.get(
                    "chitta_vritti_pull", 0.0
                )
                current_payload["vritti_bound"] = decision.residue.get("vritti_bound", False)
                current_payload["atman_ratified"] = True
                current_payload["witness_ratified"] = True

        # ── 3b. BHAVA MONITOR — functional state gate ────────────────
        if LayerID.BHAVA_MONITOR in self.stack.registered_layers:
            bhava = self._send(
                LayerID.BUDDHI,
                LayerID.BHAVA_MONITOR,
                "state_check",
                current_payload,
                trace_id,
                priority,
                ctx,
            )
            result.impressions.append(bhava)
            if bhava.outcome == "rejected":
                result.blocked = True
                result.block_reason = str(
                    bhava.residue.get("bhava_gate_reason", "functional state hard gate triggered")
                )
                # Surface recovery instruction in answer so caller can act on it
                result.answer = bhava.residue.get("recovery_instruction")
                return result
            if bhava.residue:
                current_payload = {**current_payload, **bhava.residue}

        # ── 4. VIVEKA gate — should we act? ─────────────────────────
        if LayerID.VIVEKA in self.stack.registered_layers:
            ethics = self._send(
                LayerID.BUDDHI,
                LayerID.VIVEKA,
                "action_proposal",
                current_payload,
                trace_id,
                priority,
                ctx,
            )
            result.impressions.append(ethics)
            if ethics.outcome == "rejected":
                result.blocked = True
                result.block_reason = str(ethics.residue.get("concerns", "ethics gate blocked"))
                return result

        # ── 4b. SABHA Deliberation ──────────────────────────────────
        # Skip under critical Prana (load-shedding)
        if LayerID.SABHA in self.stack.registered_layers and not prana_critical:
            sabha = self._send(
                LayerID.BUDDHI,
                LayerID.SABHA,
                "deliberate",
                current_payload,
                trace_id,
                priority,
                ctx,
            )
            result.impressions.append(sabha)
            if sabha.outcome == "rejected":
                result.blocked = True
                result.block_reason = "sabha rejected action via consensus"
                return result
            if sabha.residue:
                current_payload = {**current_payload, **sabha.residue}

        # ── 5. NIDIDHYASANA — Execute + Record (Karma) ─────────────
        if LayerID.KARMA in self.stack.registered_layers:
            action = self._send(
                LayerID.BUDDHI, LayerID.KARMA, "execute", current_payload, trace_id, priority, ctx
            )
            result.impressions.append(action)
            result.karma_id = action.residue.get("action_id")
            if action.residue:
                current_payload = {**current_payload, **action.residue}

            # ── 5b. NIDIDHYASANA — Chittashuddhi (Purify Past Karma) ───
            purify = self._send(
                LayerID.KARMA, LayerID.KARMA, "purify", current_payload, trace_id, priority, ctx
            )
            result.impressions.append(purify)

        # ── 6. NIDIDHYASANA — Consolidate into Chitta ──────────────
        if LayerID.CHITTA in self.stack.registered_layers:
            consolidate = self._send(
                LayerID.KARMA,
                LayerID.CHITTA,
                "consolidate",
                current_payload,
                trace_id,
                priority,
                ctx,
            )
            result.impressions.append(consolidate)
            if consolidate.residue:
                current_payload = {**current_payload, **consolidate.residue}

            self._bridge_chitta_to_memory_store()

        # ── 7. WITNESS/SAKSHI — audit reflection ─────────────────────
        if LayerID.ATMAN in self.stack.registered_layers:
            # Feed all impressions to the witness
            reflect_payload = {
                "trace_id": trace_id,
                "impression_count": len(result.impressions),
                "confidence": result.confidence,
            }
            reflection = self._send(
                LayerID.ATMAN, LayerID.ATMAN, "reflect", reflect_payload, trace_id, priority, ctx
            )
            result.impressions.append(reflection)

        # Extract answer from the accumulated payload
        result.answer = current_payload.get("answer") or current_payload.get("output_summary")

        # ── 8. Record calibration data point ────────────────────────
        self._record_calibration(result, trace_id)

        # ── 9. Witness/Sakshi narrative refresh (every N completed loops) ─
        self._loop_count += 1
        self._maybe_refresh_narrative(trace_id=trace_id, ctx=ctx)

        return result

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
        guna_str = payload.get("guna", Guna.RAJAS.value)
        try:
            guna = Guna(guna_str)
        except ValueError:
            guna = Guna.RAJAS

        impulse = Impulse(
            source=source,
            target=target,
            kind=kind,
            payload=payload,
            trace_id=trace_id,
            priority=priority,
            guna=guna,
        )
        return self.stack.send(impulse, ctx)

    # ------------------------------------------------------------------
    # Integration helpers (close the feedback loops)
    # ------------------------------------------------------------------

    def _enrich_ctx(self, ctx: Any) -> dict[str, Any]:
        """Build an enriched ctx dict with integration dependencies from the stack.

        Injects llm_provider (so complete_json_prompt() works without explicit
        caller injection) and decision_store (so Viveka/Buddhi/Manas can query it).
        """
        if isinstance(ctx, dict):
            enriched = dict(ctx)
        elif ctx is None:
            enriched = {}
        else:
            # Non-dict ctx (e.g. object): keep as-is; can't easily enrich
            return ctx

        if enriched.get("llm_provider") is None:
            provider = getattr(self.stack, "_llm_provider", None)
            if provider is None and self.config.default_llm_provider:
                try:
                    from brain.providers import make_provider

                    provider = make_provider(self.config.default_llm_provider, None)
                except Exception:
                    pass
            if provider is not None:
                enriched["llm_provider"] = provider

        if enriched.get("decision_store") is None:
            ds = getattr(self.stack, "_decision_store", None)
            if ds is not None:
                enriched["decision_store"] = ds

        return enriched

    def _bridge_chitta_to_memory_store(self) -> None:
        """Persist high-importance Chitta memories to long-term MemoryStore."""
        if not self.config.chitta_memory_bridge_enabled:
            return

        memory_store = getattr(self.stack, "_memory_store", None)
        if memory_store is None:
            return

        chitta_handler = self.stack.get_handler(LayerID.CHITTA)
        if chitta_handler is None:
            return

        try:
            # recall("") with LIKE "%%"  matches all memories; importance
            # filtering is done inside persist_chitta_to_ltm()
            memories = chitta_handler.recall(query="", top_k=50, min_strength=0.05)
        except Exception:
            log.debug("Chitta recall for memory bridge failed", exc_info=True)
            return

        if not memories:
            return

        try:
            from brain.antahkarana.chitta.memory_bridge import persist_chitta_to_ltm

            persist_chitta_to_ltm(
                memories,
                memory_store,
                min_importance=self.config.chitta_memory_bridge_min_importance,
            )
        except Exception:
            log.debug("Chitta→MemoryStore bridge failed", exc_info=True)

    # ------------------------------------------------------------------
    # Witness/Sakshi narrative
    # ------------------------------------------------------------------

    def _get_narrator(self):
        """Lazy-build the compatibility AtmanNarrator bound to this stack."""
        if self._narrator is not None:
            return self._narrator
        try:
            from brain.antahkarana.atman.narrative import AtmanNarrator

            self._narrator = AtmanNarrator(self.stack.db_path, self.config)
        except Exception:
            log.debug("narrator init failed", exc_info=True)
            self._narrator = None
        return self._narrator

    def _inject_self_narrative(self, payload: dict[str, Any]) -> None:
        """Read the latest persisted narrative and surface it on the payload."""
        if not self.config.atman_narrative_enabled:
            return
        narrator = self._get_narrator()
        if narrator is None:
            return
        try:
            latest = narrator.latest()
        except Exception:
            return
        if latest is None:
            return
        payload["self_narrative"] = latest.to_dict()
        # Convenience: surface priors at the top level so layers that don't
        # know about the narrative envelope still get the bias hints.
        payload.setdefault("self_narrative_priors", latest.priors)

    def _maybe_refresh_narrative(self, *, trace_id: str, ctx: Any) -> None:
        """Recompose the self-narrative every N completed loops."""
        if not self.config.atman_narrative_enabled:
            return
        every = max(1, int(self.config.atman_narrative_refresh_every))
        if self._loop_count % every != 0:
            return
        self.refresh_narrative(trace_id=trace_id, ctx=ctx)

    def refresh_narrative(
        self,
        *,
        trace_id: str = "",
        ctx: Any = None,
        llm_provider: Any | None = None,
    ) -> Any | None:
        """Compose and persist a fresh SelfNarrative now.

        Public API — callers can force a refresh outside the auto cadence.
        Returns the new SelfNarrative or None if disabled / narrator missing.
        """
        if not self.config.atman_narrative_enabled:
            return None
        narrator = self._get_narrator()
        if narrator is None:
            return None
        try:
            return narrator.compose(
                karma_ledger=self.stack.get_handler(LayerID.KARMA),
                chitta_store=self.stack.get_handler(LayerID.CHITTA),
                goal_registry=self.stack.get_handler(LayerID.SANKALPA),
                atman_witness=self.stack.get_handler(LayerID.ATMAN),
                llm_provider=llm_provider,
                ctx=ctx,
                trace_id=trace_id,
            )
        except Exception:
            log.debug("narrative refresh failed", exc_info=True)
            return None

    # ------------------------------------------------------------------
    # AutoTune — self-calibrates config from real outcomes
    # ------------------------------------------------------------------

    def autotune(
        self,
        *,
        karma_ledger: Any | None = None,
        decision_store: Any | None = None,
    ) -> "TuneReport | None":
        """Run one AutoTune calibration pass.

        Reads Manas salience logs, Karma regret stats, and Decision store
        to auto-calibrate: salience weights, confidence threshold, and
        salience threshold.

        If ``config.autotune_apply_immediately`` is True, also updates
        ``self.config`` in-place with the tuned parameters.

        Returns the TuneReport (or None if autotune is disabled).
        """
        if not self.config.autotune_enabled:
            return None

        try:
            from brain.antahkarana.autotune import AutoTuneEngine

            engine = AutoTuneEngine(
                self.config,
                learning_rate=self.config.autotune_learning_rate,
            )
            report = engine.calibrate(
                str(self.stack.db_path),
                karma_ledger=karma_ledger or self.stack.get_handler(LayerID.KARMA),
                decision_store=decision_store or getattr(self.stack, "_decision_store", None),
                sample_size=max(self.config.autotune_min_samples * 5, 100),
            )

            if self.config.autotune_apply_immediately and report.calibration_samples > 0:
                new_config = report.apply(self.config)
                self.config = new_config
                # Also update Manas scorer weights live
                manas = self.stack.get_handler(LayerID.MANAS)
                if manas is not None and report.suggested_weights:
                    scorer = getattr(manas, "_scorer", None)
                    if scorer is not None and hasattr(scorer, "_weights"):
                        scorer._weights = report.suggested_weights
                        log.info(
                            "autotune: live-updated Manas weights: %s",
                            report.suggested_weights,
                        )

            log.info(
                "autotune: samples=%d quality=%.3f conf=%.3f sal=%.3f",
                report.calibration_samples,
                report.quality_score,
                report.suggested_confidence_threshold,
                report.suggested_salience_threshold,
            )
            return report
        except Exception:
            log.debug("autotune failed", exc_info=True)
            return None

    # ------------------------------------------------------------------
    # Compound Memory Synthesis
    # ------------------------------------------------------------------

    def synthesize_memories(
        self,
        *,
        llm_provider: Any | None = None,
    ) -> list[str]:
        """Run one Compound Memory Synthesis pass.

        Clusters Chitta memories by topic similarity and synthesizes
        higher-order semantic insights from each cluster.

        Returns the IDs of newly created synthesis memories.
        """
        if not self.config.chitta_synthesis_enabled:
            return []

        chitta = self.stack.get_handler(LayerID.CHITTA)
        if chitta is None:
            return []

        provider = llm_provider or getattr(self.stack, "_llm_provider", None)

        try:
            from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer

            synth = CompoundMemorySynthesizer(
                self.config,
                similarity_threshold=self.config.chitta_synthesis_similarity,
                min_cluster_size=self.config.chitta_synthesis_min_cluster,
            )
            new_ids = synth.synthesize(chitta, llm_provider=provider)
            if new_ids:
                log.info(
                    "synthesis: %d compound memories created",
                    len(new_ids),
                )
            return new_ids
        except Exception:
            log.debug("compound synthesis failed", exc_info=True)
            return []

    # ------------------------------------------------------------------
    # Calibration recording (runs after every process() call)
    # ------------------------------------------------------------------

    def _record_calibration(self, result: CognitiveResult, trace_id: str) -> None:
        """Persist one Buddhi confidence vs outcome data point."""
        if not self.config.buddhi_calibration_tracking:
            return

        try:
            if self._calibration_tracker is None:
                from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

                self._calibration_tracker = CalibrationTracker(self.stack.db_path)

            outcome = "rejected" if result.blocked else "accepted"
            strategy = ""
            for imp in result.impressions:
                if imp.layer == LayerID.BUDDHI:
                    residue = imp.residue or {}
                    strategy = str(residue.get("decision") or residue.get("strategy") or "")
                    break

            self._calibration_tracker.record(
                trace_id=trace_id,
                confidence=result.confidence,
                outcome=outcome,
                strategy=strategy,
            )
        except Exception:
            log.debug("calibration recording failed", exc_info=True)

    # ------------------------------------------------------------------
    # Temporal belief tracking — scan for contradictions
    # ------------------------------------------------------------------

    def scan_belief_tensions(self, new_memory_ids: list[str]) -> list[Any]:
        """Detect contradictions between newly-stored and existing Chitta memories.

        Called externally after Chitta consolidation when
        ``chitta_temporal_tracking`` is enabled.  Returns TensionRecord list.
        """
        if not self.config.chitta_temporal_tracking:
            return []

        chitta = self.stack.get_handler(LayerID.CHITTA)
        if chitta is None or not new_memory_ids:
            return []

        try:
            from brain.antahkarana.chitta.temporal import TemporalBeliefTracker

            tracker = TemporalBeliefTracker(self.stack.db_path)
            all_tensions: list[Any] = []

            for mid in new_memory_ids:
                new_mem = chitta.get(mid)
                if new_mem is None:
                    continue
                existing = chitta.recall(
                    query=new_mem.content[:60],
                    top_k=15,
                    min_strength=0.05,
                )
                tensions = tracker.scan_new_memory(new_mem, existing)
                all_tensions.extend(tensions)

            if all_tensions:
                log.info(
                    "belief tracking: %d tension(s) detected for %d new memories",
                    len(all_tensions),
                    len(new_memory_ids),
                )
            return all_tensions
        except Exception:
            log.debug("belief tension scan failed", exc_info=True)
            return []

    # ------------------------------------------------------------------
    # Knowledge gap detection
    # ------------------------------------------------------------------

    def detect_knowledge_gaps(
        self,
        *,
        top_k: int = 150,
    ) -> "GapReport | None":
        """Run a knowledge gap detection pass over Chitta memories.

        Returns GapReport or None if disabled / no Chitta layer.
        """
        if not self.config.gap_detection_enabled:
            return None

        chitta = self.stack.get_handler(LayerID.CHITTA)
        if chitta is None:
            return None

        try:
            from brain.antahkarana.chitta.temporal import TemporalBeliefTracker
            from brain.antahkarana.gap_detector import KnowledgeGapDetector

            # Optional: include unstable memories in gap analysis
            unstable: list[Any] = []
            if self.config.chitta_temporal_tracking:
                belief_tracker = TemporalBeliefTracker(self.stack.db_path)
                unstable = belief_tracker.get_unstable_memories(
                    threshold=self.config.chitta_temporal_stability_threshold
                )

            detector = KnowledgeGapDetector(self.config)
            report = detector.detect(chitta, top_k=top_k, unstable_memories=unstable)
            log.info(
                "gap detection: %d gaps found, coverage=%.2f",
                len(report.gaps),
                report.coverage_score,
            )
            return report
        except Exception:
            log.debug("gap detection failed", exc_info=True)
            return None

    def run_consolidation(
        self,
        *,
        llm_provider: Any = None,
    ) -> "ConsolidationResult | None":
        """Promote recurring episodic memories to semantic facts.

        Returns ConsolidationResult or None if disabled / no Chitta layer.
        """
        if not self.config.chitta_consolidation_enabled:
            return None

        chitta = self.stack.get_handler(LayerID.CHITTA)
        if chitta is None:
            return None

        try:
            from brain.antahkarana.chitta.consolidation_pipeline import ConsolidationPipeline

            pipeline = ConsolidationPipeline(self.config)
            provider = llm_provider or getattr(self.stack, "_llm_provider", None)
            result = pipeline.run(chitta, llm_provider=provider)
            log.info(
                "consolidation: promoted=%d clusters=%d",
                len(result.promoted),
                result.clusters,
            )
            return result
        except Exception:
            log.debug("consolidation failed", exc_info=True)
            return None

    def run_forgetting(self) -> "ForgetReport | None":
        """Prune stale, low-value Chitta memories.

        Returns ForgetReport or None if disabled / no Chitta layer.
        """
        if not self.config.chitta_forgetting_enabled:
            return None

        chitta = self.stack.get_handler(LayerID.CHITTA)
        if chitta is None:
            return None

        try:
            from brain.antahkarana.chitta.forgetting import AdaptiveForgetter

            forgetter = AdaptiveForgetter(
                self.config,
                importance_threshold=self.config.chitta_forgetting_threshold,
                age_days_threshold=self.config.chitta_forgetting_age_days,
                max_prune=self.config.chitta_forgetting_max_prune,
            )
            report = forgetter.run(chitta)
            log.info(
                "adaptive_forgetting: pruned=%d retained=%d",
                report.forgotten_count,
                report.retained_count,
            )
            return report
        except Exception:
            log.debug("adaptive forgetting failed", exc_info=True)
            return None

    def run_karma_replay(
        self,
        karma_ledger: Any = None,
    ) -> "ReplayResult | None":
        """Replay high-regret karma lessons into Chitta.

        Returns ReplayResult or None if disabled.
        """
        if not self.config.karma_replay_enabled:
            return None

        chitta = self.stack.get_handler(LayerID.CHITTA)
        if chitta is None:
            return None

        # Resolve karma ledger: caller-supplied > builder-stashed handle >
        # registered layer. The final fallback keeps manually assembled stacks
        # working without relying on private builder attributes.
        kl = (
            karma_ledger
            or getattr(self.stack, "_karma_ledger", None)
            or self.stack.get_handler(LayerID.KARMA)
        )
        if kl is None:
            log.debug("karma_replay: no karma ledger available")
            return None

        try:
            from brain.antahkarana.karma.replay import KarmaReplay

            replayer = KarmaReplay(self.config)
            result = replayer.run(kl, chitta, top_k=self.config.karma_replay_top_k)
            log.info("karma_replay: replayed=%d", len(result.replayed))
            return result
        except Exception:
            log.debug("karma replay failed", exc_info=True)
            return None

    def trace_causal_chain(self, impulse_id: str) -> "CausalChain | None":
        """Return the causal chain for a processed impulse.

        Returns None if causal_tracing_enabled is False.
        """
        if not self.config.causal_tracing_enabled:
            return None

        try:
            from brain.antahkarana.tracer import CausalChainTracer

            decision_store = getattr(self.stack, "_decision_store", None)
            tracer = CausalChainTracer(self.stack.db_path, decision_store=decision_store)
            return tracer.trace(impulse_id)
        except Exception:
            log.debug("causal trace failed", exc_info=True)
            return None

    def balance_load(
        self,
        impulses: list[Any],
        *,
        force: bool = False,
    ) -> "LoadBalanceReport | None":
        """Shed low-value impulses when queue is overloaded.

        Returns LoadBalanceReport or None if disabled.
        """
        if not self.config.prana_load_balancer_enabled:
            return None

        try:
            from brain.antahkarana.prana.load_balancer import CognitiveLoadBalancer

            prana = self.stack.get_handler(LayerID.PRANA)
            goal_reg = getattr(self.stack, "_goal_registry", None) or self.stack.get_handler(
                LayerID.SANKALPA
            )
            balancer = CognitiveLoadBalancer(
                self.config,
                prana_manager=prana,
                goal_registry=goal_reg,
                target_utilization=self.config.prana_load_target_utilization,
            )
            return balancer.run(impulses, force=force)
        except Exception:
            log.debug("load balancer failed", exc_info=True)
            return None

    def detect_session_patterns(
        self,
        *,
        llm_provider: Any = None,
    ) -> "PatternReport | None":
        """Elevate cross-session recurring topics as persistent concerns.

        Returns PatternReport or None if disabled / no Chitta.
        """
        if not self.config.chitta_pattern_detection_enabled:
            return None

        chitta = self.stack.get_handler(LayerID.CHITTA)
        if chitta is None:
            return None

        try:
            from brain.antahkarana.chitta.pattern_detector import CrossSessionPatternDetector

            detector = CrossSessionPatternDetector(
                self.config,
                min_sessions=self.config.chitta_pattern_min_sessions,
                max_concerns=self.config.chitta_pattern_max_concerns,
            )
            provider = llm_provider or getattr(self.stack, "_llm_provider", None)
            report = detector.run(chitta, llm_provider=provider)
            log.info(
                "session_patterns: concerns=%d clusters=%d",
                len(report.persistent_concerns),
                report.clusters_found,
            )
            return report
        except Exception:
            log.debug("session pattern detection failed", exc_info=True)
            return None

    def capability_report(self) -> "CapabilityReport | None":
        """Return the Ahamkara domain capability report.

        Returns CapabilityReport or None if disabled.
        """
        if not self.config.ahamkara_capability_tracking_enabled:
            return None

        try:
            from brain.antahkarana.ahamkara.capability_tracker import DomainCapabilityTracker

            tracker = DomainCapabilityTracker(self.stack.db_path)
            return tracker.capability_report()
        except Exception:
            log.debug("capability report failed", exc_info=True)
            return None
