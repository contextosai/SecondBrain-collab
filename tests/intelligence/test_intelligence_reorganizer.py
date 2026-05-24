"""Tests for the non-destructive LTM rebuild (MemoryReorganizer).

The reorganizer is SB's port of Anthropic Dreams' rebuild semantic:
``propose()`` writes a reviewable proposal to the
``memory_reorg_proposals`` table; ``apply()`` only runs when the user
explicitly calls it (via ``sb brain reorganize accept``).

These tests focus on the contract:
  - duplicate clusters above threshold get one merge mutation each
  - non-duplicate LTMs do not produce mutations
  - static / pinned LTMs are excluded from rebuild candidates
  - apply() creates a new merged LTM, deprecates the originals, adds
    ``merged_into`` links, and records per-mutation outcomes
  - skipped/failed mutations are recorded without aborting the batch
  - status transitions are guarded (apply-after-accept rejected)
  - dry-run never writes to the proposal store
"""

from __future__ import annotations

import pytest

from brain.config import get_settings
from brain.intelligence import (
    MemoryReorganizer,
    ReorganizeProposalStore,
)
from brain.memory import MemoryStore
from brain.memory.models import LongTermMemory
from brain.memory.store import content_hash
from brain.state import EventLog, run_migrations


def _build_components(
    *, threshold: float = 0.6
) -> tuple[MemoryStore, ReorganizeProposalStore, MemoryReorganizer]:
    """Build the trio. Tests default to a lower threshold (0.6) because
    the bag-of-words embedding from `dreamer._embed_text` plus the unique
    per-entry suffix needed to avoid `content_hash` collisions makes the
    real 0.92 production default too strict for compact fixtures. A
    dedicated test below confirms the production default is in fact strict.
    """
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    store = MemoryStore(settings.paths.db_path, event_log=event_log)
    proposal_store = ReorganizeProposalStore(settings.paths.db_path, event_log=event_log)
    reorganizer = MemoryReorganizer(
        memory_store=store,
        proposal_store=proposal_store,
        event_log=event_log,
        dedup_threshold=float(threshold),
    )
    return store, proposal_store, reorganizer


def _add(store: MemoryStore, content: str, *, category: str = "general", **kwargs) -> str:
    """Insert an LTM with a unique content_hash (the store enforces UNIQUE).

    Callers must pass distinct ``content`` strings — `_normalize_content`
    strips whitespace, so trailing-newline variants are NOT unique.
    """
    mem = LongTermMemory(
        memory_id="",
        status="active",
        category=category,
        content=content,
        content_hash=content_hash(content),
        importance=kwargs.get("importance", 0.5),
        pinned=kwargs.get("pinned", False),
        is_static=kwargs.get("is_static", False),
        entities=kwargs.get("entities", []),
    )
    created = store.ltm_add(mem, dedup=False)
    return created.memory_id


# Helpers for distinct-but-clusterable content. The shared base is long
# enough that a single-token suffix per copy keeps cosine similarity well
# above the test threshold (0.6) while staying below the strict 0.92.
def _variants(base: str, count: int = 3) -> list[str]:
    suffixes = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta"]
    return [f"{base} variant {suffixes[i]}" for i in range(count)]


# ---------------------------------------------------------------------------
# propose()
# ---------------------------------------------------------------------------


def test_propose_no_duplicates_produces_empty_proposal(test_env):
    _ = test_env
    store, _, reorganizer = _build_components()
    _add(store, "Sankalpa goal manager rewrites quarterly OKRs.", category="planning")
    _add(store, "Travel agent prefers nonstop flights.", category="travel")
    _add(store, "Memory store dedups by SHA hash.", category="memory")

    proposal = reorganizer.propose(dry_run=True)
    assert proposal.mutations == []
    assert "No duplicate clusters" in (proposal.diagnostics.get("reason") or "")


def test_propose_clusters_near_duplicates_into_single_merge(test_env):
    _ = test_env
    store, _, reorganizer = _build_components()
    base = "Production database backups run nightly at 02:00 UTC for cluster east-1"
    ids = [_add(store, c, category="ops") for c in _variants(base, count=3)]

    proposal = reorganizer.propose(dry_run=True)
    assert len(proposal.mutations) == 1
    mutation = proposal.mutations[0]
    assert mutation.kind == "merge"
    assert sorted(mutation.source_memory_ids) == sorted(ids)
    assert mutation.new_category == "ops"
    assert "Merged" in (mutation.reason or "")


def test_propose_excludes_pinned_and_static(test_env):
    """Pinned and static LTMs must never appear in a rebuild proposal."""
    _ = test_env
    store, _, reorganizer = _build_components()
    base = "On-call rotation handoff happens at 09:00 every Monday in channel sre"
    variants = _variants(base, count=3)
    _add(store, variants[0], category="ops", pinned=True)
    _add(store, variants[1], category="ops", is_static=True)
    _add(store, variants[2], category="ops")

    proposal = reorganizer.propose(dry_run=True)
    # Two of three are protected, so only one eligible LTM remains — no cluster.
    assert proposal.mutations == []
    assert proposal.diagnostics["ltm_scanned"] == 3
    assert proposal.diagnostics["ltm_eligible"] == 1


def test_propose_dry_run_does_not_persist(test_env):
    _ = test_env
    store, proposal_store, reorganizer = _build_components()
    base = "FX rates refresh every five minutes from the central feed for region apac"
    for c in _variants(base, count=2):
        _add(store, c, category="data")

    proposal = reorganizer.propose(dry_run=True)
    assert proposal.proposal_id.startswith("reorg_dry_")
    assert proposal_store.list() == []  # nothing saved


def test_propose_persisted_when_not_dry_run(test_env):
    _ = test_env
    store, proposal_store, reorganizer = _build_components()
    base = "Service ABC must be deployed via the staging gate before promotion"
    for c in _variants(base, count=2):
        _add(store, c, category="release")

    proposal = reorganizer.propose(dry_run=False)
    assert not proposal.proposal_id.startswith("reorg_dry_")
    rows = proposal_store.list(status="pending")
    assert any(r.proposal_id == proposal.proposal_id for r in rows)


def test_propose_records_instructions_and_lookback(test_env):
    _ = test_env
    store, _, reorganizer = _build_components()
    base = "Quarterly review meetings rotate ownership across the leadership pod"
    for c in _variants(base, count=2):
        _add(store, c, category="ops")

    proposal = reorganizer.propose(
        instructions="prefer ops merges, skip travel notes",
        lookback_days=14,
        dry_run=True,
    )
    assert proposal.instructions == "prefer ops merges, skip travel notes"
    assert proposal.lookback_days == 14


def test_propose_threshold_is_respected(test_env):
    """Lowering the threshold drastically should now cluster mildly-similar entries."""
    _ = test_env
    store, _, reorganizer = _build_components(threshold=0.95)
    _add(store, "Search relevance depends on BM25 plus embedding cosine.", category="search")
    _add(store, "Embedding cosine score augments BM25 in retrieval ranking.", category="search")
    # Strict threshold catches nothing.
    strict = reorganizer.propose(dry_run=True)
    assert strict.mutations == []
    # Relax threshold and the same data clusters.
    reorganizer.dedup_threshold = 0.4
    relaxed = reorganizer.propose(dry_run=True)
    assert len(relaxed.mutations) == 1


# ---------------------------------------------------------------------------
# apply()
# ---------------------------------------------------------------------------


def test_apply_merge_creates_new_ltm_and_deprecates_sources(test_env):
    _ = test_env
    store, _, reorganizer = _build_components()
    base = "Webhook retry policy uses three attempts with exponential backoff for tenant fastlane"
    src_ids = [_add(store, c, category="api") for c in _variants(base, count=3)]

    proposal = reorganizer.propose(dry_run=False)
    assert len(proposal.mutations) == 1

    result = reorganizer.apply(proposal.proposal_id)
    assert result.applied == 1
    assert result.skipped == 0
    assert result.failed == 0
    outcome = result.outcomes[0]
    assert outcome.status == "applied"
    assert outcome.created_memory_id is not None

    # Originals are deprecated; the new merged LTM is active.
    for sid in src_ids:
        assert store.ltm_get(sid).status == "deprecated"
    new_mem = store.ltm_get(outcome.created_memory_id)
    assert new_mem is not None
    assert new_mem.status == "active"
    assert sorted(new_mem.metadata["reorganized_from"]) == sorted(src_ids)


def test_apply_creates_merged_into_links(test_env):
    _ = test_env
    store, _, reorganizer = _build_components()
    base = "Customer escalations route to the on-call SRE bridge for billing tier"
    src_ids = [_add(store, c, category="ops") for c in _variants(base, count=2)]
    proposal = reorganizer.propose(dry_run=False)
    result = reorganizer.apply(proposal.proposal_id)
    created_id = result.outcomes[0].created_memory_id

    for sid in src_ids:
        links = store.link_list(from_id=sid)
        assert any(link.to_id == created_id and link.link_type == "merged_into" for link in links)


def test_apply_proposal_marked_accepted(test_env):
    _ = test_env
    store, proposal_store, reorganizer = _build_components()
    base = "Default LLM provider falls back from anthropic to openai when rate limited"
    for c in _variants(base, count=2):
        _add(store, c, category="providers")
    proposal = reorganizer.propose(dry_run=False)
    reorganizer.apply(proposal.proposal_id)

    refreshed = proposal_store.get(proposal.proposal_id)
    assert refreshed.status == "accepted"
    assert refreshed.applied_at is not None
    assert refreshed.apply_result is not None
    assert refreshed.apply_result["applied"] == 1


def test_apply_skips_sources_already_deprecated(test_env):
    """If a source LTM was deprecated between propose() and apply(), the merge
    falls back to 'skipped' rather than failing the whole batch."""
    _ = test_env
    store, _, reorganizer = _build_components()
    base = "Daily ingest cron runs at midnight UTC for the markets pipeline"
    src_ids = [_add(store, c, category="ingest") for c in _variants(base, count=2)]
    proposal = reorganizer.propose(dry_run=False)
    # Externally deprecate one source so only 1/2 stays active.
    store.ltm_deprecate(src_ids[0], reason="manual cleanup")

    result = reorganizer.apply(proposal.proposal_id)
    assert result.applied == 0
    assert result.skipped == 1
    assert result.failed == 0
    outcome = result.outcomes[0]
    assert "fewer than 2 sources" in outcome.skip_reason
    # Remaining active source is untouched.
    assert store.ltm_get(src_ids[1]).status == "active"


def test_apply_twice_is_rejected(test_env):
    _ = test_env
    store, _, reorganizer = _build_components()
    base = "All build artifacts upload to the central artifact bucket per release"
    for c in _variants(base, count=2):
        _add(store, c, category="release")
    proposal = reorganizer.propose(dry_run=False)
    reorganizer.apply(proposal.proposal_id)

    with pytest.raises(ValueError, match="only pending"):
        reorganizer.apply(proposal.proposal_id)


def test_apply_missing_proposal_raises(test_env):
    _ = test_env
    _, _, reorganizer = _build_components()
    with pytest.raises(ValueError, match="not found"):
        reorganizer.apply("reorg_does_not_exist")


def test_propose_default_threshold_is_strict(test_env):
    """Default 0.92 threshold should not merge merely-related entries."""
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    store = MemoryStore(settings.paths.db_path, event_log=event_log)
    proposal_store = ReorganizeProposalStore(settings.paths.db_path, event_log=event_log)
    # Use the production default explicitly to assert it's actually strict.
    reorganizer = MemoryReorganizer(
        memory_store=store,
        proposal_store=proposal_store,
        event_log=event_log,
    )
    _add(store, "We migrated PostgreSQL from 14 to 16 last quarter.", category="db")
    _add(store, "Latency improved after upgrading to PostgreSQL 16.", category="db")
    proposal = reorganizer.propose(dry_run=True)
    assert proposal.mutations == []


def test_apply_records_diagnostic_event(test_env):
    """A `memory_reorg_proposal_accepted` event lands in the event log."""
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    store = MemoryStore(settings.paths.db_path, event_log=event_log)
    proposal_store = ReorganizeProposalStore(settings.paths.db_path, event_log=event_log)
    reorganizer = MemoryReorganizer(
        memory_store=store,
        proposal_store=proposal_store,
        event_log=event_log,
        dedup_threshold=0.6,
    )
    base = "Slack retention policy archives DMs after ninety days per compliance"
    for c in _variants(base, count=2):
        _add(store, c, category="ops")
    proposal = reorganizer.propose(dry_run=False)
    reorganizer.apply(proposal.proposal_id)

    events = event_log.list_events(event_type="memory_reorg_proposal_accepted", limit=5)
    assert any(proposal.proposal_id in (e.get("inputs_json") or "") for e in events)
