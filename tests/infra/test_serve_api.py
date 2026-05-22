"""Coverage for sb serve daemon API surface."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from brain.a2a import A2ABus
from brain.a2a.live_events import A2ALiveEventBroker
from brain.agent_builder.catalog import CAPABILITY_CATALOG_TAG
from brain.agent_builder.models import AgentManifest, CapabilitiesSpec
from brain.agent_builder.registry import AgentRegistry
from brain.agent_builder.runtime import CallResult, ExecutionResult
from brain.agent_builder.seed import seed_builtin_agents
from brain.agent_harness import AgentRunTraceStore
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.karma import KarmaEntry, KarmaLedger
from brain.background_sessions.automations import BackgroundSessionAutomationStore
from brain.chat.session_store import SessionStore
from brain.config import reset_settings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.decisions.store import RuntimeDecisionStore
from brain.improvement.models import ImprovementRunReport, SessionImprovementSummary
from brain.integrations import IntegrationStore
from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolSpec
from brain.kernel.tooling.registry import ToolRegistry
from brain.projects.store import ProjectStore
from brain.serve import create_serve_app
from brain.serve.routers import improvement as improvement_router
from brain.state import EventLog
from brain.tasks.store import AgentTaskStore
from brain.workflows.automations import WorkflowAutomationStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def _app_db_path(app) -> Path:
    return app.state.settings.paths.db_path


def _app_event_log(app) -> EventLog:
    return EventLog(_app_db_path(app))


def _app_session_store(app) -> SessionStore:
    return SessionStore(_app_event_log(app))


def _app_runtime_db(app) -> Path:
    return resolve_db_path(_app_db_path(app), StateDatabase.RUNTIME)


def _app_a2a_bus(app, *, live_events=None) -> A2ABus:
    return A2ABus(
        db_path=_app_db_path(app),
        event_log=_app_event_log(app),
        live_events=live_events,
    )


def test_serve_health_and_schema_endpoints(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    unauthorized = client.get("/cli/schema")
    assert unauthorized.status_code == 401
    assert "WWW-Authenticate" not in unauthorized.headers

    schema = client.get("/cli/schema", headers=_auth_headers())
    assert schema.status_code == 200
    payload = schema.json()
    assert payload["root_command"] == "sb"
    assert payload["stats"]["total"] > 0


def test_serve_plugins_status_endpoint(test_env, monkeypatch) -> None:
    _ = test_env
    monkeypatch.setattr(
        "brain.connectors.teams.teams_status_snapshot",
        lambda settings: {"name": "teams", "ok": True, "detail": "configured"},
    )
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    unauthorized = client.get("/plugins/status")
    assert unauthorized.status_code == 401

    response = client.get("/plugins/status", headers=_auth_headers())
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] >= 1
    teams = next(item for item in payload["plugins"] if item["plugin_id"] == "teams")
    assert teams["enabled"] is True
    assert "teams.planner.task.update" in {item["tool_id"] for item in teams["capabilities"]}
    assert payload["connectors"]["teams"]["ok"] is True


def test_serve_cognitive_sdk_endpoints(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    unauthorized = client.get("/sdk/cognitive/health")
    assert unauthorized.status_code == 401

    health = client.get("/sdk/cognitive/health", headers=_auth_headers())
    assert health.status_code == 200
    assert "registered_layers" in health.json()

    unauthorized_snapshot = client.get("/sdk/cognitive/snapshot")
    assert unauthorized_snapshot.status_code == 401

    processed = client.post(
        "/sdk/cognitive/process",
        headers=_auth_headers(),
        json={
            "query": "What should I focus on?",
            "trace_id": "serve-cognitive-trace",
            "include_trace": False,
        },
    )
    assert processed.status_code == 200, processed.text
    result = processed.json()
    assert result["trace_id"] == "serve-cognitive-trace"
    assert result["impression_count"] >= 1

    trace = client.get(
        "/sdk/cognitive/traces/serve-cognitive-trace",
        headers=_auth_headers(),
    )
    assert trace.status_code == 200
    assert trace.json()["rows"]

    snapshot = client.get(
        "/sdk/cognitive/snapshot",
        headers=_auth_headers(),
        params={"trace_limit": 2},
    )
    assert snapshot.status_code == 200, snapshot.text
    snapshot_payload = snapshot.json()
    assert snapshot_payload["health"]["registered_layers"] == health.json()["registered_layers"]
    assert snapshot_payload["recent_traces"][0]["trace_id"] == "serve-cognitive-trace"

    layers = client.get("/sdk/cognitive/layers", headers=_auth_headers())
    assert layers.status_code == 200, layers.text
    expected_layer_ids = {
        "prana",
        "indriya",
        "dhyana",
        "manas",
        "ahamkara",
        "sankalpa",
        "buddhi",
        "viveka",
        "sabha",
        "karma",
        "chitta",
        "atman",
        "bhava_monitor",
    }
    assert {row["layer_id"] for row in layers.json()["layers"]} == expected_layer_ids

    layer_state = client.get(
        "/sdk/cognitive/layers/chitta",
        headers=_auth_headers(),
        params={"limit": 3},
    )
    assert layer_state.status_code == 200, layer_state.text
    assert layer_state.json()["layer_id"] == "chitta"
    assert "stats" in layer_state.json()["state"]

    stack_state = client.get(
        "/sdk/cognitive/state",
        headers=_auth_headers(),
        params={"limit": 2},
    )
    assert stack_state.status_code == 200, stack_state.text
    assert set(stack_state.json()["layer_states"]) == expected_layer_ids

    assert client.get("/sdk/cognitive/goals", headers=_auth_headers()).status_code == 200
    assert client.get("/sdk/cognitive/karma", headers=_auth_headers()).status_code == 200
    assert client.get("/sdk/cognitive/chitta", headers=_auth_headers()).status_code == 200
    assert client.get("/sdk/cognitive/identity", headers=_auth_headers()).status_code == 200
    assert client.get("/sdk/cognitive/functional-state", headers=_auth_headers()).status_code == 200


def test_serve_sdk_agent_discovery_endpoints(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    seed_builtin_agents(app.state.settings, force=True)
    client = TestClient(app)

    unauthorized = client.get("/sdk/agents")
    assert unauthorized.status_code == 401

    unauthorized_catalog = client.get("/sdk/agents/builtin-catalog")
    assert unauthorized_catalog.status_code == 401

    catalog = client.get(
        "/sdk/agents/builtin-catalog",
        headers=_auth_headers(),
        params={"domain": "healthcare"},
    )
    assert catalog.status_code == 200, catalog.text
    assert [row["slug"] for row in catalog.json()["definitions"]] == ["healthcare-intelligence"]

    catalog_status = client.get(
        "/sdk/agents/builtin-catalog/status",
        headers=_auth_headers(),
    )
    assert catalog_status.status_code == 200, catalog_status.text
    status_payload = catalog_status.json()
    assert status_payload["total"] == 30
    assert status_payload["registered_count"] == 30
    assert status_payload["prompt_pack_count"] == 30

    builtin_planning = client.get(
        "/sdk/agents/builtin-catalog/planning",
        headers=_auth_headers(),
    )
    assert builtin_planning.status_code == 200, builtin_planning.text
    assert builtin_planning.json()["agent_id"] == "agent-builtin-catalog-planning"

    builtin_prompt = client.get(
        "/sdk/agents/builtin-catalog/planning/prompt",
        headers=_auth_headers(),
    )
    assert builtin_prompt.status_code == 200, builtin_prompt.text
    assert builtin_prompt.json()["prompt_id"] == "agents.catalog.planning"
    assert "PlanningAgent" in builtin_prompt.json()["system"]

    listed = client.get(
        "/sdk/agents",
        headers=_auth_headers(),
        params={"tag": CAPABILITY_CATALOG_TAG, "domain": "healthcare"},
    )
    assert listed.status_code == 200, listed.text
    agents = listed.json()["agents"]
    assert [agent["slug"] for agent in agents] == ["healthcare-intelligence"]
    assert agents[0]["capabilities"]["safety_profile"] == "advisory_read_only"

    planning = client.get("/sdk/agents/planning", headers=_auth_headers())
    assert planning.status_code == 200, planning.text
    assert planning.json()["name"] == "PlanningAgent"

    prompts = client.get("/sdk/agents/planning/prompts", headers=_auth_headers())
    assert prompts.status_code == 200, prompts.text
    payload = prompts.json()
    assert payload["pack_id"] == "prompts.planning"
    assert "PlanningAgent" in payload["system"]

    policy = client.get("/sdk/agents/planning/run-policy", headers=_auth_headers())
    assert policy.status_code == 200, policy.text
    assert policy.json()["default_sdk_runnable"] is True
    assert policy.json()["blocked_tools"] == []


def test_serve_sdk_agent_run_endpoint(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    seed_builtin_agents(app.state.settings, force=True)

    def fake_call_agent(
        self,  # noqa: ANN001
        to_agent_id: str,
        intent: str,
        payload: dict,
        **kwargs,
    ) -> CallResult:
        return CallResult(
            message_id="serve-sdk-msg",
            trace_id="serve-sdk-trace",
            to_agent_id=to_agent_id,
            intent=intent,
            status="completed",
            execution=ExecutionResult(
                message_id="serve-sdk-msg",
                task_id="task_serve-sdk-msg",
                context_id="ctx_serve-sdk-msg",
                to_agent_id=to_agent_id,
                intent=intent,
                status="completed",
                result={
                    "text": f"served {payload['query']}",
                    "terminal_reason": "stop",
                },
            ),
        )

    monkeypatch.setattr("brain.agent_builder.runtime.AgentRuntime.call_agent", fake_call_agent)
    client = TestClient(app)

    unauthorized = client.post(
        "/sdk/agents/planning/run",
        json={"query": "Plan it."},
    )
    assert unauthorized.status_code == 401

    response = client.post(
        "/sdk/agents/planning/run",
        headers=_auth_headers(),
        json={"query": "Plan it."},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["agent_slug"] == "planning"
    assert payload["status"] == "completed"
    assert payload["text"] == "served Plan it."
    assert payload["message_id"] == "serve-sdk-msg"


def test_serve_auth_accepts_copied_json_token_values(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    quoted = client.get("/cli/schema", headers={"Authorization": 'Bearer "test-token"'})
    assert quoted.status_code == 200

    json_file = client.get("/cli/schema", headers={"X-SB-Token": '{"token": "test-token"}'})
    assert json_file.status_code == 200


def test_serve_ws_auth_accepts_copied_json_token_values(
    test_env,
) -> None:  # test-ok: smoke/integration coverage, see surrounding context
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    copied_json_token = quote('{"token": "test-token"}')
    with client.websocket_connect(f"/ws?token={copied_json_token}"):
        pass


def test_serve_superpowers_status_endpoint(test_env, monkeypatch) -> None:
    _ = test_env
    monkeypatch.setattr("brain.superpowers.harness_router.shutil.which", lambda _binary: None)
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    unauthorized = client.get("/superpowers/status")
    assert unauthorized.status_code == 401

    response = client.get("/superpowers/status", headers=_auth_headers())
    assert response.status_code == 200
    payload = response.json()
    ids = {row["id"] for row in payload["harnesses"]}
    assert {"claude", "codex"}.issubset(ids)
    assert "sb harness list --extended" in payload["commands"]
    assert isinstance(payload["sessions"], list)


def test_serve_adds_security_headers(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    csp = response.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "connect-src 'self'" in csp


def test_docs_site_skips_frame_deny_header(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    response = client.get("/docs-site/does-not-exist")

    assert response.status_code in {404, 307}
    assert "X-Frame-Options" not in response.headers
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_serve_cli_run_read_only_command(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    response = client.post(
        "/cli/run",
        headers=_auth_headers(),
        json={"argv": ["doctor", "--help"], "stream": False},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["effect"] == "read_only"
    assert payload["exit_code"] == 0
    assert "doctor [OPTIONS]" in payload["stdout"]


def test_serve_cli_run_memory_stats_is_read_only(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    response = client.post(
        "/cli/run",
        headers=_auth_headers(),
        json={"argv": ["memory", "stats", "--help"], "stream": False},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["effect"] == "read_only"
    assert payload["exit_code"] == 0


def test_serve_cli_run_travel_plan_is_read_only(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    response = client.post(
        "/cli/run",
        headers=_auth_headers(),
        json={"argv": ["travel", "plan", "--help"], "stream": False},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["effect"] == "read_only"
    assert payload["exit_code"] == 0


def test_serve_cli_run_approval_flow(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    blocked = client.post(
        "/cli/run",
        headers=_auth_headers(),
        json={"argv": ["backup", "--help"], "stream": False},
    )
    assert blocked.status_code == 409
    detail = blocked.json()["detail"]
    assert detail["status"] == "approval_required"
    request_id = detail["approval_request_id"]

    inbox = client.get("/approvals", headers=_auth_headers())
    assert inbox.status_code == 200
    pending = inbox.json()["approvals"]
    assert any(row["request_id"] == request_id for row in pending)

    approved = client.post(
        f"/approvals/{request_id}/approve",
        headers=_auth_headers(),
        json={},
    )
    assert approved.status_code == 200
    assert approved.json()["ok"] is True

    allowed = client.post(
        "/cli/run",
        headers=_auth_headers(),
        json={
            "argv": ["backup", "--help"],
            "approval_request_id": request_id,
            "stream": False,
        },
    )
    assert allowed.status_code == 200
    assert allowed.json()["exit_code"] == 0


def test_serve_approval_detail_normalizes_preview_fields(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    request_id = app.state.services.approval_policy.create_approval_request(
        session_id="serve_approval_detail",
        agent_id="serve_chat",
        tool_name="write_file",
        person_id="local_ui",
        payload={
            "display": "write_file via web chat",
            "reason": "Web chat turn requested a write-capable tool.",
            "pattern": "sb.serve.chat:write_file",
            "tool_arguments": {"path": "note.txt"},
            "tool_diff": "--- a/note.txt\n+++ b/note.txt\n+hello\n",
            "chat_turn": {
                "message": "Please write hello to note.txt",
                "provider": "openai",
                "model": "gpt-5-mini",
            },
        },
    )

    inbox = client.get("/approvals", headers=_auth_headers())
    assert inbox.status_code == 200
    listed = next(row for row in inbox.json()["approvals"] if row["request_id"] == request_id)
    assert listed["display"] == "write_file via web chat"
    assert listed["preview_kind"] == "diff"
    assert listed["persist_rule_supported"] is True
    assert listed["default_rule_scope"] == "person"
    assert [row["value"] for row in listed["rule_scope_options"]] == ["agent", "person", "global"]

    detail = client.get(f"/approvals/{request_id}", headers=_auth_headers())
    assert detail.status_code == 200
    approval = detail.json()["approval"]
    assert approval["reason"] == "Web chat turn requested a write-capable tool."
    assert approval["preview_title"] == "Diff preview"
    assert "+hello" in approval["preview_text"]
    assert approval["chat_message"] == "Please write hello to note.txt"
    assert approval["chat_provider"] == "openai"
    assert approval["chat_model"] == "gpt-5-mini"
    assert approval["tool_arguments"] == {"path": "note.txt"}
    assert (
        approval["rule_scope_options"][1]["description"]
        == "Future matching requests for operator `local_ui` only."
    )


def test_serve_chat_session_messages_endpoint(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    event_log = _app_event_log(app)
    session_id = "serve_test_session"
    event_log.log_chat_session(
        session_id=session_id,
        provider="openai",
        model="gpt-5-mini",
        web_mode="off",
        title="Serve session",
    )
    event_log.log_chat_message(session_id=session_id, role="user", content="hello")
    event_log.log_chat_message(session_id=session_id, role="assistant", content="hi there")

    response = client.get(f"/chat/sessions/{session_id}/messages", headers=_auth_headers())
    assert response.status_code == 200
    payload = response.json()
    assert payload["session_id"] == session_id
    assert len(payload["messages"]) == 2
    assert payload["messages"][0]["role"] == "user"
    assert payload["messages"][1]["role"] == "assistant"


def test_chat_session_detail_synthesizes_completed_turn_without_assistant_row(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    event_log = _app_event_log(app)
    session_store = _app_session_store(app)
    session_id = "serve_completed_only"
    event_log.log_chat_session(
        session_id=session_id,
        provider="openai",
        model="gpt-5-mini",
        web_mode="off",
        title="Completed only",
    )
    event_log.log_chat_message(session_id, "user", "What happened?")
    session_store.append_event(
        session_id,
        "completed",
        {
            "session_id": session_id,
            "text": "A synthetic assistant answer.",
            "local_citations": [],
            "web_citations": [],
        },
    )

    response = client.get(f"/chat/sessions/{session_id}", headers=_auth_headers())
    assert response.status_code == 200
    payload = response.json()

    assistant_messages = [row for row in payload["messages"] if row["role"] == "assistant"]
    assert assistant_messages
    assert assistant_messages[-1]["content"] == "A synthetic assistant answer."
    assert assistant_messages[-1]["metadata"]["synthetic_from_completed"] is True


def test_serve_a2a_well_known_and_agent_card_endpoints(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="Serve A2A Agent",
        description="Agent exposed through serve A2A routes",
        capabilities=CapabilitiesSpec(intents=["serve_summary"]),
    )
    registry.register_agent(manifest)

    well_known = client.get("/.well-known/agent-card.json")
    assert well_known.status_code == 200
    assert well_known.headers["cache-control"] == "public, max-age=300"
    assert well_known.headers["etag"]
    cached_well_known = client.get(
        "/.well-known/agent-card.json",
        headers={"If-None-Match": well_known.headers["etag"]},
    )
    assert cached_well_known.status_code == 304
    well_known_payload = well_known.json()
    assert well_known_payload["name"] == "SecondBrain A2A Gateway"
    assert well_known_payload["supportedInterfaces"][0]["protocolBinding"] == "HTTP+JSON"
    assert well_known_payload["signatures"]
    assert well_known_payload["signatures"][0]["protected"]
    assert well_known_payload["signatures"][0]["signature"]
    assert "bearerAuth" in well_known_payload["securitySchemes"]
    assert "sbTokenAuth" in well_known_payload["securitySchemes"]
    assert {"schemes": {"bearerAuth": {"list": []}}} in well_known_payload["securityRequirements"]
    assert {"schemes": {"sbTokenAuth": {"list": []}}} in well_known_payload["securityRequirements"]

    blocked = client.get(f"/a2a/agents/{manifest.id}/extendedAgentCard")
    assert blocked.status_code == 401
    assert "WWW-Authenticate" not in blocked.headers

    missing_version = client.get(
        f"/a2a/agents/{manifest.id}/extendedAgentCard",
        headers=_auth_headers(),
    )
    assert missing_version.status_code == 400
    assert missing_version.json()["error"]["details"][0]["reason"] == "VERSION_NOT_SUPPORTED"

    gateway_extended = client.get(
        "/a2a/extendedAgentCard",
        headers={**_auth_headers(), "A2A-Version": "1.0"},
    )
    assert gateway_extended.status_code == 200
    assert gateway_extended.headers["cache-control"] == "private, max-age=60"
    assert gateway_extended.headers["etag"]
    assert gateway_extended.json()["name"] == "SecondBrain A2A Gateway"
    assert "agent_id" not in gateway_extended.json()

    fetched = client.get(
        f"/a2a/agents/{manifest.id}/extendedAgentCard",
        headers={**_auth_headers(), "A2A-Version": "1.0"},
    )
    assert fetched.status_code == 200
    fetched_card = fetched.json()
    assert fetched_card["name"] == "Serve A2A Agent"
    assert fetched_card["signatures"][0]["protected"]
    bindings = {item["protocolBinding"]: item for item in fetched_card["supportedInterfaces"]}
    assert bindings["HTTP+JSON"]["url"].endswith(f"/a2a/agents/{manifest.id}")
    assert bindings["HTTP+JSON"]["protocolVersion"] == "1.0"
    assert bindings["JSONRPC"]["url"].endswith(f"/a2a/agents/{manifest.id}/jsonrpc")
    assert bindings["JSONRPC"]["protocolVersion"] == "1.0"
    assert fetched_card["capabilities"]["streaming"] is True
    assert fetched_card["capabilities"]["pushNotifications"] is True
    assert "stateTransitionHistory" not in fetched_card["capabilities"]
    assert "supportsAuthenticatedExtendedCard" not in fetched_card


def test_serve_a2a_well_known_advertises_custom_grpc_binding_when_enabled(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True, grpc_port=50051)
    client = TestClient(app)

    payload = client.get("/.well-known/agent-card.json").json()
    bindings = {item["protocolBinding"]: item for item in payload["supportedInterfaces"]}

    assert "HTTP+JSON" in bindings
    assert "JSONRPC" in bindings
    grpc_binding = "https://secondbrain.local/a2a/bindings/grpc-struct/v1"
    assert bindings[grpc_binding]["url"].startswith("grpc://")
    assert bindings[grpc_binding]["url"].endswith(":50051")


def test_serve_a2a_task_endpoints_and_push_configs(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="Serve Task Agent",
        description="Task-capable agent for serve A2A routes",
        capabilities=CapabilitiesSpec(intents=["Summarize release notes"]),
    )
    registry.register_agent(manifest)

    protocol_headers = {**_auth_headers(), "A2A-Version": "1.0"}
    send_body = {
        "message": {
            "messageId": "msg_serve_1",
            "contextId": "ctx_serve_1",
            "role": "ROLE_USER",
            "parts": [
                {"text": "Summarize release notes", "mediaType": "text/plain"},
                {"data": {"topic": "release-notes"}, "mediaType": "application/json"},
            ],
            "referenceTaskIds": ["task_prior_1"],
        },
        "configuration": {
            "historyLength": 10,
            "acceptedOutputModes": ["text/plain", "application/json"],
        },
        "metadata": {"source": "serve_api_test"},
    }
    sent = client.post(
        f"/a2a/agents/{manifest.id}/message:send",
        headers=protocol_headers,
        json=send_body,
    )
    assert sent.status_code == 200
    sent_payload = sent.json()
    assert set(sent_payload) == {"task"}
    task_id = sent_payload["task"]["id"]
    assert sent_payload["task"]["contextId"] == "ctx_serve_1"
    assert sent_payload["task"]["history"][0]["messageId"] == "msg_serve_1"

    duplicate_sent = client.post(
        f"/a2a/agents/{manifest.id}/message:send",
        headers=protocol_headers,
        json=send_body,
    )
    assert duplicate_sent.status_code == 200
    assert duplicate_sent.json()["task"]["id"] == task_id

    fetched = client.get(
        f"/a2a/tasks/{quote(task_id, safe='')}",
        headers=protocol_headers,
        params={"historyLength": 10, "tenant": manifest.id},
    )
    assert fetched.status_code == 200
    assert fetched.json()["id"] == task_id

    listed = client.get(
        "/a2a/tasks",
        headers=protocol_headers,
        params={"contextId": "ctx_serve_1", "pageSize": 10, "tenant": manifest.id},
    )
    assert listed.status_code == 200
    assert any(task["id"] == task_id for task in listed.json()["tasks"])

    subscribed = client.post(
        f"/a2a/tasks/{quote(task_id, safe='')}:subscribe",
        headers=protocol_headers,
        params={"tenant": manifest.id, "timeoutSeconds": 0.2},
    )
    assert subscribed.status_code == 200
    assert subscribed.headers["content-type"].startswith("text/event-stream")
    assert f'"id": "{task_id}"' in subscribed.text

    created_config = client.post(
        f"/a2a/tasks/{quote(task_id, safe='')}/pushNotificationConfigs",
        headers=protocol_headers,
        json={
            "tenant": manifest.id,
            "url": "https://client.example.com/a2a/webhook",
            "token": "tok_123",
            "authentication": {"scheme": "Bearer", "credentials": "secret"},
            "metadata": {"source": "serve"},
        },
    )
    assert created_config.status_code == 200
    config_id = created_config.json()["id"]

    fetched_config = client.get(
        f"/a2a/tasks/{quote(task_id, safe='')}/pushNotificationConfigs/{config_id}",
        headers=protocol_headers,
        params={"tenant": manifest.id},
    )
    assert fetched_config.status_code == 200
    assert fetched_config.json()["taskId"] == task_id

    listed_configs = client.get(
        f"/a2a/tasks/{quote(task_id, safe='')}/pushNotificationConfigs",
        headers=protocol_headers,
        params={"tenant": manifest.id},
    )
    assert listed_configs.status_code == 200
    assert listed_configs.json()["configs"][0]["id"] == config_id

    protocol_sent = client.post(
        f"/a2a/agents/{manifest.id}/message:send",
        headers=protocol_headers,
        json={
            "message": {
                "messageId": "msg_protocol_1",
                "contextId": "ctx_protocol_1",
                "role": "ROLE_USER",
                "parts": [{"text": "Summarize protocol notes", "mediaType": "text/plain"}],
            },
            "configuration": {"returnImmediately": True, "historyLength": 10},
        },
    )
    assert protocol_sent.status_code == 200
    assert protocol_sent.headers["content-type"].startswith("application/a2a+json")
    assert protocol_sent.headers["a2a-version"] == "1.0"
    protocol_payload = protocol_sent.json()
    assert set(protocol_payload) == {"task"}
    protocol_task_id = protocol_payload["task"]["id"]

    version_rejected = client.get(
        f"/a2a/agents/{manifest.id}/tasks/{quote(protocol_task_id, safe='')}",
        headers={**_auth_headers(), "A2A-Version": "9.9"},
    )
    assert version_rejected.status_code == 400
    assert version_rejected.json()["error"]["details"][0]["reason"] == "VERSION_NOT_SUPPORTED"

    protocol_fetched = client.get(
        f"/a2a/agents/{manifest.id}/tasks/{quote(protocol_task_id, safe='')}",
        headers=protocol_headers,
        params={"historyLength": 10},
    )
    assert protocol_fetched.status_code == 200
    assert protocol_fetched.json()["id"] == protocol_task_id

    protocol_listed = client.get(
        f"/a2a/agents/{manifest.id}/tasks",
        headers=protocol_headers,
        params={"contextId": "ctx_protocol_1", "pageSize": 10},
    )
    assert protocol_listed.status_code == 200
    assert [row["id"] for row in protocol_listed.json()["tasks"]] == [protocol_task_id]

    protocol_subscribed = client.post(
        f"/a2a/agents/{manifest.id}/tasks/{quote(protocol_task_id, safe='')}:subscribe",
        headers=protocol_headers,
        params={"timeoutSeconds": 0.2},
    )
    assert protocol_subscribed.status_code == 200
    assert protocol_subscribed.headers["content-type"].startswith("text/event-stream")
    assert f'"id": "{protocol_task_id}"' in protocol_subscribed.text

    protocol_config = client.post(
        f"/a2a/agents/{manifest.id}/tasks/{quote(protocol_task_id, safe='')}"
        "/pushNotificationConfigs",
        headers=protocol_headers,
        json={
            "id": "cfg_protocol_1",
            "tenant": manifest.id,
            "taskId": protocol_task_id,
            "url": "https://client.example.com/a2a/protocol-webhook",
            "token": "tok_protocol",
            "authentication": {"scheme": "Bearer", "credentials": "protocol-secret"},
        },
    )
    assert protocol_config.status_code == 200
    assert protocol_config.json()["id"] == "cfg_protocol_1"
    assert protocol_config.json()["tenant"] == manifest.id
    assert protocol_config.json()["taskId"] == protocol_task_id
    assert "metadata" not in protocol_config.json()

    protocol_configs = client.get(
        f"/a2a/agents/{manifest.id}/tasks/{quote(protocol_task_id, safe='')}"
        "/pushNotificationConfigs",
        headers=protocol_headers,
    )
    assert protocol_configs.status_code == 200
    assert protocol_configs.json()["configs"][0]["id"] == "cfg_protocol_1"

    protocol_config_fetched = client.get(
        f"/a2a/agents/{manifest.id}/tasks/{quote(protocol_task_id, safe='')}"
        "/pushNotificationConfigs/cfg_protocol_1",
        headers=protocol_headers,
    )
    assert protocol_config_fetched.status_code == 200
    assert protocol_config_fetched.json()["url"].endswith("/protocol-webhook")

    protocol_canceled = client.post(
        f"/a2a/agents/{manifest.id}/tasks/{quote(protocol_task_id, safe='')}:cancel",
        headers=protocol_headers,
        json={"metadata": {"reason": "protocol test"}},
    )
    assert protocol_canceled.status_code == 200
    assert protocol_canceled.json()["status"]["state"] == "TASK_STATE_CANCELED"

    protocol_deleted = client.delete(
        f"/a2a/agents/{manifest.id}/tasks/{quote(protocol_task_id, safe='')}"
        "/pushNotificationConfigs/cfg_protocol_1",
        headers=protocol_headers,
    )
    assert protocol_deleted.status_code == 200
    assert protocol_deleted.json() == {}

    canceled = client.post(
        f"/a2a/tasks/{quote(task_id, safe='')}:cancel",
        headers=protocol_headers,
        params={"tenant": manifest.id},
        json={"metadata": {"reason": "no longer needed"}},
    )
    assert canceled.status_code == 200
    assert canceled.json()["status"]["state"] == "TASK_STATE_CANCELED"

    deleted = client.delete(
        f"/a2a/tasks/{quote(task_id, safe='')}/pushNotificationConfigs/{config_id}",
        headers=protocol_headers,
        params={"tenant": manifest.id},
    )
    assert deleted.status_code == 200
    assert deleted.json() == {}


def test_serve_a2a_protocol_errors_use_protocol_envelopes(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="Serve Error Agent",
        description="Agent for A2A error-shape validation",
        capabilities=CapabilitiesSpec(intents=["Validate errors"]),
    )
    registry.register_agent(manifest)

    protocol_headers = {**_auth_headers(), "A2A-Version": "1.0"}
    invalid_body = client.post(
        f"/a2a/agents/{manifest.id}/message:send",
        headers={**protocol_headers, "Content-Type": "application/a2a+json"},
        json={"configuration": {"historyLength": 10}},
    )
    assert invalid_body.status_code == 400
    assert invalid_body.headers["content-type"].startswith("application/a2a+json")
    invalid_body_error = invalid_body.json()["error"]
    assert invalid_body_error["status"] == "INVALID_ARGUMENT"
    assert invalid_body_error["details"][0]["reason"] == "INVALID_ARGUMENT"
    assert invalid_body_error["details"][1]["@type"] == "type.googleapis.com/google.rpc.BadRequest"
    assert invalid_body_error["details"][1]["fieldViolations"][0]["field"] == "message"

    bad_content_type = client.post(
        f"/a2a/agents/{manifest.id}/message:send",
        headers={**protocol_headers, "Content-Type": "text/plain"},
        content="{}",
    )
    assert bad_content_type.status_code == 400
    assert bad_content_type.json()["error"]["details"][0]["reason"] == "CONTENT_TYPE_NOT_SUPPORTED"

    invalid_query = client.get(
        f"/a2a/agents/{manifest.id}/tasks",
        headers=protocol_headers,
        params={"pageSize": 0},
    )
    assert invalid_query.status_code == 400
    query_error = invalid_query.json()["error"]
    assert query_error["details"][0]["reason"] == "INVALID_ARGUMENT"
    assert query_error["details"][1]["fieldViolations"][0]["field"] == "query.pageSize"

    invalid_rpc = client.post(
        "/a2a/jsonrpc",
        headers={**protocol_headers, "Content-Type": "application/json"},
        json={"jsonrpc": "2.0", "id": "bad-rpc-1", "params": {}},
    )
    assert invalid_rpc.status_code == 200
    invalid_rpc_error = invalid_rpc.json()["error"]
    assert invalid_rpc.json()["id"] == "bad-rpc-1"
    assert invalid_rpc_error["code"] == -32602
    assert invalid_rpc_error["data"][0]["reason"] == "INVALID_ARGUMENT"
    assert invalid_rpc_error["data"][1]["@type"] == "type.googleapis.com/google.rpc.BadRequest"

    bad_rpc_content_type = client.post(
        "/a2a/jsonrpc",
        headers={**protocol_headers, "Content-Type": "application/a2a+json"},
        content='{"jsonrpc":"2.0","id":"bad-rpc-2","method":"GetTask","params":{}}',
    )
    assert bad_rpc_content_type.status_code == 200
    rpc_media_error = bad_rpc_content_type.json()["error"]
    assert rpc_media_error["code"] == -32602
    assert rpc_media_error["data"][0]["reason"] == "CONTENT_TYPE_NOT_SUPPORTED"


def test_serve_a2a_sse_and_jsonrpc_endpoints(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="Serve Streaming Agent",
        description="Agent for A2A SSE and JSON-RPC routes",
        capabilities=CapabilitiesSpec(intents=["Summarize launch notes"]),
    )
    registry.register_agent(manifest)

    protocol_headers = {**_auth_headers(), "A2A-Version": "1.0"}
    sent = client.post(
        f"/a2a/agents/{manifest.id}/message:stream",
        headers=protocol_headers,
        params={"timeoutSeconds": 0.2},
        json={
            "message": {
                "messageId": "msg_stream_1",
                "contextId": "ctx_stream_1",
                "role": "ROLE_USER",
                "parts": [{"text": "Summarize launch notes", "mediaType": "text/plain"}],
            },
            "configuration": {
                "historyLength": 10,
                "acceptedOutputModes": ["text/plain", "application/json"],
            },
        },
    )
    assert sent.status_code == 200
    assert sent.headers["content-type"].startswith("text/event-stream")
    assert "data:" in sent.text
    assert '"task"' in sent.text
    assert "event: send_result" not in sent.text
    assert "event: done" not in sent.text

    send_payload = client.post(
        f"/a2a/agents/{manifest.id}/message:send",
        headers=protocol_headers,
        json={
            "message": {
                "messageId": "msg_rpc_1",
                "contextId": "ctx_rpc_1",
                "role": "ROLE_USER",
                "parts": [{"text": "Summarize launch notes", "mediaType": "text/plain"}],
            },
            "configuration": {"historyLength": 10},
        },
    ).json()
    task_id = send_payload["task"]["id"]

    event_stream = client.post(
        f"/a2a/tasks/{quote(task_id, safe='')}:subscribe",
        headers=protocol_headers,
        params={"timeoutSeconds": 0.2, "tenant": manifest.id},
    )
    assert event_stream.status_code == 200
    assert event_stream.headers["content-type"].startswith("text/event-stream")
    assert "data:" in event_stream.text
    assert f'"id": "{task_id}"' in event_stream.text

    rpc_get = client.post(
        "/a2a/jsonrpc",
        headers=protocol_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "GetTask",
            "params": {"tenant": manifest.id, "id": task_id, "historyLength": 10},
        },
    )
    assert rpc_get.status_code == 200
    rpc_get_payload = rpc_get.json()
    assert rpc_get_payload["result"]["id"] == task_id

    rpc_card = client.post(
        "/a2a/jsonrpc",
        headers=protocol_headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "GetExtendedAgentCard",
            "params": {"tenant": manifest.id},
        },
    )
    assert rpc_card.status_code == 200
    assert rpc_card.json()["result"]["name"] == "Serve Streaming Agent"

    protocol_rpc_send = client.post(
        f"/a2a/agents/{manifest.id}/jsonrpc",
        headers=protocol_headers,
        json={
            "jsonrpc": "2.0",
            "id": "send-1",
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": "msg_rpc_protocol_1",
                    "contextId": "ctx_rpc_protocol_1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "Summarize protocol launch notes"}],
                },
                "configuration": {"returnImmediately": True, "historyLength": 10},
            },
        },
    )
    assert protocol_rpc_send.status_code == 200
    protocol_rpc_payload = protocol_rpc_send.json()
    assert set(protocol_rpc_payload["result"]) == {"task"}
    protocol_rpc_task_id = protocol_rpc_payload["result"]["task"]["id"]

    protocol_rpc_stream = client.post(
        f"/a2a/agents/{manifest.id}/jsonrpc",
        headers=protocol_headers,
        params={"timeoutSeconds": 0.2},
        json={
            "jsonrpc": "2.0",
            "id": "stream-1",
            "method": "SendStreamingMessage",
            "params": {
                "message": {
                    "messageId": "msg_rpc_stream_protocol_1",
                    "contextId": "ctx_rpc_stream_protocol_1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "Stream protocol launch notes"}],
                },
                "configuration": {"returnImmediately": True, "historyLength": 10},
            },
        },
    )
    assert protocol_rpc_stream.status_code == 200
    assert protocol_rpc_stream.headers["content-type"].startswith("text/event-stream")
    assert '"jsonrpc": "2.0"' in protocol_rpc_stream.text
    assert '"id": "stream-1"' in protocol_rpc_stream.text
    assert '"result": {"task"' in protocol_rpc_stream.text

    protocol_rpc_get = client.post(
        f"/a2a/agents/{manifest.id}/jsonrpc",
        headers=protocol_headers,
        json={
            "jsonrpc": "2.0",
            "id": "get-1",
            "method": "GetTask",
            "params": {"id": protocol_rpc_task_id, "historyLength": 10},
        },
    )
    assert protocol_rpc_get.status_code == 200
    assert protocol_rpc_get.json()["result"]["id"] == protocol_rpc_task_id

    protocol_rpc_card = client.post(
        f"/a2a/agents/{manifest.id}/jsonrpc",
        headers=protocol_headers,
        json={
            "jsonrpc": "2.0",
            "id": "card-1",
            "method": "GetExtendedAgentCard",
            "params": {},
        },
    )
    assert protocol_rpc_card.status_code == 200
    protocol_rpc_card_payload = protocol_rpc_card.json()["result"]
    assert protocol_rpc_card_payload["name"] == "Serve Streaming Agent"
    assert "agent_id" not in protocol_rpc_card_payload

    protocol_rpc_missing_version = client.post(
        f"/a2a/agents/{manifest.id}/jsonrpc",
        headers=_auth_headers(),
        json={
            "jsonrpc": "2.0",
            "id": "version-1",
            "method": "GetTask",
            "params": {"id": protocol_rpc_task_id},
        },
    )
    assert protocol_rpc_missing_version.status_code == 200
    assert protocol_rpc_missing_version.json()["error"]["code"] == -32009


def test_serve_a2a_subscribe_uses_protocol_post(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="Serve Replay Agent",
        description="Agent for A2A SSE replay routes",
        capabilities=CapabilitiesSpec(intents=["Replay launch notes"]),
    )
    registry.register_agent(manifest)

    protocol_headers = {**_auth_headers(), "A2A-Version": "1.0"}
    send_payload = client.post(
        f"/a2a/agents/{manifest.id}/message:send",
        headers=protocol_headers,
        json={
            "message": {
                "messageId": "msg_replay_1",
                "contextId": "ctx_replay_1",
                "role": "ROLE_USER",
                "parts": [{"text": "Replay launch notes", "mediaType": "text/plain"}],
            }
        },
    ).json()
    task_id = send_payload["task"]["id"]

    get_attempt = client.get(
        f"/a2a/tasks/{quote(task_id, safe='')}:subscribe",
        headers=protocol_headers,
        params={"tenant": manifest.id, "timeoutSeconds": 0.2},
    )
    assert get_attempt.status_code == 404

    subscribed = client.post(
        f"/a2a/tasks/{quote(task_id, safe='')}:subscribe",
        headers=protocol_headers,
        params={"tenant": manifest.id, "timeoutSeconds": 0.2},
    )
    assert subscribed.status_code == 200
    assert subscribed.headers["content-type"].startswith("text/event-stream")
    assert f'"id": "{task_id}"' in subscribed.text
    assert '"TASK_STATE_SUBMITTED"' in subscribed.text


def test_serve_a2a_sse_tails_journal_for_isolated_broker_updates(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="Serve Hybrid Tail Agent",
        description="Agent for A2A SSE cross-broker replay routes",
        capabilities=CapabilitiesSpec(intents=["Tail launch notes"]),
    )
    registry.register_agent(manifest)

    protocol_headers = {**_auth_headers(), "A2A-Version": "1.0"}
    send_payload = client.post(
        f"/a2a/agents/{manifest.id}/message:send",
        headers=protocol_headers,
        json={
            "message": {
                "messageId": "msg_tail_1",
                "contextId": "ctx_tail_1",
                "role": "ROLE_USER",
                "parts": [{"text": "Tail launch notes", "mediaType": "text/plain"}],
            }
        },
    ).json()
    task_id = send_payload["task"]["id"]
    message_id = task_id.removeprefix("task_")

    def _ack_from_isolated_broker() -> None:
        time.sleep(0.2)
        _app_a2a_bus(app, live_events=A2ALiveEventBroker()).ack(
            message_id=message_id,
            result={"status": "tailed"},
        )

    worker = threading.Thread(target=_ack_from_isolated_broker, daemon=True)
    worker.start()

    tailed = client.post(
        f"/a2a/tasks/{quote(task_id, safe='')}:subscribe",
        headers=protocol_headers,
        params={"tenant": manifest.id, "timeoutSeconds": 1.5},
    )
    assert tailed.status_code == 200
    assert '"TASK_STATE_COMPLETED"' in tailed.text
    assert '{"status": "tailed"}' in tailed.text or '"status":"tailed"' in tailed.text


def test_serve_n8n_inbound_tools_default_deny(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_N8N_INBOUND_ALLOWED_TOOLS", raising=False)

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            tool_id="vault.search",
            name="Vault Search",
            description="Search the vault",
            safety_class=SafetyClass.READ_ONLY,
            args_schema=[ToolArgSchema(name="query", required=True)],
        ),
        lambda query: {"items": [query]},
    )
    monkeypatch.setattr("brain.serve.routers.n8n.get_default_registry", lambda: registry)

    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    listed = client.get("/integrations/n8n/tools", headers=_auth_headers())
    assert listed.status_code == 200
    assert listed.json()["tools"] == []
    assert listed.json()["default_deny"] is True

    blocked = client.post(
        "/integrations/n8n/tools/vault.search/invoke",
        headers=_auth_headers(),
        json={"args": {"query": "notes"}},
    )
    assert blocked.status_code == 403
    assert "not allowlisted" in blocked.json()["detail"]


def test_serve_n8n_inbound_tools_require_approval_for_writes(test_env, monkeypatch) -> None:
    monkeypatch.setenv("SB_N8N_INBOUND_ALLOWED_TOOLS", "vault.write")

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            tool_id="vault.write",
            name="Vault Write",
            description="Write to the vault",
            safety_class=SafetyClass.DESTRUCTIVE,
            args_schema=[
                ToolArgSchema(name="path", required=True),
                ToolArgSchema(name="content", required=True),
            ],
        ),
        lambda path, content: {"path": path, "bytes": len(content)},
    )
    monkeypatch.setattr("brain.serve.routers.n8n.get_default_registry", lambda: registry)

    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    pending = client.post(
        "/integrations/n8n/tools/vault.write/invoke",
        headers=_auth_headers(),
        json={"args": {"path": "note.md", "content": "hello"}},
    )
    assert pending.status_code == 409
    detail = pending.json()["detail"]
    assert detail["status"] == "approval_required"
    request_id = detail["approval_request_id"]

    approved = client.post(
        f"/approvals/{request_id}/approve",
        headers=_auth_headers(),
        json={},
    )
    assert approved.status_code == 200
    assert approved.json()["ok"] is True

    allowed = client.post(
        "/integrations/n8n/tools/vault.write/invoke",
        headers=_auth_headers(),
        json={
            "args": {"path": "note.md", "content": "hello"},
            "approval_request_id": request_id,
        },
    )
    assert allowed.status_code == 200
    payload = allowed.json()
    assert payload["success"] is True
    assert payload["data"]["path"] == "note.md"

    event_log = _app_event_log(app)
    rows = event_log.list_tool_calls(tool_name="vault.write", session_id="serve:n8n", limit=5)
    assert rows
    metadata = json.loads(str(rows[0].get("metadata_json") or "{}"))
    assert metadata["trace_id"]
    assert metadata["agent_identity_subject"] == "agent:secondbrain/serve-n8n@0.1.0"
    assert metadata["agent_identity_scopes"] == ["tools:destructive"]
    assert metadata["agent_identity_claim_hash"].startswith("sha256:")

    events = event_log.list_events(
        event_type="n8n.inbound.tool_call",
        session_id="serve:n8n",
        status="approval_required",
        limit=5,
    )
    assert events
    event_metadata = json.loads(str(events[0].get("metadata_json") or "{}"))
    assert event_metadata["agent_identity_subject"] == "agent:secondbrain/serve-n8n@0.1.0"


def test_serve_n8n_inbound_local_writes_require_approval(test_env, monkeypatch) -> None:
    monkeypatch.setenv("SB_N8N_INBOUND_ALLOWED_TOOLS", "vault.append")

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            tool_id="vault.append",
            name="Vault Append",
            description="Append to the vault",
            safety_class=SafetyClass.LOCAL_WRITE,
            args_schema=[
                ToolArgSchema(name="path", required=True),
                ToolArgSchema(name="content", required=True),
            ],
        ),
        lambda path, content: {"path": path, "bytes": len(content)},
    )
    monkeypatch.setattr("brain.serve.routers.n8n.get_default_registry", lambda: registry)

    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    pending = client.post(
        "/integrations/n8n/tools/vault.append/invoke",
        headers=_auth_headers(),
        json={"args": {"path": "note.md", "content": "hello"}},
    )
    assert pending.status_code == 409
    request_id = pending.json()["detail"]["approval_request_id"]

    approved = client.post(
        f"/approvals/{request_id}/approve",
        headers=_auth_headers(),
        json={},
    )
    assert approved.status_code == 200

    allowed = client.post(
        "/integrations/n8n/tools/vault.append/invoke",
        headers=_auth_headers(),
        json={
            "args": {"path": "note.md", "content": "hello"},
            "approval_request_id": request_id,
        },
    )
    assert allowed.status_code == 200
    assert allowed.json()["data"]["path"] == "note.md"


def test_serve_improvement_session_stream_and_report_endpoint(test_env, monkeypatch) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    event_log = _app_event_log(app)
    _app_session_store(app).create(
        session_id="serve-improvement-session",
        provider="openai",
        model="gpt-5-mini",
        web_mode="off",
        title="Improve me",
    )
    event_log.log_chat_message(
        session_id="serve-improvement-session",
        role="user",
        content="Make this answer better.",
    )

    report = ImprovementRunReport(
        run_id="impr-report",
        batch_id="session-batch-1",
        artifacts_dir="/tmp/improvement",
        intake_path="/tmp/improvement/intake.json",
        route_runs=[],
        case_results=[],
        session_summary=SessionImprovementSummary(
            session_id="serve-improvement-session",
            route="repl_prompt",
            metric_threshold=90.0,
            judge_threshold=90.0,
            thresholds_met=True,
        ),
        metadata={"session_id": "serve-improvement-session"},
    )

    class _FakeImprovementService:
        def run_session(self, session_id: str, **kwargs):
            on_event = kwargs.get("on_event")
            if on_event is not None:
                on_event(
                    "improvement_started", {"batch_id": "session-batch-1", "session_id": session_id}
                )
                on_event(
                    "improvement_iteration",
                    {
                        "batch_id": "session-batch-1",
                        "session_id": session_id,
                        "iteration": 1,
                        "run_id": "run-1",
                        "status": "kept",
                        "guard_regressed": False,
                        "thresholds_met": True,
                        "notes": [],
                        "metadata": {},
                    },
                )
                on_event(
                    "improvement_completed",
                    {
                        "batch_id": "session-batch-1",
                        "session_id": session_id,
                        "thresholds_met": True,
                        "report": report.model_dump(mode="json"),
                    },
                )
            return report

        def report(self, *, batch_id: str | None = None, latest: bool = False):
            _ = latest
            assert batch_id == "session-batch-1"
            return report

    monkeypatch.setattr(improvement_router, "ImprovementService", lambda: _FakeImprovementService())

    stream = client.post(
        "/improvement/conversations/session/run",
        headers=_auth_headers(),
        json={"session_id": "serve-improvement-session", "stream": True},
    )
    assert stream.status_code == 200
    assert '"type": "improvement_started"' in stream.text
    assert '"type": "improvement_iteration"' in stream.text
    assert '"type": "improvement_completed"' in stream.text

    fetched = client.get(
        "/improvement/conversations/reports/session-batch-1",
        headers=_auth_headers(),
    )
    assert fetched.status_code == 200
    assert fetched.json()["batch_id"] == "session-batch-1"


def test_serve_improvement_session_requires_existing_session(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    response = client.post(
        "/improvement/conversations/session/run",
        headers=_auth_headers(),
        json={"session_id": "missing-session", "stream": False},
    )
    assert response.status_code == 404


def test_serve_automations_endpoints(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    runtime_db = _app_runtime_db(app)
    store = IntegrationStore(runtime_db)
    record = store.upsert(
        name="Serve Auto",
        integration_type="inbox",
        status="active",
        config={"path": "01_inbox", "interval_seconds": 300},
    )

    listing = client.get("/automations", headers=_auth_headers())
    assert listing.status_code == 200
    payload = listing.json()
    assert payload["count"] >= 1
    automation = next(
        item for item in payload["automations"] if item["integration_id"] == record.integration_id
    )
    assert automation["name"] == "Serve Auto"
    assert automation["due"] is True
    assert automation["interval_seconds"] == 300

    paused = client.post(f"/automations/{record.integration_id}/pause", headers=_auth_headers())
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    resumed = client.post(f"/automations/{record.integration_id}/resume", headers=_auth_headers())
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "active"

    detail = client.get(f"/automations/{record.integration_id}", headers=_auth_headers())
    assert detail.status_code == 200
    assert detail.json()["integration_id"] == record.integration_id
    assert isinstance(detail.json()["runs"], list)


def test_serve_workflow_automations_endpoints(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    created = client.post(
        "/workflow-automations",
        headers=_auth_headers(),
        json={
            "name": "Weekly Review",
            "prompt": "Review the operator snapshot and create a task.",
            "schedule": "interval:60",
            "status": "active",
            "task_priority": "high",
        },
    )
    assert created.status_code == 200
    created_payload = created.json()
    automation_id = created_payload["automation_id"]
    assert created_payload["status"] == "active"
    assert created_payload["next_run_at"]

    listing = client.get("/workflow-automations", headers=_auth_headers())
    assert listing.status_code == 200
    listing_payload = listing.json()
    assert listing_payload["count"] == 1
    assert listing_payload["automations"][0]["automation_id"] == automation_id

    rows_path = WorkflowAutomationStore(app.state.settings.paths.state_dir).path
    rows_payload = json.loads(rows_path.read_text(encoding="utf-8"))
    rows_payload["automations"][0]["next_run_at"] = "2026-04-01T00:00:00+00:00"
    rows_path.write_text(
        json.dumps(rows_payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    due_preview = client.post(
        "/workflow-automations/run-due",
        headers=_auth_headers(),
        json={"dry_run": True, "limit": 10},
    )
    assert due_preview.status_code == 200
    due_preview_payload = due_preview.json()
    assert due_preview_payload["count"] == 1
    assert due_preview_payload["runs"][0]["automation_id"] == automation_id

    due_run = client.post(
        "/workflow-automations/run-due",
        headers=_auth_headers(),
        json={"dry_run": False, "limit": 10},
    )
    assert due_run.status_code == 200
    due_run_payload = due_run.json()
    assert due_run_payload["count"] == 1
    assert due_run_payload["runs"][0]["automation"]["automation_id"] == automation_id
    assert len(ProjectStore(_app_db_path(app)).list_tasks()) == 1

    preview = client.post(
        f"/workflow-automations/{automation_id}/run",
        headers=_auth_headers(),
        json={"dry_run": True, "due_only": False},
    )
    assert preview.status_code == 200
    preview_payload = preview.json()
    assert preview_payload["task_preview"]["title"] == "Weekly Review"

    executed = client.post(
        f"/workflow-automations/{automation_id}/run",
        headers=_auth_headers(),
        json={"dry_run": False, "due_only": False, "as_of": "2026-04-14T09:00:00Z"},
    )
    assert executed.status_code == 200
    executed_payload = executed.json()
    assert executed_payload["ok"] is True
    assert executed_payload["task"]["title"] == "Weekly Review"

    paused = client.post(
        f"/workflow-automations/{automation_id}/pause",
        headers=_auth_headers(),
    )
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    resumed = client.post(
        f"/workflow-automations/{automation_id}/resume",
        headers=_auth_headers(),
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "active"

    deleted = client.delete(f"/workflow-automations/{automation_id}", headers=_auth_headers())
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True


def test_serve_startup_runs_due_workflow_automations(test_env, monkeypatch) -> None:
    monkeypatch.setenv("SB_SERVE_WORKFLOW_AUTOMATIONS_ENABLED", "1")
    monkeypatch.setenv("SB_SERVE_WORKFLOW_AUTOMATIONS_RUN_ON_STARTUP", "1")
    monkeypatch.setenv("SB_SERVE_WORKFLOW_AUTOMATIONS_INTERVAL_S", "3600")

    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    store = WorkflowAutomationStore(app.state.settings.paths.state_dir)
    record, _ = store.create(
        name="Startup Sweep",
        prompt="Materialize due work on serve startup.",
        schedule="interval:60",
        status="active",
        task_priority="high",
    )
    rows_path = store.path
    rows_payload = json.loads(rows_path.read_text(encoding="utf-8"))
    rows_payload["automations"][0]["next_run_at"] = "2026-04-01T00:00:00+00:00"
    rows_path.write_text(
        json.dumps(rows_payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200

    tasks = ProjectStore(_app_db_path(app)).list_tasks()
    assert any(row["title"] == "Startup Sweep" for row in tasks)
    events = app.state.services.event_log.list_events(limit=20)
    assert any(
        str(row.get("event_type") or row.get("type") or "") == "workflow_automations_sweep"
        and record.automation_id in json.dumps(row.get("outputs_json") or {})
        for row in events
    )


def test_serve_session_automations_endpoints(test_env, monkeypatch) -> None:
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, cwd=None, **_kwargs: SimpleNamespace(pid=2468),
    )
    monkeypatch.setattr(
        "brain.background_sessions.automations.WorkflowRegistry.get_workflow",
        lambda self, workflow_id, include_disabled=False: SimpleNamespace(
            spec=SimpleNamespace(
                id=workflow_id,
                title="Context QA",
                description="Run context QA checks",
                version="1.0.0",
            ),
            source_path="/tmp/context_qa.yaml",
        ),
    )

    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    created = client.post(
        "/session-automations",
        headers=_auth_headers(),
        json={
            "name": "Scout Planner",
            "prompt": "Inspect the planner backlog",
            "schedule": "interval:60",
            "engine": "native",
            "runner_kind": "chat",
            "task_title": "Planner follow-up",
            "workflow_id": "context_qa",
        },
    )
    assert created.status_code == 200
    created_payload = created.json()
    automation_id = created_payload["automation_id"]
    assert created_payload["status"] == "active"

    listing = client.get("/session-automations", headers=_auth_headers())
    assert listing.status_code == 200
    listing_payload = listing.json()
    assert listing_payload["count"] == 1
    assert listing_payload["automations"][0]["automation_id"] == automation_id

    rows_path = BackgroundSessionAutomationStore(app.state.settings.paths.state_dir).path
    rows_payload = json.loads(rows_path.read_text(encoding="utf-8"))
    rows_payload["automations"][0]["next_run_at"] = "2026-04-01T00:00:00+00:00"
    rows_path.write_text(
        json.dumps(rows_payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    due_preview = client.post(
        "/session-automations/run-due",
        headers=_auth_headers(),
        json={"dry_run": True, "limit": 10},
    )
    assert due_preview.status_code == 200
    due_preview_payload = due_preview.json()
    assert due_preview_payload["count"] == 1
    assert due_preview_payload["runs"][0]["automation_id"] == automation_id

    due_run = client.post(
        "/session-automations/run-due",
        headers=_auth_headers(),
        json={"dry_run": False, "limit": 10},
    )
    assert due_run.status_code == 200
    due_run_payload = due_run.json()
    assert due_run_payload["count"] == 1
    assert due_run_payload["runs"][0]["automation"]["automation_id"] == automation_id
    assert due_run_payload["runs"][0]["task"]["title"] == "Planner follow-up"
    assert due_run_payload["runs"][0]["workflow"]["workflow_id"] == "context_qa"
    assert due_run_payload["runs"][0]["session"]["status"] == "queued"

    preview = client.post(
        f"/session-automations/{automation_id}/run",
        headers=_auth_headers(),
        json={"dry_run": True, "due_only": False},
    )
    assert preview.status_code == 200
    preview_payload = preview.json()
    assert preview_payload["session_request"]["metadata"]["workflow_id"] == "context_qa"

    executed = client.post(
        f"/session-automations/{automation_id}/run",
        headers=_auth_headers(),
        json={"dry_run": False, "due_only": False, "as_of": "2026-04-14T09:00:00Z"},
    )
    assert executed.status_code == 200
    executed_payload = executed.json()
    assert executed_payload["ok"] is True
    assert executed_payload["task"]["title"] == "Planner follow-up"
    assert executed_payload["session"]["status"] == "queued"

    paused = client.post(
        f"/session-automations/{automation_id}/pause",
        headers=_auth_headers(),
    )
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    resumed = client.post(
        f"/session-automations/{automation_id}/resume",
        headers=_auth_headers(),
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "active"

    deleted = client.delete(f"/session-automations/{automation_id}", headers=_auth_headers())
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True


def test_serve_startup_runs_due_session_automations(test_env, monkeypatch) -> None:
    monkeypatch.setenv("SB_SERVE_SESSION_AUTOMATIONS_ENABLED", "1")
    monkeypatch.setenv("SB_SERVE_SESSION_AUTOMATIONS_RUN_ON_STARTUP", "1")
    monkeypatch.setenv("SB_SERVE_SESSION_AUTOMATIONS_INTERVAL_S", "3600")
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, cwd=None, **_kwargs: SimpleNamespace(pid=2468),
    )

    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    store = BackgroundSessionAutomationStore(app.state.settings.paths.state_dir)
    record, _ = store.create(
        name="Startup Scout",
        prompt="Inspect stale issues on startup.",
        schedule="interval:60",
        status="active",
    )
    rows_path = store.path
    rows_payload = json.loads(rows_path.read_text(encoding="utf-8"))
    rows_payload["automations"][0]["next_run_at"] = "2026-04-01T00:00:00+00:00"
    rows_path.write_text(
        json.dumps(rows_payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200

    refreshed = BackgroundSessionAutomationStore(app.state.settings.paths.state_dir).get(
        record.automation_id
    )
    assert refreshed is not None
    assert refreshed.last_session_id
    events = app.state.services.event_log.list_events(limit=20)
    assert any(
        str(row.get("event_type") or row.get("type") or "") == "session_automations_sweep"
        and record.automation_id in json.dumps(row.get("outputs_json") or {})
        for row in events
    )


def test_serve_integrations_endpoints(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    runtime_db = _app_runtime_db(app)
    store = IntegrationStore(runtime_db)
    record = store.upsert(
        name="Serve GitHub",
        integration_type="github",
        status="active",
        config={"repo": "owner/repo", "events_path": "state/github.jsonl", "interval_seconds": 600},
    )
    run_id = store.record_run_start(integration_id=record.integration_id, trigger="manual")
    store.record_run_complete(run_id=run_id, status="completed", stats={"indexed_count": 4})

    listing = client.get("/integrations", headers=_auth_headers())
    assert listing.status_code == 200
    payload = listing.json()
    assert payload["count"] >= 1
    integration = next(
        item for item in payload["integrations"] if item["integration_id"] == record.integration_id
    )
    assert integration["name"] == "Serve GitHub"
    assert integration["latest_run_status"] == "completed"
    assert integration["run_count"] == 1

    detail = client.get(f"/integrations/{record.integration_id}", headers=_auth_headers())
    assert detail.status_code == 200
    assert detail.json()["integration_id"] == record.integration_id
    assert detail.json()["runs"][0]["run_id"] == run_id


def test_serve_ui_bootstrap_and_home_summary(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    workflow_store = WorkflowAutomationStore(app.state.settings.paths.state_dir)
    record, _ = workflow_store.create(
        name="Daily Workflow Review",
        prompt="Review the workflow inbox and create the next task.",
        schedule="interval:60",
        status="active",
        task_priority="high",
    )
    rows_path = workflow_store.path
    rows_payload = json.loads(rows_path.read_text(encoding="utf-8"))
    rows_payload["automations"][0]["next_run_at"] = "2026-04-01T00:00:00+00:00"
    rows_path.write_text(
        json.dumps(rows_payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    bootstrap = client.get("/ui/bootstrap", headers=_auth_headers())
    assert bootstrap.status_code == 200
    body = bootstrap.json()
    assert body["service"]["name"] == "sb-serve"
    assert "providers" in body["runtime"]
    provider = next(row for row in body["runtime"]["providers"] if row["name"] == "openai")
    assert provider["provider"] == "openai"
    assert provider["default_model"]
    assert isinstance(provider["configured"], bool)
    assert isinstance(provider["streaming"], bool)
    assert provider["capabilities"]["streaming"] in {
        "supported",
        "unsupported",
        "partial",
        "unknown",
    }
    assert "server_cancel" in provider["capabilities"]
    assert "limits" in provider
    assert isinstance(provider["limitations"], list)
    assert "agent_profiles" in body["runtime"]
    assert body["counts"]["workflow_automations"] == 1

    summary = client.get("/home/summary", headers=_auth_headers())
    assert summary.status_code == 200
    payload = summary.json()
    assert "counts" in payload
    assert "recent" in payload
    assert payload["counts"]["workflow_automations"] == 1
    assert any(
        item["automation_id"] == record.automation_id and item["kind"] == "workflow_automation"
        for item in payload["today"]["interventions"]
    )


def test_serve_provider_model_catalog_falls_back_without_credentials(test_env, monkeypatch) -> None:
    from brain.providers.provider_registry import DEFAULT_OPENAI_MODEL

    _ = test_env
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("SB_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("SB_OPENAI_MODEL", raising=False)
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    unauthorized = client.get("/providers/models?provider=openai")
    assert unauthorized.status_code == 401

    response = client.get("/providers/models?provider=openai", headers=_auth_headers())
    assert response.status_code == 200
    payload = response.json()
    assert payload["provider"] == "openai"
    assert payload["count"] >= 1
    assert DEFAULT_OPENAI_MODEL in payload["models"]
    assert "fallback" in payload["source"] or payload["source"] in {"api", "api+env"}


def test_serve_provider_diagnostics_matrix_reuses_rich_capabilities(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    response = client.get("/diagnostics/providers/matrix", headers=_auth_headers())
    assert response.status_code == 200
    payload = response.json()
    openai = next(row for row in payload["providers"] if row["provider"] == "openai")
    assert openai["capabilities"]["tool_calls"] == "supported"
    assert "usage_reporting" in openai["capabilities"]
    assert isinstance(openai["setup_requirements"], dict)


def test_serve_local_agent_stack_diagnostics_requires_auth_and_reports_posture(
    test_env,
    monkeypatch,
) -> None:
    from brain.providers.model_profiles import gib
    from brain.runtime.hardware import AcceleratorSnapshot, HardwareSnapshot

    hardware = HardwareSnapshot(
        system="Linux",
        machine="x86_64",
        cpu_count=16,
        total_ram_bytes=gib(32),
        accelerators=(
            AcceleratorSnapshot(
                kind="cuda",
                name="RTX Test",
                memory_bytes=gib(16),
                source="test",
            ),
        ),
        source=("test",),
    )
    monkeypatch.setattr(
        "brain.runtime.local_agent_diagnostics.detect_hardware_snapshot",
        lambda: hardware,
    )
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    app.state.settings.shell_exec.enabled = True
    app.state.settings.shell_exec.isolation_backend = "docker"
    app.state.settings.shell_exec.network_mode = "none"
    app.state.settings.shell_exec.allowlist = ["python3"]
    app.state.settings.shell_exec.denylist = []
    app.state.settings.shell_exec.writable_roots = [app.state.settings.shell_exec.cwd_root]
    app.state.settings.model_routing.preferred_local_profile = "ollama-llama3.1-8b-q4"
    client = TestClient(app)

    unauthorized = client.get("/diagnostics/local-agent-stack")
    assert unauthorized.status_code == 401

    response = client.get(
        "/diagnostics/local-agent-stack",
        headers=_auth_headers(),
        params={"context": 4096, "requires_tools": True},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["score"] >= 90
    assert payload["hardware"]["effective_vram_bytes"] == gib(16)
    assert payload["model_profiles"]["best"]["profile"]["profile_id"] == "ollama-llama3.1-8b-q4"
    assert payload["execution_isolation"]["shell_exec"]["backend"] == "docker"
    assert payload["execution_isolation"]["preflight_samples"]["write_like"]["status"] == "allowed"


def test_home_summary_fallback_skips_regret_correctives(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    ledger = KarmaLedger(app.state.settings.paths.antahkarana_db_path, AntahkaranaConfig())

    ledger.record(
        KarmaEntry(
            action_id="karma_regret",
            action_type="search_more",
            input_summary="go ahead and code this",
            outcome="needs_more_context",
            regret=True,
            lesson="Avoid generic 'needs more context' responses.",
        )
    )
    ledger.create_next_action(
        "karma_regret",
        "Corrective: Avoid generic 'needs more context' responses.",
        source="regret",
    )
    ledger.record(
        KarmaEntry(
            action_id="karma_forward",
            action_type="review",
            input_summary="review current coding context",
            outcome="partial",
        )
    )
    ledger.create_next_action(
        "karma_forward",
        "Review the current coding context",
        source="reflection",
    )

    summary = client.get("/home/summary", headers=_auth_headers())
    assert summary.status_code == 200
    payload = summary.json()

    assert payload["today"]["recommended_actions"] == ["Review the current coding context"]
    assert payload["today"]["daily_brief"]["headline"] == "Review the current coding context"


def test_serve_knowledge_item_preview_and_wiki_conversion(test_env, monkeypatch) -> None:
    wiki_dir = test_env["temp_dir"] / "wiki"
    monkeypatch.setenv("SB_WIKI_DIR", str(wiki_dir))
    reset_settings()

    doc_path = test_env["vault"] / "knowledge_note.md"
    doc_path.write_text("# Signals\n\nImportant local context.\n", encoding="utf-8")

    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    item_id = f"doc:{doc_path}"

    item = client.get(f"/items/{quote(item_id, safe='')}", headers=_auth_headers())
    assert item.status_code == 200
    payload = item.json()
    assert payload["source_type"] == "docs"
    assert payload["payload"]["source_path"] == str(doc_path)
    assert "Important local context." in payload["payload"]["content"]
    assert "Create wiki page" in payload["actions_available"]

    convert = client.post(
        "/knowledge/convert",
        headers=_auth_headers(),
        json={"item_id": item_id, "target": "wiki"},
    )
    assert convert.status_code == 200
    created = convert.json()
    assert created["ok"] is True
    assert created["target"] == "wiki"
    assert created["created"]["type"] == "source"

    pages = client.get("/wiki/pages", headers=_auth_headers())
    assert pages.status_code == 200
    assert any(
        page["sources"] == [str(doc_path)] and page["type"] == "source"
        for page in pages.json()["pages"]
    )
    reset_settings()


def test_serve_knowledge_convert_chat_to_memory_task_and_decision(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    event_log = _app_event_log(app)
    session_store = _app_session_store(app)
    session_id = "knowledge_convert_session"
    session_store.create(
        session_id=session_id,
        provider="openai",
        model="gpt-5-mini",
        web_mode="off",
        title="Knowledge convert",
    )
    message_id = event_log.log_chat_message(
        session_id=session_id,
        role="user",
        content="Capture this follow-up for the roadmap discussion.",
    )
    item_id = f"chat:{message_id}"

    memory_resp = client.post(
        "/knowledge/convert",
        headers=_auth_headers(),
        json={"item_id": item_id, "target": "memory"},
    )
    assert memory_resp.status_code == 200
    memory_payload = memory_resp.json()
    memory_id = memory_payload["created"]["memory_id"]
    entries = client.get("/memory/entries?include=long&limit=20", headers=_auth_headers())
    assert entries.status_code == 200
    assert any(row["memory_id"] == memory_id for row in entries.json()["long_term"])

    task_resp = client.post(
        "/knowledge/convert",
        headers=_auth_headers(),
        json={"item_id": item_id, "target": "task"},
    )
    assert task_resp.status_code == 200
    task_id = task_resp.json()["created"]["task_id"]
    task = AgentTaskStore(_app_db_path(app)).get(task_id)
    assert task is not None
    assert task.title.startswith("Follow up:")
    assert "knowledge" in task.labels

    decision_resp = client.post(
        "/knowledge/convert",
        headers=_auth_headers(),
        json={"item_id": item_id, "target": "decision"},
    )
    assert decision_resp.status_code == 200
    decision_payload = decision_resp.json()
    record_id = decision_payload["created"]["record_id"]
    record = RuntimeDecisionStore(_app_db_path(app)).get(record_id)
    assert record is not None
    mirrored_path = Path(decision_payload["created"]["mirrored_path"])
    assert mirrored_path.exists()
    assert mirrored_path.read_text(encoding="utf-8").startswith("# ")


def test_serve_memory_review_queue_decision_flow(test_env) -> None:
    _ = test_env
    from brain.institutional import MemoryWriteItem, MemoryWriteProposal
    from brain.memory import MemoryReviewQueueStore, MemoryStore

    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    review_store = MemoryReviewQueueStore(_app_db_path(app), event_log=_app_event_log(app))

    proposal = MemoryWriteProposal(
        task_id="serve_memory_review",
        items=[
            MemoryWriteItem(
                statement="User prefers review-backed durable writes.",
                memory_type="preference",
                confidence=0.82,
                provenance=["trace_serve_memory_review"],
                requires_user_approval=True,
            )
        ],
    )
    queued = review_store.enqueue(proposal, surface="serve_test")

    listing = client.get("/memory/entries?include=long&limit=20", headers=_auth_headers())
    assert listing.status_code == 200
    assert any(row["proposal_id"] == queued.proposal_id for row in listing.json()["review_queue"])

    approval = client.post(
        f"/memory/reviews/{queued.proposal_id}/approve",
        headers=_auth_headers(),
        json={"reviewer": "tester", "rationale": "accurate", "apply": True},
    )
    assert approval.status_code == 200
    payload = approval.json()
    assert payload["applied"] is True
    assert payload["proposal"]["status"] == "applied"
    assert payload["proposal"]["applied_memory_ids"]

    stored = MemoryStore(_app_db_path(app)).ltm_get(payload["proposal"]["applied_memory_ids"][0])
    assert stored is not None
    assert stored.content == "User prefers review-backed durable writes."

    rejectable = review_store.enqueue(
        MemoryWriteProposal(
            task_id="serve_memory_reject",
            items=[
                MemoryWriteItem(
                    statement="Reject this proposed memory.",
                    memory_type="preference",
                    confidence=0.5,
                    requires_user_approval=True,
                )
            ],
        ),
        surface="serve_test",
    )
    rejected = client.post(
        f"/memory/reviews/{rejectable.proposal_id}/reject",
        headers=_auth_headers(),
        json={"reviewer": "tester", "rationale": "not useful"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["proposal"]["status"] == "rejected"


def test_serve_chat_session_detail_and_events_endpoint(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    event_log = _app_event_log(app)
    session_store = _app_session_store(app)
    session_id = "serve_detail_session"
    session_store.create(
        session_id=session_id,
        provider="openai",
        model="gpt-5-mini",
        web_mode="auto",
        title="Detail session",
    )
    event_log.log_chat_message(session_id=session_id, role="user", content="hello")
    session_store.append_event(session_id, "antahkarana", {"decision": "focus"})

    response = client.get(f"/chat/sessions/{session_id}", headers=_auth_headers())
    assert response.status_code == 200
    payload = response.json()
    assert payload["session"]["session_id"] == session_id
    assert payload["messages"][0]["role"] == "user"
    assert payload["events"][0]["type"] == "antahkarana"

    events = client.get(f"/chat/sessions/{session_id}/events", headers=_auth_headers())
    assert events.status_code == 200
    assert events.json()["events"][0]["type"] == "antahkarana"


def test_serve_context_pack_endpoints(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    pack_dir = Path(app.state.settings.paths.state_dir) / "context_packs"
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "pack-older.json").write_text(
        json.dumps(
            {
                "schema_version": "context_pack.v2",
                "pack_id": "pack-older",
                "created_at": "2026-04-22T08:00:00Z",
                "intent": "Older pack",
                "durable_facts": [],
                "relevant_facts": [],
                "prior_decisions": [],
                "open_loops": [],
                "episode_state": [],
                "evidence": [],
                "conflicts": [],
                "suggested_plan": [],
                "allowed_actions": ["read"],
                "success_criteria": [],
                "policy_controls": {"default_mode": "read_only"},
                "web_mode": "off",
            }
        ),
        encoding="utf-8",
    )
    (pack_dir / "pack-newer.json").write_text(
        json.dumps(
            {
                "schema_version": "context_pack.v2",
                "pack_id": "pack-newer",
                "created_at": "2026-04-22T09:00:00Z",
                "intent": "Newer pack",
                "durable_facts": [
                    {
                        "memory_id": "mem-1",
                        "category": "decision",
                        "text": "Use serve-ui as the shared surface.",
                        "score": 0.8,
                        "evidence_refs": ["docs/ui/00-SecondBrainMac-PRD.md"],
                    }
                ],
                "relevant_facts": [],
                "prior_decisions": [{"decision_id": "dec-1", "title": "Thin shell"}],
                "open_loops": ["Ship read-only context packs in serve-ui."],
                "episode_state": [],
                "evidence": [],
                "conflicts": [],
                "suggested_plan": [],
                "allowed_actions": ["read", "summarize"],
                "success_criteria": ["grounded"],
                "policy_controls": {"default_mode": "read_only"},
                "routing_hints": {
                    "subsystems": ["serve-ui", "mac-shell"],
                    "suggested_agent": "ops",
                    "confidence": 0.7,
                    "reason": "Shared parity work",
                },
                "web_mode": "auto",
            }
        ),
        encoding="utf-8",
    )

    listing = client.get("/context-packs?limit=10", headers=_auth_headers())
    assert listing.status_code == 200
    payload = listing.json()
    assert [pack["pack_id"] for pack in payload["packs"]] == ["pack-newer", "pack-older"]
    assert payload["packs"][0]["durable_fact_count"] == 1
    assert payload["packs"][0]["decision_count"] == 1
    assert payload["packs"][0]["open_loop_count"] == 1

    detail = client.get("/context-packs/pack-newer", headers=_auth_headers())
    assert detail.status_code == 200
    assert detail.json()["pack"]["intent"] == "Newer pack"
    assert detail.json()["pack"]["routing_hints"]["suggested_agent"] == "ops"

    missing = client.get("/context-packs/missing-pack", headers=_auth_headers())
    assert missing.status_code == 404


def test_serve_chat_session_detail_exposes_resume_points_and_branching(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    session_store = _app_session_store(app)
    session_id = "serve_branch_source"
    session_store.create(
        session_id=session_id,
        provider="openai",
        model="gpt-5-mini",
        web_mode="auto",
        title="Branch source",
    )
    session_store.append_event(
        session_id,
        "session_checkpoint",
        {
            "session_id": session_id,
            "checkpoint_type": "continuity",
            "status": "compacted",
            "summary_text": "Preserved current roadmap state.",
            "resume_cursor": "compact:serve_branch_source:2",
            "continuity": {"summary": "Preserved current roadmap state.", "preserved_messages": 4},
        },
    )

    detail = client.get(f"/chat/sessions/{session_id}", headers=_auth_headers())
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["resume_points"]
    assert payload["resume_points"][0]["resume_cursor"] == "compact:serve_branch_source:2"

    branch = client.post(
        f"/chat/sessions/{session_id}/branch",
        headers=_auth_headers(),
        json={"resume_cursor": "compact:serve_branch_source:2"},
    )
    assert branch.status_code == 200
    branch_payload = branch.json()
    assert branch_payload["branched"] is True
    assert branch_payload["branch"]["source_session_id"] == session_id
    branch_messages = branch_payload["detail"]["messages"]
    assert branch_messages
    assert branch_messages[0]["role"] == "system"
    assert "Preserved current roadmap state." in branch_messages[0]["content"]


def test_serve_chat_session_detail_enriches_assistant_turn_metadata(test_env, monkeypatch) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    event_log = _app_event_log(app)

    monkeypatch.setattr(
        "brain.serve.chat_runtime.build_antahkarana_context",
        lambda settings, *, user_input, session_id, provider, decision_store=None, event_log=None: (
            {
                "cognition_summary": {
                    "headline": "Advance the planning thread",
                    "confidence": 0.82,
                    "blocked": False,
                },
                "active_goal_ids": ["goal-plan"],
                "focus_state": {"focus_content": "Roadmap planning", "attention_state": "engaged"},
                "guardrail_status": {"state": "clear", "reason": ""},
                "memory_effects": {
                    "memory_id": "ltm_plan",
                    "working_memory_keys": ["active_goals"],
                },
                "next_actions": ["Draft the next three milestones"],
                "decision_record_ids": ["dec_plan_1", "dec_plan_2"],
                "uncertainty": 0.18,
            },
            "[Antahkarana]",
        ),
    )

    class _FakeResult:
        def __init__(self) -> None:
            self.text = "Here is the plan."
            self.local_citations = ["vault/roadmap.md#q2"]
            self.web_citations = [{"title": "RFC", "url": "https://example.com/rfc"}]
            self.input_tokens = 12
            self.output_tokens = 7
            self.context_pack_json = {"relevant_facts": [{"source_anchor": "vault/roadmap.md#q2"}]}

    class _FakeHarness:
        def __init__(self) -> None:
            self.callbacks = None
            self.provider = None
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )

        def run_turn(
            self,
            session_id,
            history,
            user_message,
            top_k,
            web_mode,
            show_citations,
            runtime_provider="",
            runtime_model="",
            skill_context=None,
        ):
            _ = (
                history,
                top_k,
                web_mode,
                show_citations,
                runtime_provider,
                runtime_model,
                skill_context,
            )
            event_log.log_chat_message(session_id=session_id, role="user", content=user_message)
            if self.callbacks is not None:
                self.callbacks.on_thinking("Compare roadmap tradeoffs before answering.")
                self.callbacks.on_tool_call("local_search", {"query": user_message})
                self.callbacks.on_tool_result(
                    "local_search", {"chunks": [{"anchor": "vault/roadmap.md#q2"}]}
                )
                self.callbacks.on_reflection(
                    SimpleNamespace(reflection="Keep the answer concrete and milestone-oriented.")
                )
                self.callbacks.on_usage(12, 7)
            event_log.log_chat_message(
                session_id=session_id, role="assistant", content="Here is the plan."
            )
            return _FakeResult()

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        session_store = SessionStore(event_log)
        model_name = req.model or "gpt-5-mini"
        profile_name = req.agent_profile or settings.agents.default_profile
        return _FakeHarness(), session_store, model_name, profile_name, int(req.top_k or 5)

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    send = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Plan the roadmap",
            "session_id": "serve_turn_summary",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "off",
            "top_k": 5,
        },
    )
    assert send.status_code == 200
    send_payload = send.json()
    assert send_payload["session_state"]["status"] == "turn_completed"
    assert send_payload["thinking_text"] == "Compare roadmap tradeoffs before answering."
    assert send.json()["reflection_text"] == "Keep the answer concrete and milestone-oriented."
    assert send.json()["thinking_char_count"] == len("Compare roadmap tradeoffs before answering.")
    trace = AgentRunTraceStore(app.state.settings.paths.state_dir).get(send_payload["trace_id"])
    assert trace.task_run is not None
    assert trace.task_run.status == "completed"
    assert trace.task_run.session_id == "serve_turn_summary"
    assert trace.context_budget is not None
    assert trace.context_budget.used_input_tokens == 12
    assert any(event.event_type == "chat.tool_called" for event in trace.events)
    assert any(decision.action == "turn_runtime" for decision in trace.permission_decisions)
    observation_rows = app.state.services.observation_store.list_recent(
        limit=10,
        session_id="serve_turn_summary",
    )
    event_types = [row["event_type"] for row in observation_rows]
    assert "turn.started" in event_types
    assert "tool.called" in event_types
    assert "tool.completed" in event_types
    assert "turn.completed" in event_types

    detail = client.get("/chat/sessions/serve_turn_summary", headers=_auth_headers())
    assert detail.status_code == 200
    payload = detail.json()
    assistant = next(message for message in payload["messages"] if message["role"] == "assistant")
    turn_summary = assistant["metadata"]["turn_summary"]
    assert turn_summary["tools_used"] == ["local_search"]
    assert turn_summary["cognition_summary"]["headline"] == "Advance the planning thread"
    assert turn_summary["next_actions"] == ["Draft the next three milestones"]
    assert turn_summary["decision_record_ids"] == ["dec_plan_1", "dec_plan_2"]
    assert turn_summary["local_citations"] == ["vault/roadmap.md#q2"]
    assert turn_summary["thinking_text"] == "Compare roadmap tradeoffs before answering."
    assert turn_summary["reflection_text"] == "Keep the answer concrete and milestone-oriented."
    assert turn_summary["reflection_char_count"] == len(
        "Keep the answer concrete and milestone-oriented."
    )
    assert assistant["created_at"]
    assert any(event["type"] == "completed" for event in payload["events"])
    session_state_events = [
        event for event in payload["events"] if event["type"] == "session_state"
    ]
    assert session_state_events
    assert session_state_events[-1]["payload"]["status"] == "turn_completed"


def test_serve_chat_plan_artifact_and_apply_plan_id(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    event_log = _app_event_log(app)
    calls: list[dict[str, str]] = []

    class _FakeResult:
        def __init__(self, text: str) -> None:
            self.text = text
            self.local_citations: list[str] = []
            self.web_citations: list[dict[str, str]] = []
            self.context_pack_json = None
            self.input_tokens = 3
            self.output_tokens = 4

    class _FakeHarness:
        def __init__(self) -> None:
            self.callbacks = None
            self.provider = None
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )

        def run_turn(
            self,
            session_id,
            history,
            user_message,
            top_k,
            web_mode,
            show_citations,
            runtime_provider="",
            runtime_model="",
            skill_context=None,
        ):
            _ = (
                history,
                top_k,
                web_mode,
                show_citations,
                runtime_provider,
                runtime_model,
            )
            calls.append({"message": user_message, "context": str(skill_context or "")})
            if len(calls) == 1:
                text = (
                    "# Plan\n\n"
                    "Ship plan/apply parity.\n\n"
                    "## Key Changes\n"
                    "- Resolve plan mode as read-only\n"
                    "- Render Apply action\n\n"
                    "## Test Plan\n"
                    "- Run serve chat tests\n"
                )
            else:
                text = "Applied the approved plan and verified the targeted tests."
            event_log.log_chat_message(session_id=session_id, role="user", content=user_message)
            event_log.log_chat_message(session_id=session_id, role="assistant", content=text)
            return _FakeResult(text)

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        session_store = SessionStore(event_log)
        model_name = req.model or "gpt-5-mini"
        profile_name = req.agent_profile or settings.agents.default_profile
        return _FakeHarness(), session_store, model_name, profile_name, int(req.top_k or 5)

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    plan_response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Plan plan/apply parity",
            "session_id": "serve_plan_apply",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "conversation_mode": "plan",
            "permission_mode": "auto_edit",
            "approval_mode": "full",
            "web_mode": "off",
            "top_k": 5,
        },
    )
    assert plan_response.status_code == 200
    planned = plan_response.json()
    assert planned["session_state"]["conversation_mode"] == "plan"
    assert planned["session_state"]["permission_mode"] == "plan"
    assert planned["session_state"]["approval_mode"] == "read_only"
    assert "Conversation mode: plan" in calls[0]["context"]
    assert "Read-only repository context for plan mode" in calls[0]["context"]
    assert "Plan/Apply safety checks" in calls[0]["context"]
    plan_artifact = planned["plan_artifact"]
    assert plan_artifact["summary"] == "Ship plan/apply parity."
    assert "Resolve plan mode as read-only" in plan_artifact["expected_changes"]

    apply_response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Apply the saved plan",
            "session_id": "serve_plan_apply",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "conversation_mode": "execute",
            "apply_plan_id": plan_artifact["plan_id"],
            "web_mode": "off",
            "top_k": 5,
        },
    )
    assert apply_response.status_code == 200
    applied = apply_response.json()
    assert applied["session_state"]["conversation_mode"] == "execute"
    assert applied["session_state"]["permission_mode"] == "ask"
    assert applied["session_state"]["approval_mode"] == "safe"
    assert applied["plan_applied"]["plan_id"] == plan_artifact["plan_id"]
    assert f"Selected plan id: {plan_artifact['plan_id']}" in calls[-1]["context"]

    events = _app_session_store(app).list_events("serve_plan_apply", limit=50)
    event_types = [event.type for event in events]
    assert "plan_artifact" in event_types
    assert "plan_applied" in event_types


def test_serve_chat_streams_plan_artifact_and_plan_applied(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    event_log = _app_event_log(app)

    class _FakeResult:
        def __init__(self, text: str) -> None:
            self.text = text
            self.local_citations: list[str] = []
            self.web_citations: list[dict[str, str]] = []
            self.context_pack_json = None
            self.input_tokens = 1
            self.output_tokens = 1

    class _FakeHarness:
        def __init__(self) -> None:
            self.callbacks = None
            self.provider = None
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )

        def run_turn(
            self,
            session_id,
            history,
            user_message,
            top_k,
            web_mode,
            show_citations,
            runtime_provider="",
            runtime_model="",
            skill_context=None,
        ):
            _ = (
                history,
                user_message,
                top_k,
                web_mode,
                show_citations,
                runtime_provider,
                runtime_model,
                skill_context,
            )
            text = (
                "## Summary\nStreamed plan.\n\n"
                "## Key Changes\n- Emit plan artifact\n\n"
                "## Test Plan\n- Assert stream event"
            )
            event_log.log_chat_message(session_id=session_id, role="user", content=user_message)
            event_log.log_chat_message(session_id=session_id, role="assistant", content=text)
            return _FakeResult(text)

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        session_store = SessionStore(event_log)
        model_name = req.model or "gpt-5-mini"
        profile_name = req.agent_profile or settings.agents.default_profile
        return _FakeHarness(), session_store, model_name, profile_name, int(req.top_k or 5)

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    plan_response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Plan the stream event",
            "session_id": "serve_stream_plan_apply",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": True,
            "conversation_mode": "plan",
            "web_mode": "off",
            "top_k": 5,
        },
    )

    assert plan_response.status_code == 200
    assert plan_response.headers["content-type"].startswith("text/event-stream")
    assert '"type": "plan_artifact"' in plan_response.text

    events = _app_session_store(app).list_events("serve_stream_plan_apply", limit=50)
    plan_artifact = next(event.payload for event in events if event.type == "plan_artifact")

    apply_response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Apply streamed plan",
            "session_id": "serve_stream_plan_apply",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": True,
            "conversation_mode": "execute",
            "apply_plan_id": plan_artifact["plan_id"],
            "web_mode": "off",
            "top_k": 5,
        },
    )

    assert apply_response.status_code == 200
    assert '"type": "plan_applied"' in apply_response.text
    events = _app_session_store(app).list_events("serve_stream_plan_apply", limit=80)
    assert any(
        event.type == "plan_applied" and event.payload["plan_id"] == plan_artifact["plan_id"]
        for event in events
    )


def test_serve_chat_stream_completed_payload_carries_thinking_traces(test_env, monkeypatch) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    class _FakeResult:
        text = "Streamed answer."
        local_citations: list[str] = []
        web_citations: list[dict[str, str]] = []
        context_pack_json = None
        input_tokens = 5
        output_tokens = 4

    class _FakeHarness:
        def __init__(self) -> None:
            self.callbacks = None
            self.provider = None
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )

        def run_turn(
            self,
            session_id,
            history,
            user_message,
            top_k,
            web_mode,
            show_citations,
            runtime_provider="",
            runtime_model="",
            skill_context=None,
        ):
            _ = (
                session_id,
                history,
                user_message,
                top_k,
                web_mode,
                show_citations,
                runtime_provider,
                runtime_model,
                skill_context,
            )
            if self.callbacks is not None:
                self.callbacks.on_thinking("First trace.")
                self.callbacks.on_thinking("Second trace.")
                self.callbacks.on_reflection(SimpleNamespace(reflection="Reflection trace."))
                self.callbacks.on_usage(5, 4)
            return _FakeResult()

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        session_store = SessionStore(_app_event_log(app))
        model_name = req.model or "gpt-5-mini"
        profile_name = req.agent_profile or settings.agents.default_profile
        return _FakeHarness(), session_store, model_name, profile_name, int(req.top_k or 5)

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Stream with traces",
            "session_id": "serve_stream_trace",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": True,
            "web_mode": "off",
            "top_k": 5,
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"type": "thinking"' in response.text
    assert '"thinking_text": "First trace.\\n\\nSecond trace."' in response.text
    assert '"reflection_text": "Reflection trace."' in response.text

    detail = client.get("/chat/sessions/serve_stream_trace", headers=_auth_headers())
    assert detail.status_code == 200
    assistant = next(
        message for message in detail.json()["messages"] if message["role"] == "assistant"
    )
    turn_summary = assistant["metadata"]["turn_summary"]
    assert turn_summary["thinking_text"] == "First trace.\n\nSecond trace."
    assert turn_summary["reflection_text"] == "Reflection trace."
    trace = AgentRunTraceStore(app.state.settings.paths.state_dir).get(turn_summary["trace_id"])
    assert trace.task_run is not None
    assert trace.task_run.status == "completed"
    assert any(event.event_type == "chat.thinking" for event in trace.events)


def test_serve_chat_cancel_endpoint_requests_active_turn_stop(test_env) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    session_store = _app_session_store(app)
    session_store.create(
        session_id="serve_cancel_active",
        provider="openai",
        model="gpt-5-mini",
        web_mode="off",
        title="Cancel active turn",
    )
    session_store.create(
        session_id="serve_cancel_idle",
        provider="openai",
        model="gpt-5-mini",
        web_mode="off",
        title="Cancel idle turn",
    )

    class _FakeHarness:
        def __init__(self) -> None:
            self.cancel_reason = ""

        def cancel(self, reason: str) -> None:
            self.cancel_reason = reason

    class _FakeCallbacks:
        def __init__(self) -> None:
            self.cancel_reason = ""

        def cancel_stream(self, reason: str) -> None:
            self.cancel_reason = reason

    from brain.serve.chat_runtime import _register_active_turn, _unregister_active_turn

    harness = _FakeHarness()
    callbacks = _FakeCallbacks()
    _register_active_turn(
        session_id="serve_cancel_active",
        turn_id="turn_cancel_active",
        harness=harness,
        callbacks=callbacks,  # type: ignore[arg-type]
    )
    try:
        cancelled = client.post(
            "/chat/sessions/serve_cancel_active/cancel",
            headers=_auth_headers(),
        )
    finally:
        _unregister_active_turn("serve_cancel_active", "turn_cancel_active")

    assert cancelled.status_code == 200
    payload = cancelled.json()
    assert payload["cancelled"] is True
    assert payload["status"] == "cancel_requested"
    assert payload["turn_id"] == "turn_cancel_active"
    assert harness.cancel_reason == "operator_stop"
    assert callbacks.cancel_reason == "operator_stop"

    idle = client.post("/chat/sessions/serve_cancel_idle/cancel", headers=_auth_headers())
    assert idle.status_code == 200
    assert idle.json()["cancelled"] is False
    assert idle.json()["status"] == "not_running"
    idle_events = session_store.list_events("serve_cancel_idle", limit=10)
    idle_error = next(event for event in idle_events if event.type == "error")
    assert idle_error.payload["status"] == "not_running"
    assert idle_error.payload["reason"] == "operator_stop"


def test_serve_chat_stream_idle_timeout_cancels_blocked_provider(test_env, monkeypatch) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    monkeypatch.setenv("SB_SERVE_STREAM_HEARTBEAT_S", "0.01")
    monkeypatch.setenv("SB_SERVE_STREAM_IDLE_TIMEOUT_S", "0.25")

    class _FakeHarness:
        def __init__(self) -> None:
            self.callbacks = None
            self.provider = None
            self.timeout_s = 30
            self.cancel_reason = ""
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )

        def cancel(self, reason: str) -> None:
            self.cancel_reason = reason

        def run_turn(
            self,
            session_id,
            history,
            user_message,
            top_k,
            web_mode,
            show_citations,
            runtime_provider="",
            runtime_model="",
            skill_context=None,
        ):
            _ = (
                session_id,
                history,
                user_message,
                top_k,
                web_mode,
                show_citations,
                runtime_provider,
                runtime_model,
                skill_context,
            )
            time.sleep(0.6)
            return SimpleNamespace(
                text="Late answer.",
                local_citations=[],
                web_citations=[],
                context_pack_json=None,
                input_tokens=0,
                output_tokens=0,
            )

    harness = _FakeHarness()

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        session_store = SessionStore(_app_event_log(app))
        return harness, session_store, req.model or "gpt-5-mini", req.agent_profile or "default", 5

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Block until idle timeout",
            "session_id": "serve_idle_timeout",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": True,
            "web_mode": "off",
            "top_k": 5,
        },
    )

    assert response.status_code == 200
    assert "stream_idle_timeout" in response.text
    assert harness.cancel_reason == "stream_idle_timeout"
    events = _app_session_store(app).list_events("serve_idle_timeout", limit=20)
    assert any(
        event.type == "error" and event.payload["reason"] == "stream_idle_timeout"
        for event in events
    )


def test_serve_chat_approval_resume_flow(test_env, monkeypatch) -> None:
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    monkeypatch.setattr(
        "brain.serve.chat_runtime.build_antahkarana_context",
        lambda settings, *, user_input, session_id, provider, decision_store=None, event_log=None: (
            {"decision": "focus"},
            "[Antahkarana]",
        ),
    )

    class _FakeResult:
        def __init__(self, text: str) -> None:
            self.text = text
            self.local_citations = ["vault/demo.md"]
            self.web_citations = []
            self.input_tokens = 10
            self.output_tokens = 5
            self.context_pack_json = {"intent": "demo"}

    class _FakeHarness:
        def __init__(self, *, require_approval: bool) -> None:
            self.require_approval = require_approval
            self.callbacks = None
            self.provider = None
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )

        def run_turn(
            self,
            session_id,
            history,
            user_message,
            top_k,
            web_mode,
            show_citations,
            runtime_provider="",
            runtime_model="",
            skill_context=None,
        ):
            _ = (
                session_id,
                history,
                user_message,
                top_k,
                web_mode,
                show_citations,
                runtime_provider,
                runtime_model,
                skill_context,
            )
            if self.require_approval and self.callbacks is not None:
                self.callbacks.on_write_confirm(
                    "write_file",
                    {"path": "vault/demo.md", "content": "hello"},
                    diff="diff preview",
                )
                return _FakeResult("Approval required to continue this turn.")
            return _FakeResult("Write completed.")

    builder_calls = {"count": 0}

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = services
        _ = stream
        builder_calls["count"] += 1
        settings = app.state.settings
        event_log = EventLog(settings.paths.db_path)
        session_store = SessionStore(event_log)
        require_approval = builder_calls["count"] == 1
        model_name = req.model or "gpt-5-mini"
        profile_name = req.agent_profile or settings.agents.default_profile
        return (
            _FakeHarness(require_approval=require_approval),
            session_store,
            model_name,
            profile_name,
            int(req.top_k or 5),
        )

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    send = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "write a file",
            "session_id": "serve_resume_seed",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "auto",
            "top_k": 5,
        },
    )
    assert send.status_code == 200
    payload = send.json()
    request_id = payload["approval_request_id"]
    assert request_id

    approve = client.post(
        f"/approvals/{request_id}/approve",
        headers=_auth_headers(),
        json={"scope": "person", "persist_rule": False},
    )
    assert approve.status_code == 200

    resume = client.post(
        f"/chat/approvals/{request_id}/resume",
        headers=_auth_headers(),
        json={"stream": False},
    )
    assert resume.status_code == 200
    resumed = resume.json()
    assert resumed["resumed"] is True
    assert resumed["message"] == "Write completed."


def test_serve_chat_degrades_when_embedding_model_is_not_cached(test_env, monkeypatch) -> None:
    _ = test_env
    import sys
    from types import SimpleNamespace

    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    calls: list[dict[str, object]] = []

    class _FakeSentenceTransformer:
        def __init__(self, name: str, **kwargs) -> None:
            _ = name
            calls.append(kwargs)
            raise RuntimeError("model not cached locally")

    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(SentenceTransformer=_FakeSentenceTransformer),
    )
    monkeypatch.delenv("SB_ALLOW_EMBEDDING_DOWNLOAD", raising=False)
    monkeypatch.setattr(
        "brain.state.vector_store.VectorStore._probe_stored_dim",
        lambda self: 384,
    )

    response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Summarize the current runtime settings in one sentence.",
            "session_id": "serve_local_embedding_fallback",
            "provider": "local",
            "model": "local-echo",
            "agent_profile": "planner",
            "stream": False,
            "web_mode": "auto",
            "top_k": 6,
        },
    )

    assert response.status_code == 200
    assert "Local provider mode is active." in response.json()["message"]
    assert calls
    assert all(call == {"local_files_only": True} for call in calls)


def test_serve_chat_slash_command_updates_session_state_and_persists_output(
    test_env, monkeypatch
) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    class _FakeTools:
        enabled_tool_sets = ("default",)
        active_model = "gpt-5-mini"

        def __init__(self) -> None:
            self.permission_mode = None

        def set_permission_mode(self, mode) -> None:
            self.permission_mode = mode

    class _FakeHarness:
        def __init__(self) -> None:
            self.provider = SimpleNamespace(model="gpt-5-mini")
            self.tools = _FakeTools()
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )
            self.max_steps = 12
            self.timeout_s = 60

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        return (
            _FakeHarness(),
            SessionStore(_app_event_log(app)),
            req.model or "gpt-5-mini",
            req.agent_profile or settings.agents.default_profile,
            int(req.top_k or 8),
        )

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)
    monkeypatch.setattr(
        "brain.chat.commands.config._refresh_system_prompt", lambda state, ctx: None
    )

    response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "/web on",
            "session_id": "serve_slash_command",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "off",
            "top_k": 8,
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["slash_command"] is True
    assert payload["session_state"]["web_mode"] == "on"
    assert payload["session_state"]["approval_mode"] == "safe"
    assert "Web mode set to on" in payload["message"]
    trace = AgentRunTraceStore(app.state.settings.paths.state_dir).get(payload["trace_id"])
    assert trace.task_run is not None
    assert trace.task_run.status == "completed"
    assert trace.task_run.metadata["slash_command"] is True
    assert trace.events[-1].event_type == "chat.completed"

    detail = client.get("/chat/sessions/serve_slash_command", headers=_auth_headers())
    assert detail.status_code == 200
    body = detail.json()
    assert body["messages"][-2]["content"] == "/web on"
    assert "Web mode set to on" in body["messages"][-1]["content"]
    assert any(event["type"] == "session_state" for event in body["events"])


def test_serve_chat_slash_command_can_rename_current_session(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    class _FakeTools:
        enabled_tool_sets = ("default",)
        active_model = "gpt-5-mini"

        def set_permission_mode(self, mode) -> None:
            _ = mode

    class _FakeHarness:
        def __init__(self) -> None:
            self.provider = SimpleNamespace(model="gpt-5-mini")
            self.tools = _FakeTools()
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )
            self.max_steps = 12
            self.timeout_s = 60

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        return (
            _FakeHarness(),
            SessionStore(_app_event_log(app)),
            req.model or "gpt-5-mini",
            req.agent_profile or settings.agents.default_profile,
            int(req.top_k or 8),
        )

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "/rename Sprint Planning",
            "session_id": "serve_slash_rename",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "auto",
            "top_k": 8,
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["session_state"]["title"] == "Sprint Planning"

    detail = client.get("/chat/sessions/serve_slash_rename", headers=_auth_headers())
    assert detail.status_code == 200
    assert detail.json()["session"]["title"] == "Sprint Planning"


def test_serve_chat_slash_command_restores_prior_session_state(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    class _FakeTools:
        enabled_tool_sets = ("default",)
        active_model = "gpt-5-mini"

        def set_permission_mode(self, mode) -> None:
            _ = mode

    class _FakeHarness:
        def __init__(self) -> None:
            self.provider = SimpleNamespace(model="gpt-5-mini")
            self.tools = _FakeTools()
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )
            self.max_steps = 12
            self.timeout_s = 60

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        return (
            _FakeHarness(),
            SessionStore(_app_event_log(app)),
            req.model or "gpt-5-mini",
            req.agent_profile or settings.agents.default_profile,
            int(req.top_k or 8),
        )

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    toggle = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "/antahkarana off",
            "session_id": "serve_slash_restore",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "auto",
            "top_k": 8,
        },
    )
    assert toggle.status_code == 200
    assert toggle.json()["session_state"]["antahkarana_enabled"] is False

    status = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "/status",
            "session_id": "serve_slash_restore",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "auto",
            "top_k": 8,
        },
    )
    assert status.status_code == 200
    assert "Antahkarana: off" in status.json()["message"]


def test_serve_chat_slash_command_request_overrides_take_precedence_over_restored_state(
    test_env, monkeypatch
) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    class _FakeTools:
        enabled_tool_sets = ("default",)
        active_model = "gpt-5-mini"

        def set_permission_mode(self, mode) -> None:
            _ = mode

    class _FakeHarness:
        def __init__(self) -> None:
            self.provider = SimpleNamespace(model="gpt-5-mini")
            self.tools = _FakeTools()
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )
            self.max_steps = 12
            self.timeout_s = 60

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        return (
            _FakeHarness(),
            SessionStore(_app_event_log(app)),
            req.model or "gpt-5-mini",
            req.agent_profile or settings.agents.default_profile,
            int(req.top_k or 8),
        )

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    first = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "/status",
            "session_id": "serve_slash_request_overrides",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "auto",
            "top_k": 8,
        },
    )
    assert first.status_code == 200
    assert first.json()["session_state"]["antahkarana_enabled"] is True
    assert first.json()["session_state"]["skills_debug"] is False

    second = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "/status",
            "session_id": "serve_slash_request_overrides",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "off",
            "top_k": 5,
            "antahkarana_enabled": False,
            "skills_debug": True,
            "tool_sets": ["code", "testing"],
        },
    )
    assert second.status_code == 200
    payload = second.json()
    assert payload["session_state"]["web_mode"] == "off"
    assert payload["session_state"]["top_k"] == 5
    assert payload["session_state"]["antahkarana_enabled"] is False
    assert payload["session_state"]["skills_debug"] is True
    assert payload["session_state"]["tool_sets"] == ["code", "testing"]
    assert "Web mode: off" in payload["message"]
    assert "Antahkarana: off" in payload["message"]

    detail = client.get(
        "/chat/sessions/serve_slash_request_overrides",
        headers=_auth_headers(),
    )
    assert detail.status_code == 200
    body = detail.json()
    session_state_events = [event for event in body["events"] if event["type"] == "session_state"]
    assert session_state_events
    assert session_state_events[-1]["payload"]["web_mode"] == "off"
    assert session_state_events[-1]["payload"]["antahkarana_enabled"] is False
    assert session_state_events[-1]["payload"]["skills_debug"] is True
    assert session_state_events[-1]["payload"]["tool_sets"] == ["code", "testing"]


def test_serve_chat_slash_command_mutation_approval_resume_flow(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    class _FakeTools:
        enabled_tool_sets = ("default",)
        active_model = "gpt-5-mini"

        def set_permission_mode(self, mode) -> None:
            _ = mode

    class _FakeHarness:
        def __init__(self) -> None:
            self.provider = SimpleNamespace(model="gpt-5-mini")
            self.tools = _FakeTools()
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )
            self.max_steps = 12
            self.timeout_s = 60

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        return (
            _FakeHarness(),
            SessionStore(_app_event_log(app)),
            req.model or "gpt-5-mini",
            req.agent_profile or settings.agents.default_profile,
            int(req.top_k or 8),
        )

    class _MutatingCommand:
        name = "danger"
        aliases = ()
        help_text = "/danger"

        def __init__(self, ctx) -> None:
            self.ctx = ctx

        @property
        def completions(self):
            return None

        def handle(self, tokens, state, ctx):
            _ = tokens
            from brain.chat.commands.base import confirm_mutating_command

            if not confirm_mutating_command(state, ctx, command_name="/danger"):
                return False
            ctx.console.print("Mutation executed.")
            return False

    class _Registry:
        def __init__(self, ctx) -> None:
            self.command = _MutatingCommand(ctx)

        def get(self, name):
            return self.command if name == "danger" else None

        def command_names(self):
            return ["danger"]

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)
    monkeypatch.setattr(
        "brain.serve.chat_runtime.build_default_registry", lambda ctx: _Registry(ctx)
    )

    send = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "/danger",
            "session_id": "serve_slash_approval",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "off",
            "top_k": 8,
        },
    )
    assert send.status_code == 200
    payload = send.json()
    request_id = payload["approval_request_id"]
    assert payload["slash_command"] is True
    assert request_id
    assert payload["approval_reason"] == "Web chat slash command requested a mutating operation."
    assert "Approval required to continue this slash command." in payload["message"]

    detail = client.get("/chat/sessions/serve_slash_approval", headers=_auth_headers())
    assert detail.status_code == 200
    assert any(event["type"] == "approval_required" for event in detail.json()["events"])

    approve = client.post(
        f"/approvals/{request_id}/approve",
        headers=_auth_headers(),
        json={"scope": "person", "persist_rule": False},
    )
    assert approve.status_code == 200

    resume = client.post(
        f"/chat/approvals/{request_id}/resume",
        headers=_auth_headers(),
        json={"stream": False},
    )
    assert resume.status_code == 200
    resumed = resume.json()
    assert resumed["resumed"] is True
    assert resumed["slash_command"] is True
    assert resumed["message"] == "Mutation executed."


def test_serve_chat_reuses_skill_context_and_persists_session_state(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    event_log = _app_event_log(app)
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        "brain.serve.chat_runtime.build_antahkarana_context",
        lambda settings, *, user_input, session_id, provider, decision_store=None, event_log=None: (
            {"decision": "focus", "cognition_summary": {"headline": "Stay grounded"}},
            "[Antahkarana]",
        ),
    )
    monkeypatch.setattr(
        "brain.serve.chat_runtime._build_skill_context",
        lambda *, settings, user_input, skills_enabled: (
            "[Selected Skills]\n- name: reviewer" if skills_enabled else None,
            {"selected": ["reviewer"], "decisions": []} if skills_enabled else None,
        ),
    )

    class _FakeResult:
        text = "Skillful answer."
        local_citations = ["vault/skills.md#reviewer"]
        web_citations = []
        input_tokens = 9
        output_tokens = 4
        context_pack_json = {"intent": "review"}

    class _FakeHarness:
        def __init__(self) -> None:
            self.callbacks = None
            self.provider = None
            self.tools = SimpleNamespace(
                enabled_tool_sets=("default",),
                permission_mode=None,
                set_permission_mode=lambda mode: None,
            )
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )

        def run_turn(
            self,
            session_id,
            history,
            user_message,
            top_k,
            web_mode,
            show_citations,
            runtime_provider="",
            runtime_model="",
            skill_context=None,
        ):
            _ = (history, top_k, web_mode, show_citations, runtime_provider, runtime_model)
            captured["skill_context"] = skill_context
            event_log.log_chat_message(session_id=session_id, role="user", content=user_message)
            event_log.log_chat_message(
                session_id=session_id, role="assistant", content="Skillful answer."
            )
            return _FakeResult()

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        return (
            _FakeHarness(),
            SessionStore(event_log),
            req.model or "gpt-5-mini",
            req.agent_profile or settings.agents.default_profile,
            int(req.top_k or 8),
        )

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Review the latest workflow changes",
            "session_id": "serve_skill_runtime",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "auto",
            "top_k": 11,
            "skills_enabled": True,
            "skills_debug": True,
            "antahkarana_enabled": True,
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["session_state"]["top_k"] == 11
    assert payload["session_state"]["skills_enabled"] is True
    assert payload["session_state"]["skills_debug"] is True
    assert payload["session_state"]["antahkarana_enabled"] is True
    assert payload["selected_skills"] == ["reviewer"]
    assert "[Antahkarana]" in str(captured["skill_context"])
    assert "[Selected Skills]" in str(captured["skill_context"])

    detail = client.get("/chat/sessions/serve_skill_runtime", headers=_auth_headers())
    assert detail.status_code == 200
    assistant = next(item for item in detail.json()["messages"] if item["role"] == "assistant")
    assert assistant["metadata"]["turn_summary"]["selected_skills"] == ["reviewer"]
    assert any(event["type"] == "session_state" for event in detail.json()["events"])


def test_serve_chat_turn_runtime_controls_can_disable_repl_features(test_env, monkeypatch) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    event_log = _app_event_log(app)
    calls = {"antahkarana": 0, "skills_enabled": None}

    def _fake_antahkarana(
        settings, *, user_input, session_id, provider, decision_store=None, event_log=None
    ):
        _ = (settings, user_input, session_id, provider, decision_store, event_log)
        calls["antahkarana"] += 1
        return {"decision": "focus"}, "[Antahkarana]"

    monkeypatch.setattr("brain.serve.chat_runtime.build_antahkarana_context", _fake_antahkarana)

    def _fake_skill_context(*, settings, user_input, skills_enabled):
        _ = (settings, user_input)
        calls["skills_enabled"] = skills_enabled
        return (None, None)

    monkeypatch.setattr("brain.serve.chat_runtime._build_skill_context", _fake_skill_context)

    class _FakeResult:
        text = "Controls applied."
        local_citations = []
        web_citations = []
        input_tokens = 1
        output_tokens = 1
        context_pack_json = None

    class _FakeHarness:
        def __init__(self) -> None:
            self.callbacks = None
            self.provider = None
            self.tools = SimpleNamespace(
                enabled_tool_sets=("default",),
                permission_mode=None,
                set_permission_mode=lambda mode: None,
            )
            self._thinking = SimpleNamespace(
                config=SimpleNamespace(level=SimpleNamespace(value="medium"))
            )

        def run_turn(
            self,
            session_id,
            history,
            user_message,
            top_k,
            web_mode,
            show_citations,
            runtime_provider="",
            runtime_model="",
            skill_context=None,
        ):
            _ = (
                history,
                top_k,
                web_mode,
                show_citations,
                runtime_provider,
                runtime_model,
                skill_context,
            )
            event_log.log_chat_message(session_id=session_id, role="user", content=user_message)
            event_log.log_chat_message(
                session_id=session_id, role="assistant", content="Controls applied."
            )
            return _FakeResult()

    def _fake_builder(services, req, *, stream, **_kwargs):
        _ = (services, stream)
        settings = app.state.settings
        return (
            _FakeHarness(),
            SessionStore(event_log),
            req.model or "gpt-5-mini",
            req.agent_profile or settings.agents.default_profile,
            int(req.top_k or 8),
        )

    monkeypatch.setattr("brain.serve.chat_runtime.build_chat_harness", _fake_builder)

    response = client.post(
        "/chat/send",
        headers=_auth_headers(),
        json={
            "message": "Just answer directly",
            "session_id": "serve_turn_controls",
            "provider": "openai",
            "model": "gpt-5-mini",
            "stream": False,
            "web_mode": "off",
            "top_k": 3,
            "skills_enabled": False,
            "antahkarana_enabled": False,
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["session_state"]["skills_enabled"] is False
    assert payload["session_state"]["antahkarana_enabled"] is False
    assert calls["antahkarana"] == 0
    assert calls["skills_enabled"] is False


def test_serve_blocks_unsafe_local_flags_without_override(test_env, monkeypatch) -> None:
    _ = test_env
    monkeypatch.delenv("SB_UNSAFE_LOCAL_OK", raising=False)
    from brain.cli import app as cli_app

    result = runner.invoke(cli_app, ["serve", "--no-auth"])
    assert result.exit_code == 1
    assert "SB_UNSAFE_LOCAL_OK=1" in result.stdout


def test_serve_allows_unsafe_local_flags_with_override(test_env, monkeypatch) -> None:
    _ = test_env
    monkeypatch.setenv("SB_UNSAFE_LOCAL_OK", "1")
    from brain.cli import app as cli_app

    def _fake_run(*args, **kwargs):
        _ = (args, kwargs)
        return None

    monkeypatch.setattr("uvicorn.run", _fake_run)
    result = runner.invoke(cli_app, ["serve", "--no-auth", "--no-approvals"])
    assert result.exit_code == 0
    assert "Unsafe local override active via SB_UNSAFE_LOCAL_OK" in result.stdout


def test_workflow_automation_invoke_token_allows_narrow_run(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    created = client.post(
        "/workflow-automations",
        headers=_auth_headers(),
        json={
            "name": "Hooked Task",
            "prompt": "Review inbox",
            "schedule": "interval:3600",
            "generate_invoke_token": True,
        },
    )
    assert created.status_code == 200
    pl = created.json()
    aid = pl["automation_id"]
    token = pl["invoke_token"]
    assert token

    bad = client.post(
        f"/workflow-automations/{aid}/run",
        headers={"X-SB-Automation-Invoke": "wrong"},
        json={"dry_run": True},
    )
    assert bad.status_code == 401

    ok = client.post(
        f"/workflow-automations/{aid}/run",
        headers={"X-SB-Automation-Invoke": token},
        json={"dry_run": True, "message": "deploy finished"},
    )
    assert ok.status_code == 200
    desc = ok.json().get("task_preview", {}).get("description", "")
    assert "deploy finished" in desc


def test_github_webhook_disabled_without_secret(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    r = client.post("/webhooks/github/session-automations/bga_notreal", json={})
    assert r.status_code == 503


def test_github_webhook_triggers_session_automation(test_env, monkeypatch) -> None:
    monkeypatch.setenv("SB_GITHUB_WEBHOOK_SECRET", "testsecret")
    monkeypatch.setattr(
        "brain.background_sessions.runtime.spawn_session_worker",
        lambda session_id, cwd=None, **_kwargs: SimpleNamespace(pid=2468),
    )
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    store = BackgroundSessionAutomationStore(app.state.settings.paths.state_dir)
    record, _ = store.create(
        name="PR Scout",
        prompt="Review PRs",
        schedule="interval:3600",
        status="active",
    )
    body_dict = {
        "action": "opened",
        "pull_request": {
            "number": 42,
            "title": "Fix bug",
            "html_url": "https://github.com/o/r/pull/42",
            "user": {"login": "alice"},
            "head": {"ref": "fix-bug"},
        },
        "repository": {"full_name": "o/r"},
    }
    body = json.dumps(body_dict).encode("utf-8")
    sig = "sha256=" + hmac.new(b"testsecret", body, hashlib.sha256).hexdigest()
    r = client.post(
        f"/webhooks/github/session-automations/{record.automation_id}",
        content=body,
        headers={
            "X-Hub-Signature-256": sig,
            "X-GitHub-Event": "pull_request",
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 200
    assert r.json().get("ok") is True
