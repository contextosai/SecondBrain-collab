"""CLI tests for operator agent identity controls."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.a2a.agent_card import AgentCardRegistry
from brain.a2a.models import A2AAgentCard
from brain.agent_builder.models import AgentManifest, CapabilitiesSpec, OwnershipSpec
from brain.agent_builder.registry import AgentRegistry
from brain.cli import app
from brain.config import get_settings
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _payload(stdout: str) -> dict:
    payload = json.loads(stdout)
    assert isinstance(payload, dict)
    return payload


def _register_agent() -> AgentManifest:
    settings = get_settings()
    manifest = AgentManifest(
        id="agent.identity-operator",
        name="Identity Operator",
        slug="identity-operator",
        version="0.1.0",
        ownership=OwnershipSpec(owner_id="security"),
        capabilities=CapabilitiesSpec(intents=["audit_identity"]),
    )
    AgentRegistry.from_settings(settings).register_agent(manifest)
    return manifest


def test_identity_agent_revoke_marks_manifest_revoked_and_logs_event(test_env) -> None:
    _ = test_env
    manifest = _register_agent()
    AgentCardRegistry(db_path=get_settings().paths.db_path).upsert(
        A2AAgentCard.local(
            agent_id=manifest.id,
            name=manifest.name,
            agent_urn=manifest.agent_urn,
        )
    )

    result = runner.invoke(
        app,
        [
            "agent-identity",
            "revoke",
            manifest.slug,
            "--reason",
            "compromised_key",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.stdout
    payload = _payload(result.stdout)
    assert payload["ok"] is True
    assert payload["agent_id"] == manifest.id
    assert payload["agent_urn"] == manifest.agent_urn
    assert payload["lifecycle"] == "revoked"
    assert payload["trace_id"] == f"agent-identity:revoke:{manifest.id}"

    stored = AgentRegistry.from_settings(get_settings()).get_agent(manifest.id)
    assert stored is not None
    assert stored.revoked is True
    active_ids = [agent.id for agent in AgentRegistry.from_settings(get_settings()).list_agents()]
    assert manifest.id not in active_ids
    assert AgentCardRegistry(db_path=get_settings().paths.db_path).get(manifest.id) is None

    events = EventLog(get_settings().paths.db_path).list_events(
        trace_id=payload["trace_id"],
        event_type="agent_identity.revoked",
    )
    assert len(events) == 1
    metadata = json.loads(str(events[0]["metadata_json"]))
    assert metadata["agent_identity_subject"] == manifest.agent_urn
    assert metadata["reason"] == "compromised_key"


def test_identity_agent_rotate_key_json_rotates_identity_and_a2a_keys(test_env) -> None:
    _ = test_env

    first = runner.invoke(app, ["agent-identity", "rotate-key", "--json"])
    second = runner.invoke(app, ["agent-identity", "rotate-key", "--a2a-card", "--json"])

    assert first.exit_code == 0, first.stdout
    assert second.exit_code == 0, second.stdout
    first_payload = _payload(first.stdout)
    second_payload = _payload(second.stdout)
    assert first_payload["identity_key"]["key_id"].startswith("kid_")
    assert second_payload["identity_key"]["key_id"].startswith("kid_")
    assert (
        second_payload["identity_key"]["rotated_from_key_id"]
        == first_payload["identity_key"]["key_id"]
    )
    assert second_payload["identity_key"]["trusted_previous_key_count"] >= 1
    assert second_payload["a2a_card_key"]["key_id"].startswith("kid_")
    assert second_payload["trace_id"] == "agent-identity:rotate-key"


def test_identity_agent_trace_filters_identity_metadata(test_env) -> None:
    _ = test_env
    manifest = _register_agent()
    event_log = EventLog(get_settings().paths.db_path)
    matching_trace_id = "trace_identity_match"
    other_trace_id = "trace_identity_other"
    event_log.log_event(
        event_type="agent.test",
        actor="tester",
        status="completed",
        trace_id=matching_trace_id,
        metadata={
            "agent_identity_subject": manifest.agent_urn,
            "agent_identity_claim_hash": "sha256:test",
        },
    )
    event_log.log_event(
        event_type="agent.test",
        actor="tester",
        status="completed",
        trace_id=other_trace_id,
        metadata={"agent_identity_subject": "agent:secondbrain/other@0.1.0"},
    )

    result = runner.invoke(
        app,
        ["agent-identity", "trace", "--agent", manifest.slug, "--json"],
    )

    assert result.exit_code == 0, result.stdout
    payload = _payload(result.stdout)
    assert payload["agent_identity_subject"] == manifest.agent_urn
    assert payload["counts"]["events"] == 1
    assert payload["events"][0]["trace_id"] == matching_trace_id
    assert payload["events"][0]["metadata"]["agent_identity_claim_hash"] == "sha256:test"
