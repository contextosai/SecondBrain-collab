"""Antahkarana Stack — feature flags and configuration."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AntahkaranaConfig:
    """Feature flags for the Antahkarana Stack.

    When ``enabled`` is False, all commands behave exactly as before the
    Vedic architecture overhaul.
    """

    enabled: bool = True
    manas_enabled: bool = True  # attention router
    chitta_enhanced: bool = True  # 7-store memory
    ahamkara_enabled: bool = True  # self model
    buddhi_enhanced: bool = True  # reasoning engine
    karma_enabled: bool = True  # action learning
    sankalpa_enabled: bool = True  # goal registry
    viveka_enabled: bool = True  # ethics gate
    sabha_enabled: bool = False  # multi-agent consensus (opt-in)
    prana_enabled: bool = True  # runtime energy
    dhyana_enabled: bool = True  # focus mode
    atman_enabled: bool = True  # witness / meta-cognition
    cognitive_loop: bool = True  # full Shravana-Manana-Nididhyasana

    # Manas tuning
    salience_weights: dict[str, float] = field(
        default_factory=lambda: {
            "recency": 0.20,
            "relevance": 0.25,
            "novelty": 0.15,
            "urgency": 0.15,
            "open_loop": 0.10,
            "goal_align": 0.15,
        }
    )
    salience_threshold: float = 0.25  # below this, impulse is deferred
    preemption_threshold: float = 0.85  # above this, interrupt current focus

    # Chitta tuning
    default_decay_rate: float = 0.01  # per-day strength decay
    min_strength_threshold: float = 0.1  # below this, memory is forgotten
    reconsolidation_enabled: bool = True

    # Buddhi tuning
    confidence_threshold: float = 0.3  # below this, Buddhi defers back to Manas
    max_oscillations: int = 3  # Manas↔Buddhi deferral cycles

    # Indriya tuning
    indriya_connectors_enabled: bool = True  # external connectors (file, context, vision)

    # Buddhi tuning (extended)
    buddhi_change_detection: bool = True
    buddhi_cost_benefit: bool = True
    buddhi_decision_memos: bool = True

    # Chitta tuning (extended)
    chitta_emotional_tagging: bool = True
    chitta_tension_tracking: bool = True
    chitta_summarization: bool = True
    chitta_replay_buffer: bool = True
    chitta_replay_batch_size: int = 10

    # Viveka tuning (extended)
    viveka_value_alignment: bool = True
    viveka_precedent_check: bool = True
    viveka_consequence_modeling: bool = True
    viveka_stakeholder_impact: bool = True
    viveka_ashtanga_foundation: bool = True

    # Sabha tuning (extended)
    sabha_historian_enabled: bool = True
    sabha_curator_enabled: bool = True
    sabha_debate_enabled: bool = True

    # Prana tuning
    overload_threshold: int = 50  # pending impulses before load-shedding
    heartbeat_interval_s: int = 60
    prana_energy_estimation: bool = True
    prana_reminders_enabled: bool = True
    prana_budget_bridge: bool = True

    # Bhava Monitor (Functional State Layer)
    bhava_monitor_enabled: bool = True  # functional state estimation + policy gating
    bhava_monitor_llm_assist: bool = False  # Phase 2: LLM-assisted state labeling

    # Decision bridge — emit RuntimeDecisionRecords from cognitive outputs
    decision_bridge_enabled: bool = False  # master toggle
    decision_bridge_emit_buddhi: bool = False
    decision_bridge_emit_viveka: bool = False
    decision_bridge_emit_karma: bool = False
    decision_bridge_emit_completion: bool = False
    viveka_decision_policy_check: bool = False  # Viveka consults DecisionPolicyCatalog

    # ── Integration flags ────────────────────────────────────────────────
    # Bridge high-importance Chitta memories to long-term MemoryStore
    chitta_memory_bridge_enabled: bool = False
    chitta_memory_bridge_min_importance: float = 0.4

    # Let Viveka consult past rejected decisions when evaluating new ones
    viveka_decision_history_enabled: bool = False

    # Seed Buddhi strategy selection from past decision alternatives
    buddhi_decision_seed_enabled: bool = False

    # Default LLM provider for Antahkarana layers; builder wires this into
    # the stack context so complete_json_prompt() works without caller injection.
    default_llm_provider: str | None = None

    # ── AutoTune (self-calibrating cognition) ────────────────────────────
    autotune_enabled: bool = False  # master toggle
    autotune_learning_rate: float = 0.15  # blend rate toward ideal params
    autotune_min_samples: int = 15  # minimum rows before tuning
    autotune_apply_immediately: bool = False  # apply tuned params to live config

    # Closes the loop between Karma's regret signal and Autotune's
    # mutation queue. When True, KarmaLedger.record() of a regret with
    # a known action_type writes a "derived" idea into IdeaMemory so the
    # next Autotune run picks it up. Off by default — opt in only after
    # Autotune itself is configured (DB path + lane specs available).
    karma_autotune_bridge_enabled: bool = False

    # ── Compound Memory Synthesis ────────────────────────────────────────
    chitta_synthesis_enabled: bool = False  # synthesize emergent insights
    chitta_synthesis_similarity: float = 0.20  # Jaccard threshold for clustering
    chitta_synthesis_min_cluster: int = 3  # min cluster size to synthesize

    # ── Predictive Context Loading ───────────────────────────────────────
    manas_predictive_enabled: bool = False  # pre-load predicted context
    manas_predictive_max_items: int = 5  # max predicted items to inject

    # ── Temporal Belief Tracking ─────────────────────────────────────────
    chitta_temporal_tracking: bool = False  # contradiction detection on new memories
    chitta_temporal_stability_threshold: float = 0.5  # below this → unstable belief

    # ── Confidence Calibration ───────────────────────────────────────────
    buddhi_calibration_tracking: bool = False  # record confidence vs outcome
    buddhi_calibration_feed_autotune: bool = False  # use ECE to improve autotune

    # ── Knowledge Gap Detection ──────────────────────────────────────────
    gap_detection_enabled: bool = False  # scan Chitta for coverage gaps

    # ── Multi-Hypothesis Reasoning ───────────────────────────────────────
    buddhi_multi_hypothesis_enabled: bool = False  # tournament of N hypotheses in Buddhi

    # ── Episodic → Semantic Consolidation ────────────────────────────────
    chitta_consolidation_enabled: bool = False  # nightly episodic→semantic consolidation
    chitta_consolidation_min_recurrence: int = 2  # min times seen before promoting to semantic
    chitta_consolidation_max_batch: int = 50  # max episodes per consolidation run

    # ── Causal Chain Tracing ─────────────────────────────────────────────
    causal_tracing_enabled: bool = False  # walk impulse→impression→decision graph

    # ── Goal-Directed Attention Steering (Sankalpa→Manas) ────────────────
    sankalpa_attention_steering_enabled: bool = False  # boost salience for goal-aligned impulses
    sankalpa_steering_max_boost: float = 0.20  # cap on salience boost

    # ── Adaptive Forgetting (Chitta pruning) ─────────────────────────────
    chitta_forgetting_enabled: bool = False  # prune stale low-value memories
    chitta_forgetting_threshold: float = 0.25  # effective-importance floor
    chitta_forgetting_age_days: int = 30  # age at which importance starts decaying
    chitta_forgetting_max_prune: int = 100  # max memories pruned per run

    # ── Reward-Weighted Karma Replay ─────────────────────────────────────
    karma_replay_enabled: bool = False  # replay high-regret lessons into Chitta
    karma_replay_top_k: int = 5  # top-k regrets to replay per run

    # ── Cognitive Load Balancer (Prana→Manas) ────────────────────────────
    prana_load_balancer_enabled: bool = False  # intelligent load shedding under pressure
    prana_load_target_utilization: float = 0.65  # fraction of queue to keep on shed

    # ── Cross-Session Pattern Detector ───────────────────────────────────
    chitta_pattern_detection_enabled: bool = False  # elevate persistent concerns
    chitta_pattern_min_sessions: int = 2  # min distinct sessions for a concern
    chitta_pattern_max_concerns: int = 10  # cap on new semantic memories per run

    # ── Ahamkara Domain Capability Tracker ───────────────────────────────
    ahamkara_capability_tracking_enabled: bool = False  # track per-domain accuracy
    ahamkara_capability_feed_buddhi: bool = False  # apply domain adj to Buddhi confidence

    # ── Atman Self-Narrative (cross-loop coherence) ──────────────────────
    atman_narrative_enabled: bool = False  # compose self-narrative from Karma+Chitta+Sankalpa
    atman_narrative_refresh_every: int = 5  # recompose every N completed loops
    atman_narrative_use_llm: bool = True  # LLM-render if provider available; else deterministic
    atman_narrative_max_prior_boost: float = 0.10  # cap on Manas salience boost from priors

    # ── Atman Decision Authority (Vedic alignment) ───────────────────────
    # Per Vedic learnings from Swami Ram Swarup Ji: Atma (Soul) is the only
    # sentient entity and must be the final decision-maker. Buddhi (intellect)
    # is a non-alive Prakriti instrument that *presents* to the Soul; the
    # Soul ratifies.
    # Under Maya (illusion), the Soul forgets itself and acts on Chitta
    # vritti — stored karmic tendencies. True knowledge (rising moksha_index)
    # weakens that vritti pull and restores the Soul's independent judgment.
    atman_decide_enabled: bool = False  # Atma ratifies/vetoes Buddhi proposals
    chitta_vritti_pull_threshold: float = 0.6  # above this, decision is vritti-bound
    atman_veto_on_low_quality: bool = False  # Atma vetoes when witness quality < threshold
    atman_veto_quality_threshold: float = 0.15  # quality below this triggers veto (if enabled)

    # ── Buddhi Deep-Think (Opus-4.7 extended thinking) ──────────────────
    # Routes the hardest hypothesis cases through provider.generate() with
    # `thinking_budget_tokens` set, anchored in the Atman narrative theme +
    # tensions. Bounded by a budget gate so it only fires when uncertainty
    # or stakes warrant the extra latency/tokens.
    buddhi_deep_think_enabled: bool = False
    buddhi_deep_think_threshold: float = 0.55  # winner final_score below this → deep-think
    buddhi_deep_think_spread: float = 0.08  # top1-top2 score gap below this → deep-think
    buddhi_deep_think_budget_tokens: int = 4096  # extended thinking budget per call
    buddhi_deep_think_max_per_arena: int = 2  # at most N hypotheses get deep-thought
    buddhi_deep_think_max_score_shift: float = 0.20  # cap on |final_score| adjustment
