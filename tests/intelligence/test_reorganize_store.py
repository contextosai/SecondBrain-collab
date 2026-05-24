"""Tests for ReorganizeProposalStore CRUD + status transitions."""

from __future__ import annotations

import pytest

from brain.config import get_settings
from brain.intelligence import (
    ApplyResult,
    MutationOutcome,
    MutationProposal,
    ReorganizeProposal,
    ReorganizeProposalStore,
)
from brain.state import EventLog, run_migrations


def _store(test_env) -> ReorganizeProposalStore:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    return ReorganizeProposalStore(settings.paths.db_path, event_log=event_log)


def _seed_proposal(store: ReorganizeProposalStore, **kwargs) -> ReorganizeProposal:
    base = ReorganizeProposal(
        proposal_id="",
        status="pending",
        method="heuristic",
        instructions=kwargs.get("instructions", ""),
        lookback_days=kwargs.get("lookback_days", 0),
        mutations=kwargs.get(
            "mutations",
            [
                MutationProposal(
                    mutation_id="mut_1",
                    kind="merge",
                    source_memory_ids=["ltm_a", "ltm_b"],
                    new_content="merged content",
                    new_category="general",
                    reason="duplicates",
                ),
            ],
        ),
        diagnostics=kwargs.get("diagnostics", {}),
    )
    return store.save(base)


def test_save_assigns_id_and_persists_mutation_count(test_env):
    store = _store(test_env)
    proposal = _seed_proposal(store)
    assert proposal.proposal_id.startswith("reorg_")
    assert proposal.mutation_count == 1
    fetched = store.get(proposal.proposal_id)
    assert fetched is not None
    assert fetched.mutations[0].source_memory_ids == ["ltm_a", "ltm_b"]


def test_list_filters_by_status(test_env):
    store = _store(test_env)
    p1 = _seed_proposal(store)
    p2 = _seed_proposal(store)
    store.mark_rejected(p1.proposal_id, "not useful")

    pending = store.list(status="pending")
    rejected = store.list(status="rejected")
    assert {p.proposal_id for p in pending} == {p2.proposal_id}
    assert {p.proposal_id for p in rejected} == {p1.proposal_id}


def test_mark_accepted_records_apply_result(test_env):
    store = _store(test_env)
    proposal = _seed_proposal(store)
    result = ApplyResult(
        proposal_id=proposal.proposal_id,
        applied=1,
        skipped=0,
        failed=0,
        outcomes=[
            MutationOutcome(
                mutation_id="mut_1", kind="merge", status="applied", created_memory_id="ltm_new"
            ),
        ],
    )
    updated = store.mark_accepted(proposal.proposal_id, result)
    assert updated.status == "accepted"
    assert updated.applied_at is not None
    assert updated.apply_result is not None
    assert updated.apply_result["applied"] == 1
    assert updated.apply_result["outcomes"][0]["created_memory_id"] == "ltm_new"


def test_mark_rejected_captures_reason(test_env):
    store = _store(test_env)
    proposal = _seed_proposal(store)
    updated = store.mark_rejected(proposal.proposal_id, "false-positives")
    assert updated.status == "rejected"
    assert updated.rejection_reason == "false-positives"


def test_double_transition_rejected(test_env):
    """An already-accepted proposal cannot be transitioned again."""
    store = _store(test_env)
    proposal = _seed_proposal(store)
    result = ApplyResult(proposal_id=proposal.proposal_id)
    store.mark_accepted(proposal.proposal_id, result)
    with pytest.raises(ValueError, match="only pending"):
        store.mark_accepted(proposal.proposal_id, result)
    with pytest.raises(ValueError, match="only pending"):
        store.mark_rejected(proposal.proposal_id, "trying again")


def test_get_missing_returns_none(test_env):
    store = _store(test_env)
    assert store.get("reorg_does_not_exist") is None


def test_save_writes_audit_event(test_env):
    """An audit event is written when a proposal is created."""
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    store = ReorganizeProposalStore(settings.paths.db_path, event_log=event_log)
    proposal = _seed_proposal(store)
    rows = event_log.list_events(event_type="memory_reorg_proposal_created", limit=5)
    assert any(proposal.proposal_id in (r.get("outputs_json") or "") for r in rows)
