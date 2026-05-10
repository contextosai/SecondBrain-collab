"""Tests for travel action gateway risk-tiered decisions."""

from __future__ import annotations

from brain.travel.action_gateway import ActionGateway


def test_gateway_requires_confirmation_for_travel_book():
    gateway = ActionGateway()
    decision = gateway.evaluate("travel_book", {"goal_id": "g1", "plan_id": "p1"}, confirmed=False)
    assert decision.decision == "confirm_required"
    assert decision.tier == "high_risk_mutation"
    assert decision.requires_confirmation is True


def test_gateway_allows_confirmed_travel_book():
    gateway = ActionGateway()
    decision = gateway.evaluate("travel_book", {"goal_id": "g1", "plan_id": "p1"}, confirmed=True)
    assert decision.decision == "allow"
    assert decision.tier == "high_risk_mutation"


def test_gateway_denies_unknown_action():
    gateway = ActionGateway()
    decision = gateway.evaluate("travel_unknown_action", {}, confirmed=False)
    assert decision.decision == "deny"
