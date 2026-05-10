"""Store tests for governed memory review queue."""

from __future__ import annotations

from brain.institutional import (
    InstitutionalMemoryRecord,
    InstitutionalMemoryStore,
    MemoryWriteItem,
    MemoryWriteProposal,
)
from brain.memory import MemoryReviewQueueStore, MemoryStore


def test_memory_review_queue_approve_and_apply(test_env):
    store = MemoryStore(test_env["state"] / "events.db")
    review_store = MemoryReviewQueueStore(test_env["state"] / "events.db")
    institutional_store = InstitutionalMemoryStore(test_env["state"] / "events.db")

    proposal = MemoryWriteProposal(
        task_id="task_mem_review_1",
        items=[
            MemoryWriteItem(
                statement="User prefers review-backed durable writes.",
                memory_type="institutional",
                confidence=0.88,
                provenance=["trace_123"],
                requires_user_approval=True,
            )
        ],
    )

    queued = review_store.enqueue(proposal, surface="unit_test")
    assert queued.status == "pending_review"

    approved = review_store.approve(queued.proposal_id, approver="tester", rationale="looks good")
    assert approved.status == "approved"
    assert approved.approval_id is not None

    applied = review_store.apply(queued.proposal_id, memory_store=store)
    assert applied.status == "applied"
    assert applied.applied_memory_ids

    created = store.ltm_get(applied.applied_memory_ids[0])
    assert created is not None
    assert created.category == "institutional"
    assert created.content == "User prefers review-backed durable writes."

    institutional_records = institutional_store.list(limit=10)
    assert len(institutional_records) == 1
    assert institutional_records[0].statement == "User prefers review-backed durable writes."
    assert institutional_records[0].protocol_id is None
    assert (
        institutional_records[0].metadata["linked_long_term_memory_id"]
        == applied.applied_memory_ids[0]
    )
    assert institutional_records[0].accepted_by == ["tester"]


def test_institutional_memory_store_persists_and_filters_records(test_env):
    institutional_store = InstitutionalMemoryStore(test_env["state"] / "events.db")

    stored = institutional_store.put(
        InstitutionalMemoryRecord(
            statement="Approved policy precedent for recursive delegation.",
            memory_type="institutional",
            provenance=["trace_precedent_1"],
            confidence=0.91,
            accepted_by=["governor"],
            protocol_id="constitutional_society_v1",
            metadata={"kind": "policy_precedent"},
        ),
        source_trace_id="trace_precedent_1",
        source_run_id="run_precedent_1",
        source_proposal_id="mwr_precedent_1",
    )
    assert stored.statement == "Approved policy precedent for recursive delegation."

    listed = institutional_store.list(protocol_id="constitutional_society_v1", limit=10)
    assert len(listed) == 1
    assert listed[0].record_id == stored.record_id
    assert listed[0].metadata["kind"] == "policy_precedent"

    for_trace = institutional_store.list(source_trace_id="trace_precedent_1", limit=10)
    assert len(for_trace) == 1
    assert for_trace[0].record_id == stored.record_id


def test_institutional_memory_store_filters_tool_reliability_records(test_env):
    institutional_store = InstitutionalMemoryStore(test_env["state"] / "events.db")

    stored = institutional_store.put(
        InstitutionalMemoryRecord(
            statement="Tool tool.guard blocked during step execution.",
            memory_type="institutional",
            provenance=["trace_tool_1", "task_tool_1", "step:s1", "tool.guard"],
            confidence=0.64,
            accepted_by=["memory_steward"],
            protocol_id="constitutional_society_v1",
            metadata={
                "kind": "tool_reliability",
                "tool_id": "tool.guard",
                "outcome": "blocked",
            },
        ),
        source_trace_id="trace_tool_1",
        source_run_id="run_tool_1",
    )

    listed = institutional_store.find_tool_reliability(
        tool_id="tool.guard",
        protocol_id="constitutional_society_v1",
        outcomes={"blocked"},
        limit=10,
    )
    assert len(listed) == 1
    assert listed[0].record_id == stored.record_id
