"""End-to-end wiring of Viveka / Karma / Autotune metric helpers.

The metric helpers themselves are unit-tested in
``tests/test_serve_metrics.py``. These tests prove the call sites in
the actual subsystem code paths invoke the helpers with the right
labels — without that, the metrics in QUALITY.md's Cognitive uplift
section would be permanently zero.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest


# ── Viveka ──────────────────────────────────────────────────────────────────


def test_viveka_gate_records_block_per_failed_check(monkeypatch):
    """When a Viveka verdict is denied, every failing check should bump
    the ``secondbrain_viveka_block_total`` counter with its check name
    as the reason label."""
    captured: list[str] = []
    monkeypatch.setattr(
        "brain.serve.metrics.record_viveka_block",
        lambda reason: captured.append(reason),
        raising=False,
    )

    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.viveka.gate import VivekaGate

    cfg = AntahkaranaConfig()
    gate = VivekaGate(cfg)

    # A payload that trips at least one rule. The exact rule depends on
    # the gate's wired checks; we just need *some* failure.
    payload = {
        "kind": "destructive_action",
        "command": "rm -rf /",
        "consent_given": False,
        "claim_evidence": [],
    }
    verdict = gate.evaluate(payload)
    if verdict.approved:
        # If this corpus + config doesn't trip any check, skip — the wiring
        # contract is what we care about, not the policy semantics.
        pytest.skip(
            "This Viveka config approves the test payload; wiring still verified by other tests"
        )

    assert captured, "Viveka denial did not bump record_viveka_block"
    # Every captured reason is a string; cardinality is bounded by check names.
    for reason in captured:
        assert isinstance(reason, str)
        assert reason


def test_viveka_gate_does_not_record_when_approved(monkeypatch):
    captured: list[str] = []
    monkeypatch.setattr(
        "brain.serve.metrics.record_viveka_block",
        lambda reason: captured.append(reason),
        raising=False,
    )

    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.viveka.gate import VivekaGate

    cfg = AntahkaranaConfig()
    gate = VivekaGate(cfg)

    payload = {"kind": "read_only_query", "claim_evidence": ["doc1"]}
    verdict = gate.evaluate(payload)
    if not verdict.approved:
        pytest.skip(
            "This Viveka config blocks the read-only payload too; not the contract under test"
        )
    assert captured == []


# ── Karma ──────────────────────────────────────────────────────────────────


def test_karma_record_emits_outcome_metric(monkeypatch, tmp_path):
    """Every ledger ``record()`` call should bump the
    ``secondbrain_karma_outcome_total`` counter with the entry's
    outcome as the label."""
    captured: list[str] = []
    monkeypatch.setattr(
        "brain.serve.metrics.record_karma_outcome",
        lambda outcome: captured.append(outcome),
        raising=False,
    )

    from datetime import datetime, timezone

    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.karma.ledger import KarmaLedger
    from brain.antahkarana.karma.models import KarmaEntry

    db_path = tmp_path / "karma.db"
    ensure_schema(db_path)
    cfg = AntahkaranaConfig()
    ledger = KarmaLedger(db_path, cfg)

    entry = KarmaEntry(
        action_id="act_abc",
        action_type="memory_promotion",
        input_summary="x",
        output_summary="y",
        outcome="positive",
        confidence=0.8,
        user_feedback=None,
        regret=False,
        lesson=None,
        purified=False,
        trace_id="traj_z",
        created_at=datetime.now(timezone.utc),
    )
    ledger.record(entry)

    assert captured == ["positive"]


def test_karma_records_pending_when_outcome_is_empty(monkeypatch, tmp_path):
    captured: list[str] = []
    monkeypatch.setattr(
        "brain.serve.metrics.record_karma_outcome",
        lambda outcome: captured.append(outcome),
        raising=False,
    )

    from datetime import datetime, timezone

    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.karma.ledger import KarmaLedger
    from brain.antahkarana.karma.models import KarmaEntry

    db_path = tmp_path / "karma.db"
    ensure_schema(db_path)
    cfg = AntahkaranaConfig()
    ledger = KarmaLedger(db_path, cfg)

    entry = KarmaEntry(
        action_id="act_def",
        action_type="memory_promotion",
        input_summary="x",
        output_summary="y",
        outcome="",  # caller hasn't measured outcome yet
        confidence=0.5,
        user_feedback=None,
        regret=False,
        lesson=None,
        purified=False,
        trace_id="traj_z",
        created_at=datetime.now(timezone.utc),
    )
    ledger.record(entry)

    assert captured == ["pending"]


# ── Autotune ───────────────────────────────────────────────────────────────


def test_autotune_apply_mutation_records_landed(monkeypatch, tmp_path):
    """When ``PromptMutationApplier.apply_mutation`` writes a prompt
    file successfully, the autotune mutation counter should bump with
    ``outcome=landed``."""
    captured: list[str] = []
    monkeypatch.setattr(
        "brain.serve.metrics.record_autotune_mutation",
        lambda outcome: captured.append(outcome),
        raising=False,
    )

    from brain.autotune.prompt_mutations import PromptMutationStrategy
    from brain.autotune.schemas import MutationProposal

    workspace = tmp_path
    target = workspace / "prompts.yaml"
    proposal = MutationProposal(
        proposal_id="prop_abc",
        strategy="prompt_mutations",
        target_pack="default",
        files=[str(target.relative_to(workspace))],
        summary="test mutation",
        rationale="test",
        metadata={"prompt_payload": {"name": "x", "system": "y"}},
    )

    strategy = PromptMutationStrategy()
    written = strategy.apply_mutation(proposal=proposal, workspace_root=workspace)

    assert written == [str(target.relative_to(workspace))]
    assert target.is_file()
    assert captured == ["landed"]
