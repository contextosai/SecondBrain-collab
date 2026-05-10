"""Tests for MCP approval memory, governance, scoring, and evals."""

from __future__ import annotations

import json
from dataclasses import replace

from rich.console import Console

from brain.cli import app
from brain.mcp import (
    ApprovalScope,
    CanonicalCapability,
    CapabilityKind,
    CapabilityQualityScore,
    CapabilityUsageStats,
    ServerReputationScore,
)

from tests.mcp.helpers import event_log, mcp_service, migrated_settings, runner, settings


def _configure_server(settings) -> None:
    settings.control_plane.mcp_servers = [
        {
            "name": "notes",
            "transport": "remote_http",
            "url": "https://example.com/mcp",
            "enabled": True,
            "allowed_tools": ["list_*", "delete_*"],
            "require_approval": ["delete_*"],
            "tags": ["notes", "research"],
        }
    ]


def test_approval_memory_persists_reuses_and_invalidates(test_env, monkeypatch):
    _ = test_env
    configured = migrated_settings()
    _configure_server(configured)
    service = mcp_service(configured, migrate=True)
    monkeypatch.setattr(
        service,
        "explain",
        lambda **kwargs: {
            "policy": {"reason": "confirmation_required"},
            "safety": {"external_side_effects": True, "destructive": False},
            "description": "Delete a note",
        },
    )
    monkeypatch.setattr("brain.mcp.approvals.prompt_text", lambda **kwargs: "c")

    request = service.approvals.build_request(
        session_id="chat_mcp_governance",
        server_id="notes",
        capability_name="delete_note",
        arguments={"id": "n1"},
    )
    resolution = service.approvals.prompt_and_record(Console(record=True), request)

    assert resolution.approved is True
    assert resolution.scope == ApprovalScope.CAPABILITY
    memory_rows = service.list_approvals()
    assert any(row["capability_name"] == "delete_note" for row in memory_rows)

    reused = service.approvals.resolve(request)
    assert reused is not None
    assert reused.cached is True
    assert reused.approved is True

    changed_risk = replace(request, trust_tier="experimental", safety_fingerprint="changed")
    assert service.approvals.resolve(changed_risk) is None


def test_approval_memory_revocation_blocks_future_reuse(test_env, monkeypatch):
    _ = test_env
    configured = migrated_settings()
    _configure_server(configured)
    service = mcp_service(configured, migrate=True)
    monkeypatch.setattr(
        service,
        "explain",
        lambda **kwargs: {
            "policy": {"reason": "confirmation_required"},
            "safety": {"external_side_effects": True, "destructive": False},
            "description": "Delete a note",
        },
    )
    monkeypatch.setattr("brain.mcp.approvals.prompt_text", lambda **kwargs: "c")
    request = service.approvals.build_request(
        session_id="chat_mcp_governance",
        server_id="notes",
        capability_name="delete_note",
        arguments={"id": "n1"},
    )
    resolution = service.approvals.prompt_and_record(Console(record=True), request)

    revoked = service.revoke_approval(str(resolution.approval_id), reason="policy_changed")

    assert revoked is not None
    assert service.approvals.resolve(request) is None


def test_capability_scores_and_server_reputation_derive_from_events(test_env):
    _ = test_env
    configured = settings()
    _configure_server(configured)
    log = event_log(configured)
    log.log_event(
        event_type="mcp.exposure.computed",
        actor="system",
        outputs={"selected": ["notes:list_notes"], "selected_count": 1, "excluded_count": 0},
        metadata={"intent": "list notes", "agent_profile": "research"},
    )
    log.log_event(
        event_type="mcp.tool.called",
        actor="system",
        inputs={"server_id": "notes", "capability_name": "list_notes"},
        outputs={"retry_count_used": 1},
        status="completed",
        latency_ms=120,
        metadata={"server_id": "notes", "capability_name": "list_notes", "kind": "tool"},
    )
    log.log_event(
        event_type="mcp.approval.requested",
        actor="system",
        inputs={"server_id": "notes", "capability_name": "list_notes"},
        metadata={"server_id": "notes", "capability_name": "list_notes", "kind": "tool"},
    )
    log.log_event(
        event_type="mcp.approval.resolved",
        actor="user",
        inputs={"server_id": "notes", "capability_name": "list_notes"},
        outputs={"approved": True},
        status="completed",
        metadata={"server_id": "notes", "capability_name": "list_notes", "kind": "tool"},
    )

    service = mcp_service(configured, event_log=log)
    capability_scores = service.capability_scores()
    server_scores = service.server_scores()

    assert capability_scores
    assert capability_scores[0].qualified_name == "notes:list_notes"
    assert capability_scores[0].composite_score > 0
    assert server_scores
    assert server_scores[0].server_id == "notes"
    assert server_scores[0].state in {"healthy", "probationary"}


def test_adaptive_exposure_suppresses_quarantined_servers(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "good",
            "transport": "remote_http",
            "url": "https://example.com/good",
            "enabled": True,
        },
        {
            "name": "bad",
            "transport": "remote_http",
            "url": "https://example.com/bad",
            "enabled": True,
        },
    ]
    service = mcp_service(configured)
    monkeypatch.setattr(
        service.discovery,
        "discover",
        lambda **kwargs: [
            CanonicalCapability(
                provider="good",
                server_id="good",
                name="search_docs",
                kind=CapabilityKind.TOOL,
                description="Search docs",
            ),
            CanonicalCapability(
                provider="bad",
                server_id="bad",
                name="search_docs",
                kind=CapabilityKind.TOOL,
                description="Search docs",
            ),
        ],
    )
    monkeypatch.setattr(
        service,
        "capability_scores",
        lambda: [
            CapabilityQualityScore(
                qualified_name="good:search_docs",
                server_id="good",
                capability_name="search_docs",
                reliability_score=90,
                usefulness_score=90,
                safety_score=90,
                friction_score=90,
                efficiency_score=90,
                composite_score=90,
                stats=CapabilityUsageStats("good:search_docs", "good", "search_docs"),
            ),
            CapabilityQualityScore(
                qualified_name="bad:search_docs",
                server_id="bad",
                capability_name="search_docs",
                reliability_score=95,
                usefulness_score=95,
                safety_score=95,
                friction_score=95,
                efficiency_score=95,
                composite_score=95,
                stats=CapabilityUsageStats("bad:search_docs", "bad", "search_docs"),
            ),
        ],
    )
    monkeypatch.setattr(
        service,
        "server_scores",
        lambda: [
            ServerReputationScore("good", 90, "healthy", 90, 90, 90),
            ServerReputationScore("bad", 10, "quarantined", 10, 10, 10),
        ],
    )
    service.quarantine_server("bad", rationale="unstable")

    exposure = service.expose_capabilities(intent="search docs", agent_profile="research", limit=5)

    assert [item.server_id for item in exposure.selected] == ["good"]
    assert any(item["reason"] == "server:quarantined" for item in exposure.excluded)


def test_eval_runner_persists_results_and_report(test_env, monkeypatch, temp_dir):
    _ = test_env
    configured = settings()
    _configure_server(configured)
    service = mcp_service(configured)
    monkeypatch.setattr(
        service,
        "expose_capabilities",
        lambda **kwargs: type(
            "_Exposure",
            (),
            {
                "selected": (
                    CanonicalCapability(
                        provider="notes",
                        server_id="notes",
                        name="search_notes",
                        kind=CapabilityKind.TOOL,
                        description="Search notes",
                    ),
                ),
                "excluded": (),
                "to_dict": lambda self: {"selected": ["notes:search_notes"], "excluded": []},
            },
        )(),
    )
    scenario_file = temp_dir / "mcp_eval.json"
    scenario_file.write_text(
        json.dumps(
            [
                {
                    "name": "notes_lookup",
                    "task": "find the note about incident response",
                    "agent_profile": "research",
                    "expected_capability": "search_notes",
                }
            ]
        ),
        encoding="utf-8",
    )

    run = service.run_eval(suite="governance", scenario_path=str(scenario_file))
    report = service.eval_report(suite="governance")

    assert run.summary["value_add"] == 1
    assert report is not None
    assert report["suite"] == "governance"


def test_cli_governance_commands(test_env, monkeypatch):
    _ = test_env

    class _Score:
        def __init__(self, payload):
            self.payload = payload

        def to_dict(self):
            return dict(self.payload)

    class _Run:
        def to_dict(self):
            return {"eval_run_id": "mcpeval_1", "summary": {"status": "passed", "value_add": 1}}

    class _FakeService:
        def list_approvals(self, *, session_id=None):
            _ = session_id
            return [{"memory_id": "m1", "decision": "allow"}]

        def explain_approval(self, memory_id):
            return {"memory_id": memory_id, "scope": "capability"}

        def revoke_approval(self, memory_id, *, reason):
            return {"memory_id": memory_id, "reason": reason}

        def capability_scores(self):
            return [_Score({"qualified_name": "demo:list", "composite_score": 88})]

        def server_scores(self):
            return [_Score({"server_id": "demo", "state": "healthy", "reputation_score": 91})]

        def expose_capabilities(self, **kwargs):
            _ = kwargs
            return type(
                "_Exposure",
                (),
                {"to_dict": lambda self: {"selected": ["demo:list"], "excluded": []}},
            )()

        def run_eval(
            self,
            *,
            suite,
            scenario_path=None,
            ablate_capability=None,
            ablate_server=None,
            approval_memory_enabled=True,
        ):
            _ = (suite, scenario_path, ablate_capability, ablate_server, approval_memory_enabled)
            return _Run()

        def eval_report(self, *, suite=None):
            _ = suite
            return {"eval_run_id": "mcpeval_1", "summary": {"status": "passed"}}

        def quarantine_server(self, server_id, *, rationale):
            return {"server_id": server_id, "rationale": rationale}

        def unquarantine_server(self, server_id):
            return {"memory_id": "gov1", "server_id": server_id}

        def doctor(self, *, deep=False):
            return {"ok": True, "servers": [], "deep": deep}

        def list_servers(self):
            return []

        def discover(self, **kwargs):
            _ = kwargs
            return []

        def explain(self, **kwargs):
            _ = kwargs
            return {"server_id": "demo"}

        def warmup(self, *, refresh=True):
            _ = refresh
            return {"ok": True, "servers": []}

        def call_tool(self, **kwargs):
            _ = kwargs
            return {"success": True}

        def read_resource(self, **kwargs):
            _ = kwargs
            return type("_Read", (), {"to_dict": lambda self: {"payload": {}}})()

        def compile_resource(self, **kwargs):
            _ = kwargs
            return type(
                "_Artifact", (), {"to_dict": lambda self: {"stored_path": "/tmp/demo.md"}}
            )()

    monkeypatch.setattr("brain.cli.mcp.get_mcp_service", lambda: _FakeService())

    approvals = runner.invoke(app, ["mcp", "approvals", "list", "--json"])
    assert approvals.exit_code == 0
    assert '"memory_id": "m1"' in approvals.stdout

    revoke = runner.invoke(app, ["mcp", "approvals", "revoke", "m1", "--json"])
    assert revoke.exit_code == 0

    scores = runner.invoke(app, ["mcp", "score", "capabilities", "--json"])
    assert scores.exit_code == 0
    assert '"composite_score": 88' in scores.stdout

    exposure = runner.invoke(app, ["mcp", "exposure", "explain", "--task", "search docs", "--json"])
    assert exposure.exit_code == 0

    eval_run = runner.invoke(app, ["mcp", "eval", "run", "governance", "--json"])
    assert eval_run.exit_code == 0

    quarantine = runner.invoke(app, ["mcp", "quarantine", "demo", "--json"])
    assert quarantine.exit_code == 0

    doctor = runner.invoke(app, ["mcp", "doctor", "--deep", "--json"])
    assert doctor.exit_code == 0


def test_integration_path_updates_scores_and_audit_events(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    _configure_server(configured)
    log = event_log(configured)
    service = mcp_service(configured, event_log=log)
    monkeypatch.setattr(
        service.discovery.client,
        "list_tools",
        lambda server=None: {
            "notes": [
                type(
                    "_Tool",
                    (),
                    {
                        "name": "delete_note",
                        "title": "",
                        "description": "Delete note",
                        "input_schema": {},
                        "annotations": {"destructiveHint": True},
                    },
                )()
            ]
        },
    )
    monkeypatch.setattr(
        service.discovery.client, "list_resources", lambda server=None: {"notes": []}
    )
    monkeypatch.setattr(service.discovery.client, "list_prompts", lambda server=None: {"notes": []})
    monkeypatch.setattr("brain.mcp.approvals.prompt_text", lambda **kwargs: "c")
    monkeypatch.setattr(
        service.executor.client,
        "call_tool",
        lambda **kwargs: type(
            "_Result",
            (),
            {
                "ok": True,
                "output": {"deleted": True},
                "error_code": None,
                "error_message": None,
                "retryable": False,
            },
        )(),
    )

    request = service.approvals.build_request(
        session_id="chat_mcp_governance_integration",
        server_id="notes",
        capability_name="delete_note",
        arguments={"id": "n1"},
    )
    remembered = service.approvals.prompt_and_record(Console(record=True), request)
    result = service.call_tool(
        server_id="notes",
        capability_name="delete_note",
        arguments={"id": "n1"},
        confirm=True,
        session_id="chat_mcp_governance_integration",
    )

    assert remembered.approved is True
    assert result["success"] is True
    event_types = {row["event_type"] for row in log.list_events(limit=40)}
    assert "mcp.approval.remembered" in event_types
    assert "mcp.capability.score.updated" in event_types
    assert "mcp.server.reputation.changed" in event_types
