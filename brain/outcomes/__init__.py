"""Outcome Factory — turn context into compounding outcomes, not just outputs.

SecondBrain already *remembers* (memory), *answers* (ask/grounded), and
*surfaces situation* (``sb today`` / ``sb open-loops``). What it did not do is
**manufacture the next high-leverage move and track it to shipped**.

This package adds that missing primitive:

    sources -> miner -> scorer -> outcome cards -> ledger -> (ship | reflect)

An *output* is "here is a summary of your notes." An *outcome* is "here are the
few highest-leverage things to do next, why they matter, the evidence, the
ready artifact, the risk, and the next action" — persisted in a ledger so it
compounds instead of evaporating.

Public surface:

* :mod:`brain.outcomes.schemas`     — the outcome contract (typed dataclasses)
* :mod:`brain.outcomes.scorer`      — the leverage scoring model
* :mod:`brain.outcomes.miner`       — grounded opportunity mining over the vault
* :mod:`brain.outcomes.ledger`      — durable SQLite store (status lifecycle)
* :mod:`brain.outcomes.daily_brief` — render + persist the ranked "aha" board
"""

from __future__ import annotations

from brain.outcomes.schemas import (
    Artifact,
    Evidence,
    Outcome,
    OutcomeCategory,
    OutcomeStatus,
    ScoreComponents,
)

__all__ = [
    "Artifact",
    "Evidence",
    "Outcome",
    "OutcomeCategory",
    "OutcomeStatus",
    "ScoreComponents",
]
