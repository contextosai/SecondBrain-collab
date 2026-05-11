"""Runtime A2A delegation behavior tests."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from brain.a2a import A2ABus
from brain.agent_builder.models import AgentManifest, CapabilitiesSpec
from brain.agent_builder.registry import AgentRegistry
from brain.agent_builder.runtime import AgentRuntime
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
from brain.orchestrator import OrchestratorRuntime
from brain.state import EventLog, run_migrations
from brain.tasks import TaskPlanner


class _StubRegistry:
    def get_contract(self, capability: str):
        _ = capability
        return None


@dataclass
class _StubGateway:
    registry: _StubRegistry

    def invoke(
        self,
        capability: str,
        args: dict,
        session_id: str | None = None,
        confirm_write: bool = False,
    ):
        _ = (args, session_id, confirm_write)
        return {"status": "ok", "capability": capability}


def _enable_s1_a2a_delegate(task_graph_id: str) -> None:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        conn.execute(
            """
            UPDATE task_steps
            SET tool_requirements_json = ?
            WHERE task_graph_id = ? AND step_id = 's1'
            """,
            (json.dumps(["a2a_delegate"]), task_graph_id),
        )
        conn.commit()


def _set_graph_metadata(task_graph_id: str, metadata: dict) -> None:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        conn.execute(
            "UPDATE task_graphs SET metadata_json = ? WHERE task_graph_id = ?",
            (json.dumps(metadata), task_graph_id),
        )
        conn.commit()


def test_runtime_a2a_delegate_defaults_to_local_specialist_queue(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.plan("Delegate specialist analysis for release notes")
    _enable_s1_a2a_delegate(graph.task_graph_id)

    runtime = OrchestratorRuntime(
        planner=planner,
        gateway=_StubGateway(registry=_StubRegistry()),
        event_log=EventLog(settings.paths.db_path),
        a2a_bus=A2ABus(db_path=settings.paths.db_path, event_log=EventLog(settings.paths.db_path)),
    )
    result = runtime.run(graph.task_graph_id, session_id=graph.task_graph_id)
    assert result.status == "completed"

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        row = conn.execute(
            """
            SELECT to_agent, payload_json
            FROM a2a_messages
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()
    assert row is not None
    assert row[0] == "specialist"
    payload = json.loads(row[1] or "{}")
    assert payload["step_id"] == "s1"
    assert payload["task_graph_id"] == graph.task_graph_id


def test_runtime_a2a_delegate_honors_graph_metadata_overrides(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.plan("Delegate specialist analysis for roadmap")
    _enable_s1_a2a_delegate(graph.task_graph_id)
    metadata = dict(graph.metadata)
    metadata["a2a_delegate"] = {"to_agent": "researcher", "payload": {"priority": "high"}}
    _set_graph_metadata(graph.task_graph_id, metadata)

    runtime = OrchestratorRuntime(
        planner=planner,
        gateway=_StubGateway(registry=_StubRegistry()),
        event_log=EventLog(settings.paths.db_path),
        a2a_bus=A2ABus(db_path=settings.paths.db_path, event_log=EventLog(settings.paths.db_path)),
    )
    result = runtime.run(graph.task_graph_id, session_id=graph.task_graph_id)
    assert result.status == "completed"

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        row = conn.execute(
            """
            SELECT to_agent, payload_json
            FROM a2a_messages
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()
    assert row is not None
    assert row[0] == "researcher"
    payload = json.loads(row[1] or "{}")
    assert payload["priority"] == "high"


def test_runtime_a2a_delegate_can_relay_via_adk_with_step_override(test_env, monkeypatch) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.plan("Delegate specialist analysis for planning")
    _enable_s1_a2a_delegate(graph.task_graph_id)
    metadata = dict(graph.metadata)
    metadata["a2a_delegate"] = {
        "to_agent": "researcher",
        "via": "local",
        "by_step": {
            "s1": {
                "via": "adk",
                "agent_card": "https://example.com/agent-card.json",
                "model": "gemini-2.0-flash",
            }
        },
    }
    _set_graph_metadata(graph.task_graph_id, metadata)

    def _fake_send(self, **kwargs):  # type: ignore[no-untyped-def]
        _ = kwargs
        return {"session_id": "relay_sess_1", "event_count": 3, "response_text": "delegated"}

    monkeypatch.setattr("brain.orchestrator.runtime.ADKA2ATransport.send", _fake_send)

    runtime = OrchestratorRuntime(
        planner=planner,
        gateway=_StubGateway(registry=_StubRegistry()),
        event_log=EventLog(settings.paths.db_path),
        a2a_bus=A2ABus(db_path=settings.paths.db_path, event_log=EventLog(settings.paths.db_path)),
    )
    result = runtime.run(graph.task_graph_id, session_id=graph.task_graph_id)
    assert result.status == "completed"

    step1 = next(step for step in result.steps if step.step_id == "s1")
    assert step1.output is not None
    dispatch = step1.output.get("adk_dispatch")
    assert isinstance(dispatch, dict)
    assert dispatch.get("ok") is True
    assert dispatch.get("session_id") == "relay_sess_1"


def test_runtime_a2a_delegate_reports_adk_config_error_without_failing_step(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.plan("Delegate specialist analysis with missing card")
    _enable_s1_a2a_delegate(graph.task_graph_id)
    metadata = dict(graph.metadata)
    metadata["a2a_delegate"] = {"via": "adk", "to_agent": "researcher"}
    _set_graph_metadata(graph.task_graph_id, metadata)

    runtime = OrchestratorRuntime(
        planner=planner,
        gateway=_StubGateway(registry=_StubRegistry()),
        event_log=EventLog(settings.paths.db_path),
        a2a_bus=A2ABus(db_path=settings.paths.db_path, event_log=EventLog(settings.paths.db_path)),
    )
    result = runtime.run(graph.task_graph_id, session_id=graph.task_graph_id)
    assert result.status == "completed"

    step1 = next(step for step in result.steps if step.step_id == "s1")
    assert step1.output is not None
    dispatch = step1.output.get("adk_dispatch")
    assert isinstance(dispatch, dict)
    assert dispatch.get("ok") is False
    assert "agent_card" in str(dispatch.get("error", "")).lower()


def test_runtime_a2a_delegate_executes_registered_local_agent_inline(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.plan("Delegate specialist analysis to a local agent")
    _enable_s1_a2a_delegate(graph.task_graph_id)

    registry = AgentRegistry(db_path=settings.paths.db_path)
    worker = AgentManifest(
        name="Local Specialist",
        description="Local inline specialist",
        capabilities=CapabilitiesSpec(intents=["s1"]),
    )
    registry.register_agent(worker)

    metadata = dict(graph.metadata)
    metadata["a2a_delegate"] = {"to_agent": worker.id, "execute_local": True}
    _set_graph_metadata(graph.task_graph_id, metadata)

    observed: dict[str, object] = {}

    def _fake_executor(manifest: AgentManifest, message):  # type: ignore[no-untyped-def]
        observed["agent_id"] = manifest.id
        observed["task"] = message.task
        observed["payload"] = dict(message.payload)
        return {
            "agent_id": manifest.id,
            "summary": f"completed {message.task}",
        }

    agent_runtime = AgentRuntime(
        db_path=settings.paths.db_path,
        from_agent_id="orchestrator",
        event_log=EventLog(settings.paths.db_path),
        local_executor=_fake_executor,
    )
    runtime = OrchestratorRuntime(
        planner=planner,
        gateway=_StubGateway(registry=_StubRegistry()),
        event_log=EventLog(settings.paths.db_path),
        a2a_bus=A2ABus(db_path=settings.paths.db_path, event_log=EventLog(settings.paths.db_path)),
        a2a_runtime=agent_runtime,
    )
    result = runtime.run(graph.task_graph_id, session_id=graph.task_graph_id)
    assert result.status == "completed"

    step1 = next(step for step in result.steps if step.step_id == "s1")
    assert step1.output is not None
    assert step1.output["status"] == "completed"
    execution = step1.output.get("execution")
    assert isinstance(execution, dict)
    assert execution["status"] == "completed"
    assert execution["to_agent_id"] == worker.id
    assert execution["result"]["summary"].startswith("completed")
    assert observed["agent_id"] == worker.id

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        row = conn.execute(
            """
            SELECT status, result_json
            FROM a2a_messages
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()
    assert row is not None
    assert row[0] == "acked"
    persisted = json.loads(row[1] or "{}")
    assert persisted["agent_id"] == worker.id
