from __future__ import annotations

from brain.runtime.delegation_topology import DelegationEdge, DelegationTopologyStore


def _edge(source: str, target: str) -> DelegationEdge:
    return DelegationEdge(
        scope="subagent",
        source_kind="agent",
        source_id=source,
        target_kind="subagent",
        target_id=target,
        relation="spawn_subagent",
    )


def test_delegation_topology_observes_and_approves_directional_edges(tmp_path) -> None:
    store = DelegationTopologyStore(tmp_path / "events.db")
    forward = _edge("orchestrator", "research")
    reverse = _edge("research", "orchestrator")

    observed = store.observe(forward)
    assert observed.status == "observed"
    assert observed.observed_count == 1

    approved = store.approve(forward.edge_id, approved_by="pytest", reason="fixture")
    assert approved.status == "approved"

    reverse_decision = store.evaluate(reverse, mode="observe")
    assert reverse_decision.allowed is True
    assert reverse_decision.edge is not None
    assert reverse_decision.edge.status == "observed"
    assert reverse.edge_id != forward.edge_id


def test_delegation_topology_locked_mode_denies_unapproved_edges(tmp_path) -> None:
    store = DelegationTopologyStore(tmp_path / "events.db")
    store.set_locked("subagent", True, locked_by="pytest", reason="freeze graph")

    decision = store.evaluate(_edge("orchestrator", "writer"), mode="enforce")

    assert decision.allowed is False
    assert decision.locked is True
    assert decision.edge is not None
    assert decision.edge.status == "observed"
    assert "not approved" in decision.reason


def test_delegation_topology_approved_edge_survives_restart(tmp_path) -> None:
    db_path = tmp_path / "events.db"
    first_store = DelegationTopologyStore(db_path)
    edge = _edge("orchestrator", "research")
    first_store.approve_edge(edge, approved_by="pytest")
    first_store.set_locked("subagent", True)

    second_store = DelegationTopologyStore(db_path)
    decision = second_store.evaluate(edge, mode="enforce")

    assert decision.allowed is True
    assert decision.locked is True
    assert decision.edge is not None
    assert decision.edge.status == "approved"
