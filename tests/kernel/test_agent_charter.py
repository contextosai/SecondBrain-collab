"""Tests for the agent charter (audit #1)."""

from __future__ import annotations

from brain.kernel.agent_charter import AgentCharter


def test_denied_intent_always_wins():
    c = AgentCharter("a", allowed_intents=["support.*"], denied_intents=["support.refund"])
    assert c.permits("support.refund").permitted is False
    assert c.permits("support.ask").permitted is True


def test_empty_allow_list_permits_anything_not_denied():
    c = AgentCharter("a", denied_intents=["danger"])
    assert c.permits("anything").permitted is True
    assert c.permits("danger").permitted is False


def test_allow_list_restricts():
    c = AgentCharter("a", allowed_intents=["travel.book"])
    assert c.permits("travel.book").permitted is True
    assert c.permits("travel.cancel").permitted is False
    assert "not in charter allow-list" in c.permits("travel.cancel").reason


def test_wildcards():
    assert AgentCharter("a", allowed_intents=["*"]).permits("x").permitted is True
    assert AgentCharter("a", allowed_intents=["support.*"]).permits("support.x").permitted is True
    assert AgentCharter("a", allowed_intents=["support.*"]).permits("sales.x").permitted is False


def test_fingerprint_stable_and_order_independent():
    a = AgentCharter("a", allowed_intents=["x", "y"])
    b = AgentCharter("a", allowed_intents=["y", "x"])
    assert a.fingerprint() == b.fingerprint()
    assert AgentCharter("a", version="2.0.0").fingerprint() != a.fingerprint()


def test_from_dict():
    c = AgentCharter.from_dict({"name": "a", "owner": "team", "denied_intents": ["d"]})
    assert c.agent_name == "a" and c.owner == "team"
    assert c.permits("d").permitted is False
