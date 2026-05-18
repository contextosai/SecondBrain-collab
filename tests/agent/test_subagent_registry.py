"""Sub-agent lifecycle tests."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass

from brain.agent.subagent import SubAgentConfig, SubAgentRegistry, SubAgentStatus
from brain.agent.subagent_store import SubAgentStore
from brain.runtime.delegation_topology import DelegationEdge, DelegationTopologyStore


@dataclass
class _TurnResult:
    text: str


class _QuickHarness:
    """Deterministic harness for sub-agent registry tests."""

    def run_turn(
        self,
        session_id: str,
        history,
        user_message: str,
        top_k: int,
        web_mode: str,
        show_citations: bool,
    ) -> _TurnResult:
        _ = (session_id, history, top_k, web_mode, show_citations)
        return _TurnResult(text=f"done: {user_message}")


class _StaticHarness:
    def __init__(self, text: str):
        self._text = text

    def run_turn(
        self,
        session_id: str,
        history,
        user_message: str,
        top_k: int,
        web_mode: str,
        show_citations: bool,
    ) -> _TurnResult:
        _ = (session_id, history, user_message, top_k, web_mode, show_citations)
        return _TurnResult(text=self._text)


def test_subagent_wait_returns_completed_result():
    registry = SubAgentRegistry(max_concurrent=2)
    try:
        handle = registry.spawn(
            SubAgentConfig(name="worker", task="analyze note", lane="fast"),
            harness_factory=lambda _config: _QuickHarness(),
        )

        result = registry.wait(handle.agent_id, timeout=5.0)

        assert result.status == SubAgentStatus.COMPLETED
        assert result.output == "done: analyze note"
        assert result.duration_ms >= 0
        assert result.started_at is not None
        assert result.completed_at is not None

        checked = registry.check(handle.agent_id)
        assert checked is not None
        assert checked.status == SubAgentStatus.COMPLETED
    finally:
        registry.shutdown()


def test_subagent_rejects_excessive_recursive_depth():
    registry = SubAgentRegistry(max_concurrent=2)
    try:
        try:
            registry.spawn(
                SubAgentConfig(
                    name="worker",
                    task="nested analyze note",
                    lane="fast",
                    recursion_depth=2,
                    max_recursion_depth=2,
                ),
                harness_factory=lambda _config: _QuickHarness(),
            )
        except Exception as exc:  # noqa: BLE001
            assert "depth" in str(exc).lower()
        else:
            raise AssertionError("expected recursive depth limit to fail")
    finally:
        registry.shutdown()


def test_subagent_normalizes_recursive_budget_scope_and_caps_limits():
    registry = SubAgentRegistry(max_concurrent=2)
    seen_config: SubAgentConfig | None = None

    def harness_factory(config: SubAgentConfig) -> _QuickHarness:
        nonlocal seen_config
        seen_config = config
        return _QuickHarness()

    try:
        handle = registry.spawn(
            SubAgentConfig(
                name="worker",
                task="bounded recursive analysis",
                lane="fast",
                recursion_depth=0,
                max_recursion_depth=3,
                max_steps=9,
                max_tool_calls=2,
                timeout_s=30,
                max_wall_time_sec=5,
                memory_write_scope="proposal_only",
                allow_external_side_effects=True,
                context={"seed": "value"},
            ),
            harness_factory=harness_factory,
        )

        result = registry.wait(handle.agent_id, timeout=5.0)

        assert result.status == SubAgentStatus.COMPLETED
        assert seen_config is not None
        assert seen_config.max_steps == 3
        assert seen_config.timeout_s == 5
        assert seen_config.allow_external_side_effects is False
        assert seen_config.memory_write_scope == "proposal_only"
        assert seen_config.context["institutional_reasoning_mode"] == "recursive"
        assert seen_config.context["budget_scope"]["recursion_depth"] == 1
        assert seen_config.context["budget_scope"]["max_tool_calls"] == 2
        assert seen_config.context["budget_scope"]["memory_write_scope"] == "proposal_only"
        assert seen_config.context["budget_scope"]["allow_external_side_effects"] is False
        assert seen_config.delegation_pattern == "orchestrator_worker"
        assert seen_config.ownership_scope == ("task:worker",)
        assert seen_config.worktree_id == "worktree:worker"
        assert seen_config.mailbox_id == "mailbox:worker"
        assert seen_config.cancel_token.startswith("cancel:")
        assert seen_config.synthesis_trace_id.startswith("synthesis:")
        assert result.tool_calls[0]["budget_scope"]["max_wall_time_sec"] == 5
    finally:
        registry.shutdown()


def test_subagent_registry_describe_and_list_include_config_metadata():
    registry = SubAgentRegistry(max_concurrent=2)
    try:
        handle = registry.spawn(
            SubAgentConfig(name="worker", task="inspect", agent_type="research", lane="fast"),
            harness_factory=lambda _config: _QuickHarness(),
        )

        result = registry.wait(handle.agent_id, timeout=5.0)
        described = registry.describe(handle.agent_id, wait=False)
        listed = registry.list(status="completed")

        assert result.status == SubAgentStatus.COMPLETED
        assert described is not None
        assert described["agent_id"] == handle.agent_id
        assert described["status"] == "completed"
        assert described["config"]["agent_type"] == "research"
        assert described["config"]["lane"] == "fast"
        assert described["output"] == "done: inspect"
        assert listed and listed[0]["agent_id"] == handle.agent_id
    finally:
        registry.shutdown()


def test_subagent_result_includes_normalized_findings_without_changing_output():
    registry = SubAgentRegistry(max_concurrent=2)
    structured_output = json.dumps(
        {
            "findings": [
                {
                    "summary": "The spawn path preserves legacy output compatibility.",
                    "sources": [{"source_path": "brain/agent/subagent.py", "line": 341}],
                    "confidence": 0.91,
                    "verification_status": "verified",
                }
            ],
            "confidence": 0.91,
            "verification_status": "verified",
        }
    )
    try:
        handle = registry.spawn(
            SubAgentConfig(name="worker", task="inspect", lane="fast"),
            harness_factory=lambda _config: _StaticHarness(structured_output),
        )

        result = registry.wait(handle.agent_id, timeout=5.0)
        described = registry.describe(handle.agent_id, wait=False)

        assert result.output == structured_output
        assert result.normalized_result["schema_version"] == "subagent.result.v1"
        assert result.normalized_result["confidence"] == 0.91
        assert result.normalized_result["verification_status"] == "verified"
        assert result.normalized_result["findings"][0]["summary"].startswith("The spawn path")
        assert result.normalized_result["sources"] == [
            {"source_path": "brain/agent/subagent.py", "line": 341}
        ]
        assert described is not None
        assert described["output"] == structured_output
        assert described["normalized_result"] == result.normalized_result
    finally:
        registry.shutdown()


def test_subagent_result_marks_oversized_legacy_output_as_truncated_in_envelope():
    registry = SubAgentRegistry(max_concurrent=2)
    raw_output = "brain/agent/subagent.py:1 " + ("raw dump " * 700)
    try:
        handle = registry.spawn(
            SubAgentConfig(name="worker", task="inspect", lane="fast"),
            harness_factory=lambda _config: _StaticHarness(raw_output),
        )

        result = registry.wait(handle.agent_id, timeout=5.0)

        assert result.output == raw_output
        assert result.normalized_result["raw_output_truncated"] is True
        assert len(result.normalized_result["raw_output_preview"]) <= 4000
        assert result.normalized_result["findings"][0]["summary"].endswith("[truncated]")
        assert result.normalized_result["sources"][0] == {
            "source_path": "brain/agent/subagent.py",
            "line": 1,
        }
        assert result.normalized_result["verification_status"] == "unknown"
    finally:
        registry.shutdown()


def test_subagent_registry_rejects_overlapping_active_ownership_scope():
    registry = SubAgentRegistry(max_concurrent=2)
    release = threading.Event()

    class _BlockingHarness(_QuickHarness):
        def run_turn(self, *args, **kwargs) -> _TurnResult:
            release.wait(timeout=2.0)
            return super().run_turn(*args, **kwargs)

    try:
        first = registry.spawn(
            SubAgentConfig(
                name="worker-a",
                task="inspect a",
                lane="fast",
                ownership_scope=("path:docs/index.md",),
            ),
            harness_factory=lambda _config: _BlockingHarness(),
        )
        try:
            registry.spawn(
                SubAgentConfig(
                    name="worker-b",
                    task="inspect b",
                    lane="fast",
                    ownership_scope=("path:docs/index.md",),
                ),
                harness_factory=lambda _config: _QuickHarness(),
            )
        except Exception as exc:  # noqa: BLE001
            assert "ownership scope overlaps" in str(exc)
        else:
            raise AssertionError("expected overlapping ownership scope to fail")

        release.set()
        registry.wait(first.agent_id, timeout=5.0)
    finally:
        release.set()
        registry.shutdown()


def test_subagent_registry_persists_snapshots(tmp_path):
    store = SubAgentStore(tmp_path / "runtime.db")
    registry = SubAgentRegistry(max_concurrent=2, store=store)
    try:
        handle = registry.spawn(
            SubAgentConfig(
                name="worker",
                task="inspect",
                agent_type="research",
                lane="fast",
                parent_session_id="sess_parent",
                parent_run_id="run_parent",
            ),
            harness_factory=lambda _config: _QuickHarness(),
        )

        result = registry.wait(handle.agent_id, timeout=5.0)
        persisted = store.list(parent_session_id="sess_parent", limit=10)

        assert result.status == SubAgentStatus.COMPLETED
        assert persisted
        assert persisted[0]["agent_id"] == handle.agent_id
        assert persisted[0]["parent_session_id"] == "sess_parent"
        assert persisted[0]["status"] == "completed"
    finally:
        registry.shutdown()


def test_subagent_registry_observes_delegation_edge(tmp_path):
    topology = DelegationTopologyStore(tmp_path / "events.db")
    registry = SubAgentRegistry(max_concurrent=2, delegation_topology_store=topology)
    try:
        handle = registry.spawn(
            SubAgentConfig(
                name="worker",
                task="inspect",
                agent_type="research",
                context={"parent_agent_id": "planner"},
            ),
            harness_factory=lambda _config: _QuickHarness(),
        )
        registry.wait(handle.agent_id, timeout=5.0)

        edges = topology.list(scope="subagent")
        assert len(edges) == 1
        assert edges[0].source_id == "planner"
        assert edges[0].target_id == "research"
        assert edges[0].relation == "spawn_subagent"
        assert edges[0].status == "observed"
    finally:
        registry.shutdown()


def test_subagent_registry_locked_topology_denies_unapproved_edge(tmp_path):
    topology = DelegationTopologyStore(tmp_path / "events.db")
    topology.set_locked("subagent", True)
    registry = SubAgentRegistry(
        max_concurrent=2,
        delegation_topology_store=topology,
        delegation_enforcement="enforce",
    )
    try:
        try:
            registry.spawn(
                SubAgentConfig(
                    name="worker",
                    task="inspect",
                    agent_type="research",
                    context={"parent_agent_id": "planner"},
                ),
                harness_factory=lambda _config: _QuickHarness(),
            )
        except Exception as exc:  # noqa: BLE001
            assert "not approved" in str(exc)
        else:
            raise AssertionError("expected locked topology to deny unapproved edge")

        edges = topology.list(scope="subagent")
        assert len(edges) == 1
        assert edges[0].status == "observed"
    finally:
        registry.shutdown()


def test_subagent_registry_locked_topology_allows_approved_edge(tmp_path):
    topology = DelegationTopologyStore(tmp_path / "events.db")
    topology.approve_edge(
        DelegationEdge(
            scope="subagent",
            source_kind="agent",
            source_id="planner",
            target_kind="subagent",
            target_id="research",
            relation="spawn_subagent",
        ),
        approved_by="pytest",
    )
    topology.set_locked("subagent", True)
    registry = SubAgentRegistry(
        max_concurrent=2,
        delegation_topology_store=topology,
        delegation_enforcement="enforce",
    )
    try:
        handle = registry.spawn(
            SubAgentConfig(
                name="worker",
                task="inspect",
                agent_type="research",
                context={"parent_agent_id": "planner"},
            ),
            harness_factory=lambda _config: _QuickHarness(),
        )
        result = registry.wait(handle.agent_id, timeout=5.0)
        assert result.status == SubAgentStatus.COMPLETED
    finally:
        registry.shutdown()
