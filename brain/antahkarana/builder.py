"""Antahkarana Stack builder — assembles the full cognitive architecture.

Usage:
    stack = build_stack(db_path)
    loop = CognitiveLoop(stack)
    result = loop.process({"query": "What should I focus on?"})
"""

from __future__ import annotations

import logging
from pathlib import Path

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.stack import AntahkaranaStack
from brain.antahkarana.tuning import apply_antahkarana_tuning, load_antahkarana_tuning

log = logging.getLogger(__name__)


def build_stack(
    db_path: Path | str,
    config: AntahkaranaConfig | None = None,
    policy_catalog: object | None = None,
    *,
    decision_store: object | None = None,
    memory_store: object | None = None,
    llm_provider: object | None = None,
) -> AntahkaranaStack:
    """Build and return a fully-wired AntahkaranaStack with all enabled layers.

    Parameters
    ----------
    db_path:
        Path to the antahkarana SQLite database.
    config:
        Feature flags; defaults to AntahkaranaConfig().
    policy_catalog:
        Optional DecisionPolicyCatalog for Viveka policy checks.
    decision_store:
        Optional RuntimeDecisionStore for decision-feedback loops
        (Viveka history check + Buddhi strategy seeding).
    memory_store:
        Optional MemoryStore for Chitta → LTM bridge.
    llm_provider:
        Optional LLM provider instance injected into the stack context
        so all layers can call complete_json_prompt() without caller injection.
    """
    if config is None:
        config = apply_antahkarana_tuning(AntahkaranaConfig(), load_antahkarana_tuning())
    stack = AntahkaranaStack(db_path=db_path, config=config)

    # Stash integration dependencies on the stack for CognitiveLoop to pick up.
    # Layer handles that are created below are attached after construction.
    stack._decision_store = decision_store  # type: ignore[attr-defined]
    stack._memory_store = memory_store  # type: ignore[attr-defined]
    stack._llm_provider = llm_provider  # type: ignore[attr-defined]
    stack._karma_ledger = None  # type: ignore[attr-defined]
    stack._goal_registry = None  # type: ignore[attr-defined]

    if not config.enabled:
        log.info("Antahkarana Stack disabled by config")
        return stack

    # ── Indriya (perception) ────────────────────────────────────
    from brain.antahkarana.indriya import IndriyaAdapter

    connectors: list = []
    if config.indriya_connectors_enabled:
        from brain.antahkarana.indriya.connectors import ContextSignalConnector

        connectors.append(ContextSignalConnector())
    stack.register(IndriyaAdapter(config, connectors=connectors))

    # ── Chitta (memory) ─────────────────────────────────────────
    chitta_store = None
    if config.chitta_enhanced:
        from brain.antahkarana.chitta import ChittaStore

        chitta_store = ChittaStore(str(db_path), config)

    # ── Ahamkara (identity) ─────────────────────────────────────
    ahamkara_layer = None
    if config.ahamkara_enabled:
        from brain.antahkarana.ahamkara import AhamkaraLayer

        ahamkara_layer = AhamkaraLayer(str(db_path), config)

    # ── Sankalpa (intention/goals) ──────────────────────────────
    goal_registry = None
    if config.sankalpa_enabled:
        from brain.antahkarana.sankalpa import GoalRegistry

        goal_registry = GoalRegistry(str(db_path), config)
        stack._goal_registry = goal_registry  # type: ignore[attr-defined]

    # ── Manas (attention) ───────────────────────────────────────
    if config.manas_enabled:
        from brain.antahkarana.manas import AttentionRouter

        stack.register(
            AttentionRouter.from_config(
                config,
                str(db_path),
                chitta_store=chitta_store,
                self_model_layer=ahamkara_layer,
                goal_registry=goal_registry,
            )
        )

    if chitta_store is not None:
        stack.register(chitta_store)

    if ahamkara_layer is not None:
        stack.register(ahamkara_layer)

    # ── Karma (action-learning) ─────────────────────────────────
    karma_ledger = None
    if config.karma_enabled:
        from brain.antahkarana.karma import KarmaLedger

        karma_ledger = KarmaLedger(str(db_path), config)
        stack._karma_ledger = karma_ledger  # type: ignore[attr-defined]
        stack.register(karma_ledger)

    # ── Buddhi (reasoning) ──────────────────────────────────────
    if config.buddhi_enhanced:
        from brain.antahkarana.buddhi import BuddhiEngine

        stack.register(
            BuddhiEngine.from_config(
                config,
                karma_ledger=karma_ledger,
                decision_store=decision_store if config.buddhi_decision_seed_enabled else None,
                db_path=db_path,
            )
        )

    if goal_registry is not None:
        stack.register(goal_registry)

    # ── Bhava Monitor (functional state layer) ──────────────────────
    if config.bhava_monitor_enabled:
        from brain.antahkarana.functional_state import BhavaMonitor

        stack.register(BhavaMonitor(db_path=str(db_path), config=config))

    # ── Viveka (ethics gate) ────────────────────────────────────
    if config.viveka_enabled:
        from brain.antahkarana.viveka import VivekaGate

        viveka_policy = policy_catalog if config.viveka_decision_policy_check else None
        viveka_decision = decision_store if config.viveka_decision_history_enabled else None
        stack.register(
            VivekaGate(
                config,
                ahamkara_layer=ahamkara_layer,
                karma_ledger=karma_ledger,
                policy_catalog=viveka_policy,
                decision_store=viveka_decision,
            )
        )

    # ── Sabha (multi-agent consensus) ───────────────────────────
    if config.sabha_enabled:
        from brain.antahkarana.sabha import Sabha

        stack.register(
            Sabha(
                config, karma_ledger=karma_ledger, chitta_store=chitta_store, db_path=str(db_path)
            )
        )

    # ── Prana (runtime energy) ──────────────────────────────────
    if config.prana_enabled:
        from brain.antahkarana.prana import PranaManager

        stack.register(PranaManager(config, db_path=str(db_path)))

    # ── Dhyana (focus mode) ─────────────────────────────────────
    if config.dhyana_enabled:
        from brain.antahkarana.dhyana import DhyanaLayer

        stack.register(DhyanaLayer(config))

    # ── Atman (witness/meta-cognition) ──────────────────────────
    if config.atman_enabled:
        from brain.antahkarana.atman import AtmanWitness

        stack.register(AtmanWitness(config))

    log.info(
        "Antahkarana Stack assembled with %d layers: %s",
        len(stack.registered_layers),
        [lid.value for lid in stack.registered_layers],
    )
    return stack
