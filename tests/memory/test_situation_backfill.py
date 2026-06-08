"""Situation backfill: populate situation_index on memories created before the feature.

Closes the situation_coverage gap surfaced by `sb memory health`. Uses the same
deterministic capture-time inference; idempotent and never overwrites an existing
facet value.
"""

from __future__ import annotations

import pytest

from brain.config import Settings
from brain.memory import LongTermMemory, content_hash
from brain.memory.consolidator import MemoryConsolidator
from brain.memory.policy import MemoryPolicy
from tests.memory.helpers import memory_store

pytestmark = [pytest.mark.slow]


def _consolidator(store):
    return MemoryConsolidator(store, policy=MemoryPolicy(Settings().memory))


def _add_unsituated(store, content, category="fact"):
    """Add a memory, then strip its baseline situation_index to simulate a legacy row."""
    mem = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category=category,
            content=content,
            content_hash=content_hash(content),
        )
    )
    store.ltm_edit(mem.memory_id, situation_index={})
    assert store.ltm_get(mem.memory_id).situation_index == {}
    return mem


def test_backfill_fills_empty_situation(test_env):
    _ = test_env
    store = memory_store()
    mem = _add_unsituated(store, "the retention policy is 7 years", category="policy")
    report = _consolidator(store).backfill_situation_index()
    assert len(report.updated) == 1
    assert store.ltm_get(mem.memory_id).situation_index == {"domain": "policy"}


def test_backfill_infers_operating_window_from_content(test_env):
    _ = test_env
    store = memory_store()
    mem = _add_unsituated(store, "during a sev-1 incident, escalate to the VP", category="access")
    _consolidator(store).backfill_situation_index()
    sit = store.ltm_get(mem.memory_id).situation_index
    assert sit == {"domain": "access", "operating_window": "incident"}


def test_dry_run_writes_nothing(test_env):
    _ = test_env
    store = memory_store()
    mem = _add_unsituated(store, "a plain fact", category="fact")
    report = _consolidator(store).backfill_situation_index(dry_run=True)
    assert len(report.updated) == 1  # would update
    assert store.ltm_get(mem.memory_id).situation_index == {}  # but didn't


def test_already_situated_is_skipped_by_default(test_env):
    _ = test_env
    store = memory_store()
    mem = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="access",
            content="break-glass during sev-1 incident",
            content_hash=content_hash("explicit"),
            situation_index={"domain": "custom"},  # explicit, non-empty
        )
    )
    report = _consolidator(store).backfill_situation_index()
    assert mem.memory_id not in {u["memory_id"] for u in report.updated}
    assert store.ltm_get(mem.memory_id).situation_index == {"domain": "custom"}


def test_enrich_adds_facets_without_overwriting(test_env):
    _ = test_env
    store = memory_store()
    # Situated with only a (custom) domain, content signals an incident window.
    mem = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="access",
            content="break-glass during a sev-1 incident",
            content_hash=content_hash("enrich"),
            situation_index={"domain": "custom"},
        )
    )
    _consolidator(store).backfill_situation_index(enrich=True)
    sit = store.ltm_get(mem.memory_id).situation_index
    assert sit["domain"] == "custom"  # existing value preserved, not overwritten
    assert sit["operating_window"] == "incident"  # new facet added


def test_idempotent(test_env):
    _ = test_env
    store = memory_store()
    _add_unsituated(store, "the retention policy is 7 years", category="policy")
    consolidator = _consolidator(store)
    consolidator.backfill_situation_index()
    second = consolidator.backfill_situation_index()
    assert second.updated == []  # nothing left to do
