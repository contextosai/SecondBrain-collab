"""Gateway runtime and adapter tests."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from brain.agent_runtime import (
    AgentRunner,
    AgentRuntimeConfig,
    AgentRuntimeContext,
    PermissionPolicy,
    PromptComposer,
    PromptContext,
    ToolContext,
    ToolRegistry,
)
from brain.channels.http import HTTPChannelAdapter
from brain.chat.session_store import SessionEvent, SessionStore
from brain.db.topology import StateDatabase, db_path_for
from brain.gateway import GatewayRuntime, MessageEnvelope
from brain.gateway.config import HeartbeatConfig, load_gateway_config
from brain.gateway.inbound_dedupe import InboundDedupeStore
from brain.gateway.lanes import SessionLaneManager
from brain.gateway.outbound_queue import OutboundDeliveryQueue
from brain.providers import register_provider
from brain.providers.base import LLMProvider, ProviderResult, ToolCall
from brain.state import EventLog, run_migrations
from brain.state.db import get_connection

pytestmark = [pytest.mark.integration]


def _init_db(db_path: Path) -> Path:
    run_migrations(db_path)
    return db_path


def _event_log(db_path: Path) -> EventLog:
    return EventLog(_init_db(db_path))


def _runtime_db_path(db_path: Path) -> Path:
    return db_path_for(StateDatabase.RUNTIME, db_path)


def _runtime_connection(db_path: Path):
    return get_connection(_runtime_db_path(db_path))


class _StubProvider(LLMProvider):
    model = "stub"

    def generate(
        self,
        messages,
        tools,
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (messages, tools, tool_choice, stream, timeout_s)
        return ProviderResult(text="stub-response")


class _NoopMemory:
    def save(self, **kwargs):
        _ = kwargs
        return "noop"

    def search(self, query: str, top_k: int = 5):
        _ = (query, top_k)
        return []


class _ApprovalToolProvider(LLMProvider):
    model = "approval-stub"

    def generate(
        self,
        messages,
        tools,
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (tools, tool_choice, stream, timeout_s)
        has_tool_result = any(msg.get("role") == "tool" for msg in messages)
        if has_tool_result:
            return ProviderResult(text="tool turn complete")
        return ProviderResult(
            text="",
            tool_calls=[
                ToolCall(
                    id="call_approval_1",
                    name="run_command",
                    arguments={"command": "uname -s"},
                )
            ],
        )


class _FailProvider(LLMProvider):
    model = "fail-stub"

    def generate(
        self,
        messages,
        tools,
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (messages, tools, tool_choice, stream, timeout_s)
        raise RuntimeError("provider boom")


class _SecretFailProvider(LLMProvider):
    model = "secret-fail-stub"

    def generate(
        self,
        messages,
        tools,
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (messages, tools, tool_choice, stream, timeout_s)
        raise RuntimeError("provider boom sk-ABCDEF1234567890ZZZZ user@example.com")


class _EmptyProvider(LLMProvider):
    model = "empty-stub"

    def generate(
        self,
        messages,
        tools,
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (messages, tools, tool_choice, stream, timeout_s)
        return ProviderResult(text="")


class _SlowProvider(LLMProvider):
    model = "slow-stub"
    calls = 0
    _calls_lock = threading.Lock()

    def generate(
        self,
        messages,
        tools,
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (messages, tools, tool_choice, stream, timeout_s)
        with self._calls_lock:
            _SlowProvider.calls += 1
        time.sleep(0.15)
        return ProviderResult(text="slow-response")


class _EvidenceNoCiteProvider(LLMProvider):
    model = "evidence-no-cite"

    def generate(
        self,
        messages,
        tools,
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (messages, tools, tool_choice, stream, timeout_s)
        return ProviderResult(text="This is a factual answer without sources.")


class _EvidenceWithCiteProvider(LLMProvider):
    model = "evidence-with-cite"

    def generate(
        self,
        messages,
        tools,
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (messages, tools, tool_choice, stream, timeout_s)
        return ProviderResult(text="Evidence: https://example.com/report")


class _InvalidToolCallIdProvider(LLMProvider):
    model = "invalid-tool-call-id"

    def generate(
        self,
        messages,
        tools,
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        _ = (tools, tool_choice, stream, timeout_s)
        has_tool_result = any(msg.get("role") == "tool" for msg in messages)
        if has_tool_result:
            return ProviderResult(text="tool turn complete")
        return ProviderResult(
            text="",
            tool_calls=[
                ToolCall(
                    id="bad id\nwith symbols &&",
                    name="read_file",
                    arguments={"path": "note.txt"},
                )
            ],
        )


def test_session_event_append_is_atomic_and_ordered(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    event_log = _event_log(db_path)
    store = SessionStore(event_log)
    session_id = "sess_atomic"
    store.create(session_id=session_id, provider="local", model="echo", web_mode="off")

    def _append(i: int) -> int:
        return store.append_event(session_id, "user_message", {"text": f"msg-{i}"})

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(_append, range(80)))

    events = store.list_events(session_id, after_event_id=0, limit=200)
    assert len(events) == 80
    assert len(set(ids)) == 80
    assert [e.event_id for e in events] == sorted(ids)


def test_session_lane_serializes_realtime_turns():
    async def _run() -> list[str]:
        lanes = SessionLaneManager()
        trace: list[str] = []

        async def op_one():
            await asyncio.sleep(0.03)
            trace.append("first")
            return "first"

        async def op_two():
            trace.append("second")
            return "second"

        t1 = asyncio.create_task(lanes.submit_realtime("sess_lane", op_one))
        await asyncio.sleep(0.005)
        t2 = asyncio.create_task(lanes.submit_realtime("sess_lane", op_two))
        await asyncio.gather(t1, t2)
        return trace

    trace = asyncio.run(_run())
    assert trace == ["first", "second"]


def test_session_lanes_cleanup_after_work():
    async def _run() -> int:
        lanes = SessionLaneManager()

        async def op():
            return "ok"

        result = await lanes.submit_realtime("sess_cleanup", op)
        assert result == "ok"
        await asyncio.sleep(0)
        return lanes.active_session_count()

    active_count = asyncio.run(_run())
    assert active_count == 0


def test_session_lanes_isolate_heartbeat_from_realtime():
    async def _run() -> list[str]:
        lanes = SessionLaneManager()
        trace: list[str] = []

        async def realtime_op():
            trace.append("realtime_start")
            await asyncio.sleep(0.05)
            trace.append("realtime_end")
            return "rt"

        async def heartbeat_op():
            trace.append("heartbeat_start")
            await asyncio.sleep(0.01)
            trace.append("heartbeat_end")
            return "hb"

        t_rt = asyncio.create_task(lanes.submit_realtime("sess_mix", realtime_op))
        await asyncio.sleep(0.001)
        t_hb = asyncio.create_task(lanes.submit_heartbeat("sess_mix", heartbeat_op))
        await asyncio.gather(t_rt, t_hb)
        return trace

    trace = asyncio.run(_run())
    assert trace == ["realtime_start", "realtime_end", "heartbeat_start", "heartbeat_end"]


def test_inbound_dedupe_prune_trims_cache_to_max_rows(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    run_migrations(db_path)
    store = InboundDedupeStore(db_path, ttl_s=3600, max_rows=2)

    for idx in range(3):
        token = f"token-{idx}"
        store.put(
            dedupe_key=InboundDedupeStore.dedupe_key(
                channel="http",
                peer_id="peer_trim",
                thread_id=None,
                token=token,
            ),
            request_fingerprint=InboundDedupeStore.request_fingerprint({"msg": idx}),
            channel="http",
            peer_id="peer_trim",
            thread_id=None,
            text=f"reply-{idx}",
            session_id="main:p:peer_trim",
            agent_id="main",
            approval_request_id=None,
        )

    removed = store.prune_expired()
    counts = store.counts()
    assert removed >= 1
    assert int(counts.get("active") or 0) == 2


def test_compaction_creates_system_summary_and_keeps_recent_window(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    event_log = _event_log(db_path)
    store = SessionStore(event_log)
    session_id = "sess_compact"
    store.create(session_id=session_id, provider="local", model="echo", web_mode="off")

    for idx in range(10):
        store.append_event(session_id, "user_message", {"text": f"{idx} " + ("x" * 400)})
        store.append_event(session_id, "assistant_text", {"text": f"ack-{idx}"})

    constitution = Path(temp_dir) / "CONSTITUTION.md"
    soul = Path(temp_dir) / "SOUL.md"
    constitution.write_text("constitution", encoding="utf-8")
    soul.write_text("soul", encoding="utf-8")

    runner = AgentRunner(
        agent_id="main",
        provider=_StubProvider(),
        session_store=store,
        tools=ToolRegistry(
            workspace_root=Path(temp_dir),
            permission_policy=PermissionPolicy(db_path),
            tools_allowlist=["read_file"],
        ),
        prompt_composer=PromptComposer(constitution_path=constitution, soul_path=soul),
        runtime_memory=_NoopMemory(),
        config=AgentRuntimeConfig(max_steps=2, token_limit=300, preserve_recent_events=4),
    )
    asyncio.run(
        runner.run_turn(
            text="new turn",
            context=AgentRuntimeContext(
                agent_id="main",
                session_id=session_id,
                channel="http",
                peer_id="person_1",
            ),
        )
    )

    events = store.list_events(session_id, after_event_id=0, limit=500)
    summary_events = [e for e in events if e.type == "system_summary"]
    assert summary_events, "expected at least one system_summary event"
    diagnostics = [e for e in events if e.type == "runtime_diagnostics"]
    assert diagnostics
    latest_diag = diagnostics[-1].payload
    assert bool(latest_diag.get("compaction_triggered")) is True
    assert bool(latest_diag.get("summary_event_created")) is True
    assert int(latest_diag.get("prompt_event_count") or 0) <= 4

    assert events[-1].type == "assistant_text"
    assert any(e.type == "user_message" for e in events[-5:])
    assert any(e.type == "usage" for e in events[-5:])


def test_runtime_diagnostics_event_records_prompt_shape(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    event_log = _event_log(db_path)
    store = SessionStore(event_log)
    session_id = "sess_diag"
    store.create(session_id=session_id, provider="local", model="echo", web_mode="off")

    constitution = Path(temp_dir) / "CONSTITUTION.md"
    soul = Path(temp_dir) / "SOUL.md"
    agents = Path(temp_dir) / "AGENTS.md"
    constitution.write_text("constitution", encoding="utf-8")
    soul.write_text("soul", encoding="utf-8")
    agents.write_text("diag instruction layer", encoding="utf-8")
    (Path(temp_dir) / ".git").mkdir(parents=True, exist_ok=True)

    runner = AgentRunner(
        agent_id="main",
        provider=_StubProvider(),
        session_store=store,
        tools=ToolRegistry(
            workspace_root=Path(temp_dir),
            permission_policy=PermissionPolicy(db_path),
            tools_allowlist=["read_file"],
        ),
        prompt_composer=PromptComposer(
            constitution_path=constitution,
            soul_path=soul,
            working_dir=Path(temp_dir),
        ),
        runtime_memory=_NoopMemory(),
        config=AgentRuntimeConfig(max_steps=2, token_limit=1200, preserve_recent_events=6),
    )
    asyncio.run(
        runner.run_turn(
            text="hello diagnostics",
            context=AgentRuntimeContext(
                agent_id="main",
                session_id=session_id,
                channel="http",
                peer_id="person_diag",
            ),
        )
    )

    events = store.list_events(session_id, after_event_id=0, limit=200)
    diag_events = [e for e in events if e.type == "runtime_diagnostics"]
    assert diag_events
    payload = diag_events[-1].payload
    assert int(payload.get("system_prompt_chars") or 0) > 0
    assert int(payload.get("prompt_message_count") or 0) >= 1
    assert int(payload.get("prompt_tokens_estimate") or 0) > 0
    assert int(payload.get("memory_hits") or 0) == 0
    assert str(payload.get("approval_mode") or "") == "safe"
    assert int(payload.get("instruction_layer_count") or 0) == 1
    sources = payload.get("instruction_layer_sources")
    assert isinstance(sources, list)
    resolved_sources = {str(Path(str(item)).resolve()) for item in sources}
    assert str(agents.resolve()) in resolved_sources
    assert bool(payload.get("compaction_triggered")) is False
    assert bool(payload.get("summary_event_created")) is False


def test_researcher_evidence_mode_rejects_uncited_answer(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    event_log = _event_log(db_path)
    store = SessionStore(event_log)
    session_id = "sess_evidence_reject"
    store.create(session_id=session_id, provider="local", model="echo", web_mode="off")

    constitution = Path(temp_dir) / "CONSTITUTION.md"
    soul = Path(temp_dir) / "SOUL.md"
    constitution.write_text("constitution", encoding="utf-8")
    soul.write_text("soul", encoding="utf-8")

    runner = AgentRunner(
        agent_id="researcher",
        provider=_EvidenceNoCiteProvider(),
        session_store=store,
        tools=ToolRegistry(
            workspace_root=Path(temp_dir),
            permission_policy=PermissionPolicy(db_path),
            tools_allowlist=["read_file"],
        ),
        prompt_composer=PromptComposer(constitution_path=constitution, soul_path=soul),
        runtime_memory=_NoopMemory(),
        config=AgentRuntimeConfig(max_steps=2, token_limit=800, preserve_recent_events=4),
        evidence_mode=True,
    )

    result = asyncio.run(
        runner.run_turn(
            text="Explain this claim.",
            context=AgentRuntimeContext(
                agent_id="researcher",
                session_id=session_id,
                channel="http",
                peer_id="person_ev",
            ),
        )
    )
    assert "need evidence" in result.assistant_text.lower()


def test_researcher_evidence_mode_allows_cited_answer(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    event_log = _event_log(db_path)
    store = SessionStore(event_log)
    session_id = "sess_evidence_allow"
    store.create(session_id=session_id, provider="local", model="echo", web_mode="off")

    constitution = Path(temp_dir) / "CONSTITUTION.md"
    soul = Path(temp_dir) / "SOUL.md"
    constitution.write_text("constitution", encoding="utf-8")
    soul.write_text("soul", encoding="utf-8")

    runner = AgentRunner(
        agent_id="researcher",
        provider=_EvidenceWithCiteProvider(),
        session_store=store,
        tools=ToolRegistry(
            workspace_root=Path(temp_dir),
            permission_policy=PermissionPolicy(db_path),
            tools_allowlist=["read_file"],
        ),
        prompt_composer=PromptComposer(constitution_path=constitution, soul_path=soul),
        runtime_memory=_NoopMemory(),
        config=AgentRuntimeConfig(max_steps=2, token_limit=800, preserve_recent_events=4),
        evidence_mode=True,
    )

    result = asyncio.run(
        runner.run_turn(
            text="Explain this claim with sources.",
            context=AgentRuntimeContext(
                agent_id="researcher",
                session_id=session_id,
                channel="http",
                peer_id="person_ev",
            ),
        )
    )
    assert "https://example.com/report" in result.assistant_text


def test_runner_normalizes_provider_tool_call_ids(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    event_log = _event_log(db_path)
    store = SessionStore(event_log)
    session_id = "sess_tool_call_id_norm"
    store.create(session_id=session_id, provider="local", model="echo", web_mode="off")

    constitution = Path(temp_dir) / "CONSTITUTION.md"
    soul = Path(temp_dir) / "SOUL.md"
    constitution.write_text("constitution", encoding="utf-8")
    soul.write_text("soul", encoding="utf-8")
    (Path(temp_dir) / "note.txt").write_text("hello", encoding="utf-8")

    runner = AgentRunner(
        agent_id="main",
        provider=_InvalidToolCallIdProvider(),
        session_store=store,
        tools=ToolRegistry(
            workspace_root=Path(temp_dir),
            permission_policy=PermissionPolicy(db_path),
            tools_allowlist=["read_file"],
        ),
        prompt_composer=PromptComposer(constitution_path=constitution, soul_path=soul),
        runtime_memory=_NoopMemory(),
        config=AgentRuntimeConfig(max_steps=3, token_limit=800, preserve_recent_events=4),
    )

    result = asyncio.run(
        runner.run_turn(
            text="read note",
            context=AgentRuntimeContext(
                agent_id="main",
                session_id=session_id,
                channel="http",
                peer_id="person_tools",
            ),
        )
    )
    assert "complete" in result.assistant_text

    events = store.list_events(session_id, after_event_id=0, limit=100)
    tool_call = next(e for e in events if e.type == "tool_call")
    tool_result = next(e for e in events if e.type == "tool_result")
    call_id = str(tool_call.payload.get("tool_call_id") or "")
    assert call_id
    assert "\n" not in call_id
    assert " " not in call_id
    assert call_id == str(tool_result.payload.get("tool_call_id") or "")


def test_events_to_messages_sanitizes_tool_result_payload():
    long_output = "x" * 2000 + "SECRET_TAIL"
    event = SessionEvent(
        event_id=1,
        session_id="sess_sanitize",
        ts="2026-01-01T00:00:00+00:00",
        type="tool_result",
        payload={"tool_call_id": "call_1", "status": "ok", "output": long_output},
    )

    rows = AgentRunner._events_to_messages([event])
    assert len(rows) == 1
    assert rows[0].get("role") == "user"
    content = str(rows[0].get("content") or "")
    assert "[Untrusted tool result context]" in content
    assert "output_preview" in content
    assert "output_truncated" in content
    assert "SECRET_TAIL" not in content


def test_prompt_composer_includes_layered_agents_instructions(tmp_path):
    repo = tmp_path / "repo"
    cwd = repo / "apps" / "gateway"
    cwd.mkdir(parents=True, exist_ok=True)
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    (repo / "AGENTS.md").write_text("root gateway guidance", encoding="utf-8")
    (cwd / "AGENTS.override.md").write_text("cwd gateway override", encoding="utf-8")
    constitution = repo / "CONSTITUTION.md"
    soul = repo / "SOUL.md"
    constitution.write_text("constitution text", encoding="utf-8")
    soul.write_text("soul text", encoding="utf-8")

    composer = PromptComposer(
        constitution_path=constitution,
        soul_path=soul,
        working_dir=cwd,
    )
    rendered = composer.compose(PromptContext())

    assert "[Agent instruction layers]" in rendered
    assert "root gateway guidance" in rendered
    assert "cwd gateway override" in rendered
    assert rendered.index("root gateway guidance") < rendered.index("cwd gateway override")


def test_prompt_composer_includes_intelligence_sections(tmp_path):
    constitution = tmp_path / "CONSTITUTION.md"
    soul = tmp_path / "SOUL.md"
    constitution.write_text("constitution text", encoding="utf-8")
    soul.write_text("soul text", encoding="utf-8")

    context = PromptContext(
        strategy_tips=["Exclude node_modules from file searches", "Prefer type hints in Python"],
        insights=[
            "Users frequently discuss deployment topics",
            "Performance is a recurring concern",
        ],
    )
    composer = PromptComposer(constitution, soul, working_dir=tmp_path)
    rendered = composer.compose(context)

    assert "[PROMPT META]" in rendered
    assert "[LEARNED ADJUSTMENTS]" in rendered
    assert "Exclude node_modules" in rendered
    assert "Prefer type hints" in rendered
    assert "[CROSS-SESSION INSIGHTS]" in rendered
    assert "deployment topics" in rendered
    assert "Performance" in rendered


def test_prompt_composer_empty_intelligence_sections_omitted(tmp_path):
    constitution = tmp_path / "CONSTITUTION.md"
    soul = tmp_path / "SOUL.md"
    constitution.write_text("constitution text", encoding="utf-8")
    soul.write_text("soul text", encoding="utf-8")

    context = PromptContext(strategy_tips=[], insights=[])
    composer = PromptComposer(constitution, soul, working_dir=tmp_path)
    rendered = composer.compose(context)

    assert "[LEARNED ADJUSTMENTS]" not in rendered
    assert "[CROSS-SESSION INSIGHTS]" not in rendered


def test_prompt_composer_adds_trusted_runtime_metadata_block(tmp_path):
    constitution = tmp_path / "CONSTITUTION.md"
    soul = tmp_path / "SOUL.md"
    constitution.write_text("constitution text", encoding="utf-8")
    soul.write_text("soul text", encoding="utf-8")

    context = PromptContext(
        runtime_constraints={"agent_id": "main", "session_id": "sess_123", "approval_mode": "safe"}
    )
    composer = PromptComposer(constitution, soul, working_dir=tmp_path)
    rendered = composer.compose(context)

    assert "[TRUSTED RUNTIME METADATA]" in rendered
    assert '"agent_id": "main"' in rendered
    assert '"approval_mode": "safe"' in rendered


def test_permission_policy_requires_approval_and_allows_after_grant(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path)
    registry = ToolRegistry(workspace_root=Path(temp_dir), permission_policy=policy)

    async def _run():
        ctx = ToolContext(session_id="sess_perm", agent_id="main", person_id="person_1")
        dangerous = await registry.execute("run_command", {"command": "rm -rf /tmp/x"}, ctx)
        assert dangerous.status == "needs_approval"
        assert dangerous.request_id

        pending = await registry.execute("run_command", {"command": "uname -s"}, ctx)
        assert pending.status == "needs_approval"
        assert pending.request_id

        ok, _msg = policy.resolve_approval(pending.request_id, approve=True, scope="agent")
        assert ok is True

        allowed = await registry.execute("run_command", {"command": "uname -s"}, ctx)
        assert allowed.status != "needs_approval"
        assert allowed.request_id is None

    asyncio.run(_run())

    with _runtime_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT decision
            FROM approvals
            WHERE command_pattern LIKE 'cmdsha:%' AND scope = 'agent'
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """
        ).fetchone()
    assert row is not None
    assert str(row[0]).lower() == "allow"


def test_permission_policy_read_only_mode_denies_command_without_request(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path, approval_mode="read_only")
    registry = ToolRegistry(workspace_root=Path(temp_dir), permission_policy=policy)

    async def _run() -> None:
        ctx = ToolContext(session_id="sess_perm_ro", agent_id="main", person_id="person_1")
        blocked = await registry.execute("run_command", {"command": "uname -s"}, ctx)
        assert blocked.status == "error"
        assert "read_only" in str(blocked.output.get("error") or "")
        assert blocked.request_id is None

    asyncio.run(_run())

    with _runtime_connection(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM approval_requests").fetchone()[0]
    assert int(count) == 0


def test_permission_policy_full_mode_allows_non_dangerous_and_denies_dangerous(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path, approval_mode="full")
    registry = ToolRegistry(workspace_root=Path(temp_dir), permission_policy=policy)

    async def _run() -> None:
        ctx = ToolContext(session_id="sess_perm_full", agent_id="main", person_id="person_1")
        allowed = await registry.execute("run_command", {"command": "uname -s"}, ctx)
        assert allowed.status != "needs_approval"
        assert allowed.request_id is None

        denied = await registry.execute("run_command", {"command": "rm -rf /tmp/forbidden"}, ctx)
        assert denied.status == "error"
        assert "dangerous command" in str(denied.output.get("error") or "").lower()
        assert denied.request_id is None

    asyncio.run(_run())

    with _runtime_connection(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM approval_requests").fetchone()[0]
    assert int(count) == 0


def test_tool_registry_write_file_requires_approval_in_safe_mode(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path, approval_mode="safe")
    registry = ToolRegistry(
        workspace_root=Path(temp_dir), permission_policy=policy, tools_allowlist=["write_file"]
    )
    target = Path(temp_dir) / "notes.txt"

    async def _run() -> None:
        ctx = ToolContext(session_id="sess_write_safe", agent_id="main", person_id="person_1")
        pending = await registry.execute(
            "write_file", {"path": "notes.txt", "content": "hello"}, ctx
        )
        assert pending.status == "needs_approval"
        assert pending.request_id
        assert not target.exists()
        request = policy.get_request(pending.request_id)
        assert request is not None
        payload = request.get("payload") if isinstance(request, dict) else {}
        pattern = str((payload or {}).get("pattern") or "")
        req_argv = list((payload or {}).get("argv") or [])
        req_cwd = str((payload or {}).get("cwd") or "")
        expected = PermissionPolicy.command_pattern(
            req_argv,
            req_cwd,
            namespace="write_file",
        )
        legacy = PermissionPolicy.command_pattern(req_argv, req_cwd)
        assert pattern == expected
        assert pattern != legacy

        ok, _ = policy.resolve_approval(pending.request_id, approve=True, scope="agent")
        assert ok is True

        allowed = await registry.execute(
            "write_file", {"path": "notes.txt", "content": "hello"}, ctx
        )
        assert allowed.status == "ok"
        assert target.read_text(encoding="utf-8") == "hello"

    asyncio.run(_run())


def test_tool_registry_write_file_blocked_in_read_only_mode(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path, approval_mode="read_only")
    registry = ToolRegistry(
        workspace_root=Path(temp_dir), permission_policy=policy, tools_allowlist=["write_file"]
    )
    target = Path(temp_dir) / "blocked.txt"

    async def _run() -> None:
        ctx = ToolContext(session_id="sess_write_ro", agent_id="main", person_id="person_1")
        blocked = await registry.execute("write_file", {"path": "blocked.txt", "content": "x"}, ctx)
        assert blocked.status == "error"
        assert "read_only" in str(blocked.output.get("error") or "")
        assert not target.exists()

    asyncio.run(_run())

    with _runtime_connection(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM approval_requests").fetchone()[0]
    assert int(count) == 0


def test_tool_registry_write_file_allowed_in_full_mode(temp_dir):
    from brain.background_sessions.file_checkpoints import FileCheckpointManager

    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path, approval_mode="full")
    registry = ToolRegistry(
        workspace_root=Path(temp_dir), permission_policy=policy, tools_allowlist=["write_file"]
    )
    target = Path(temp_dir) / "full.txt"

    async def _run() -> None:
        ctx = ToolContext(session_id="sess_write_full", agent_id="main", person_id="person_1")
        allowed = await registry.execute("write_file", {"path": "full.txt", "content": "ok"}, ctx)
        assert allowed.status == "ok"
        checkpoint_id = allowed.output["checkpoint_id"]
        manifest = FileCheckpointManager(default_root=Path(temp_dir)).get_checkpoint(checkpoint_id)
        assert manifest.entries[0].kind == "missing"
        assert target.read_text(encoding="utf-8") == "ok"

    asyncio.run(_run())

    with _runtime_connection(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM approval_requests").fetchone()[0]
    assert int(count) == 0


def test_permission_policy_reuses_pending_request_for_same_command(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path)

    first = policy.evaluate_command(
        argv=["uname", "-s"],
        cwd="/tmp",
        session_id="sess_pending_reuse",
        agent_id="main",
        person_id="person_1",
    )
    second = policy.evaluate_command(
        argv=["uname", "-s"],
        cwd="/tmp",
        session_id="sess_pending_reuse",
        agent_id="main",
        person_id="person_1",
    )

    assert first.allowed is False
    assert second.allowed is False
    assert first.request_id
    assert second.request_id == first.request_id

    with _runtime_connection(db_path) as conn:
        count = conn.execute(
            """
            SELECT COUNT(*)
            FROM approval_requests
            WHERE session_id = 'sess_pending_reuse' AND agent_id = 'main' AND status = 'pending'
            """
        ).fetchone()[0]
    assert int(count) == 1


def test_permission_policy_redacts_sensitive_payload_fields(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path)

    request_id = policy.create_approval_request(
        session_id="sess_redact_req",
        agent_id="main",
        tool_name="run_command",
        person_id="person_redact",
        payload={
            "argv": [
                "curl",
                "-H",
                "Authorization: Bearer sk-ABCDEF1234567890ZZZZ",
                "https://example.com/u/user@example.com",
            ],
            "pattern": PermissionPolicy.command_pattern(["curl", "https://example.com"], "/tmp"),
            "reason": "contains secret",
        },
    )

    row = policy.get_request(request_id)
    assert row is not None
    payload = row["payload"]
    payload_text = json.dumps(payload, ensure_ascii=True)
    assert "[REDACTED]" in payload_text
    assert "sk-ABCDEF1234567890ZZZZ" not in payload_text
    assert "user@example.com" not in payload_text

    listed = policy.list_requests(status="pending", limit=20)
    listed_payload_text = json.dumps(listed, ensure_ascii=True)
    assert "[REDACTED]" in listed_payload_text
    assert "sk-ABCDEF1234567890ZZZZ" not in listed_payload_text

    with _runtime_connection(db_path) as conn:
        stored_raw = conn.execute(
            "SELECT payload_json FROM approval_requests WHERE request_id = ? LIMIT 1",
            (request_id,),
        ).fetchone()
    assert stored_raw is not None
    stored_text = str(stored_raw[0] or "")
    assert "[REDACTED]" in stored_text
    assert "sk-ABCDEF1234567890ZZZZ" not in stored_text
    assert "user@example.com" not in stored_text


def test_permission_policy_detects_dangerous_arguments():
    assert PermissionPolicy.is_dangerous(["find", ".", "-delete"]) is True
    assert PermissionPolicy.is_dangerous(["find", ".", "-exec", "rm", "{}", ";"]) is True
    assert PermissionPolicy.is_dangerous(["sed", "-i", "s/a/b/", "file.txt"]) is True
    assert PermissionPolicy.is_dangerous(["find", ".", "-name", "*.py"]) is False
    assert PermissionPolicy.is_dangerous(["sed", "-n", "1,5p", "file.txt"]) is False


def test_permission_policy_resolve_is_atomic_under_concurrency(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path)
    request_id = policy.create_approval_request(
        session_id="sess_atomic_approval",
        agent_id="main",
        tool_name="run_command",
        person_id="person_atomic",
        payload={
            "argv": ["uname", "-s"],
            "pattern": PermissionPolicy.command_pattern(["uname", "-s"], None),
            "reason": "test",
        },
    )

    def _resolve() -> tuple[bool, str]:
        return policy.resolve_approval(request_id, approve=True, scope="person")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: _resolve(), range(8)))

    success_count = sum(1 for ok, _ in results if ok)
    assert success_count == 1
    assert any("already" in msg.lower() for ok, msg in results if not ok)

    with _runtime_connection(db_path) as conn:
        approvals_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM approvals
            WHERE command_pattern LIKE 'cmdsha:%' AND scope = 'person' AND scope_id = 'person_atomic'
            """  # noqa: E501
        ).fetchone()[0]
        legacy_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM command_approvals
            WHERE command_pattern LIKE 'cmdsha:%' AND scope = 'person' AND scope_id = 'person_atomic'
            """  # noqa: E501
        ).fetchone()[0]
    assert int(approvals_count) == 1
    assert int(legacy_count) == 1

    request = policy.get_request(request_id)
    assert request is not None
    assert request["status"] == "approved"


def test_permission_policy_lists_and_revokes_rules(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path)
    request_id = policy.create_approval_request(
        session_id="sess_rule_list",
        agent_id="main",
        tool_name="run_command",
        person_id="person_rule",
        payload={
            "argv": ["uname", "-s"],
            "pattern": PermissionPolicy.command_pattern(["uname", "-s"], "/tmp"),
            "reason": "test",
        },
    )
    ok, _ = policy.resolve_approval(request_id, approve=True, scope="person")
    assert ok is True

    rules = policy.list_approval_rules(limit=10)
    assert rules
    rule_id = int(rules[0]["rule_id"])
    revoked, message = policy.revoke_approval_rule(rule_id)
    assert revoked is True
    assert "revoked" in message.lower()

    rules_after = policy.list_approval_rules(limit=10)
    assert all(int(row["rule_id"]) != rule_id for row in rules_after)


def test_permission_policy_expires_pending_requests(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path)
    request_id = policy.create_approval_request(
        session_id="sess_expire_req",
        agent_id="main",
        tool_name="run_command",
        person_id="person_expire",
        payload={
            "argv": ["uname", "-s"],
            "pattern": PermissionPolicy.command_pattern(["uname", "-s"], "/tmp"),
            "reason": "expire test",
        },
    )
    with _runtime_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE approval_requests
            SET created_at = '2000-01-01T00:00:00+00:00'
            WHERE request_id = ?
            """,
            (request_id,),
        )

    expired = policy.expire_pending_requests(max_age_hours=0.0)
    assert expired >= 1
    request = policy.get_request(request_id)
    assert request is not None
    assert request["status"] == "expired"


def test_http_adapter_chat_persists_events(test_env):
    pytest.importorskip("fastapi")

    config_path = Path(test_env["temp_dir"]) / "gateway.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "researcher").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    (agents_root / "researcher" / "SOUL.md").write_text("research soul", encoding="utf-8")

    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            },
            {
                "id": "researcher",
                "name": "Researcher",
                "soul_path": str(agents_root / "researcher" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": ["/research"],
                "evidence_mode": True,
            },
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    runtime = GatewayRuntime(config_path=config_path)
    adapter = HTTPChannelAdapter(host="127.0.0.1", port=0, runtime=runtime)

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        resp = client.post(
            "/chat",
            json={"channel_peer_id": "peer_http_1", "message": "hello world"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["reply"]
        session_id = body["session_id"]

    events = runtime.session_store.list_events(session_id, after_event_id=0, limit=50)
    assert any(e.type == "user_message" for e in events)
    assert any(e.type == "assistant_text" for e in events)


def test_http_approve_endpoint_records_approval_event(test_env):
    pytest.importorskip("fastapi")
    register_provider("approvaltest_http", lambda model: _ApprovalToolProvider())

    config_path = Path(test_env["temp_dir"]) / "gateway-http-approval.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-approval"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "researcher").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    (agents_root / "researcher" / "SOUL.md").write_text("research soul", encoding="utf-8")

    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "approvaltest_http",
                "model": "approval-stub",
                "tools_allowlist": ["run_command"],
                "routing_prefixes": [],
            },
            {
                "id": "researcher",
                "name": "Researcher",
                "soul_path": str(agents_root / "researcher" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": ["/research"],
            },
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    runtime = GatewayRuntime(config_path=config_path)
    adapter = HTTPChannelAdapter(host="127.0.0.1", port=0, runtime=runtime)

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        chat = client.post(
            "/chat", json={"channel_peer_id": "peer_http_approval", "message": "please run uname"}
        )
        assert chat.status_code == 200
        body = chat.json()
        req_id = body.get("approval_request_id")
        assert req_id

        wrong = client.post(f"/approve/{req_id}", json={"channel_peer_id": "peer_http_other"})
        assert wrong.status_code == 403

        approve = client.post(f"/approve/{req_id}", json={"channel_peer_id": "peer_http_approval"})
        assert approve.status_code == 200
        assert approve.json()["ok"] is True

        duplicate = client.post(
            f"/approve/{req_id}", json={"channel_peer_id": "peer_http_approval"}
        )
        assert duplicate.status_code == 409

    request = runtime.policy.get_request(req_id)
    assert request is not None
    events = runtime.session_store.list_events(request["session_id"], after_event_id=0, limit=200)
    assert any(e.type == "approval_grant" and e.payload.get("request_id") == req_id for e in events)


def test_prefix_routes_to_researcher_agent(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-routing.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-routing"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "researcher").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    (agents_root / "researcher" / "SOUL.md").write_text("research soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            },
            {
                "id": "researcher",
                "name": "Researcher",
                "soul_path": str(agents_root / "researcher" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": ["/research"],
                "evidence_mode": True,
            },
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_routing_1",
                text="/research summarize this",
            )
        )
    )
    assert reply.agent_id == "researcher"
    assert reply.session_id.startswith("researcher:")


def test_identity_router_link_list_unlink_flow(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-identity-router.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-identity-router"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    runtime.router.link_identity(
        person_id="person_manual", channel="telegram", external_peer_id="u123", verified=True
    )
    rows = runtime.router.list_identities(person_id="person_manual")
    assert rows
    assert any(row["channel"] == "telegram" and row["external_peer_id"] == "u123" for row in rows)

    resolved = runtime.router.resolve_person_id(
        channel="telegram", external_peer_id="u123", person_hint=None
    )
    assert resolved == "person_manual"

    removed = runtime.router.unlink_identity(channel="telegram", external_peer_id="u123")
    assert removed is True
    removed_again = runtime.router.unlink_identity(channel="telegram", external_peer_id="u123")
    assert removed_again is False


def test_approval_commands_emit_approval_events(test_env):
    register_provider("approvaltest", lambda model: _ApprovalToolProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-approval-events.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-approval"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "researcher").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    (agents_root / "researcher" / "SOUL.md").write_text("research soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "approvaltest",
                "model": "approval-stub",
                "tools_allowlist": ["run_command"],
                "routing_prefixes": [],
            },
            {
                "id": "researcher",
                "name": "Researcher",
                "soul_path": str(agents_root / "researcher" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": ["/research"],
            },
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    first = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_approval_events",
                text="Please run uname -s",
            )
        )
    )
    assert first.approval_request_id
    req_id = first.approval_request_id
    assert req_id is not None

    asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_approval_events",
                text=f"/approve {req_id}",
            )
        )
    )

    request = runtime.policy.get_request(req_id)
    assert request is not None
    events = runtime.session_store.list_events(request["session_id"], after_event_id=0, limit=200)
    assert any(
        e.type == "approval_request" and e.payload.get("request_id") == req_id for e in events
    )
    assert any(e.type == "approval_grant" and e.payload.get("request_id") == req_id for e in events)


def test_malformed_approval_command_returns_usage(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-approval-usage.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-approval-usage"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_usage",
                text="/approve",
            )
        )
    )
    assert "usage" in reply.text.lower()
    assert reply.approval_request_id is None

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_usage",
                text="/deny   ",
            )
        )
    )
    assert "usage" in reply.text.lower()
    assert reply.approval_request_id is None


def test_codex_bridge_usage_returns_usage_text(test_env):
    register_provider("local", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-codex-usage.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-codex-usage"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_codex_usage",
                text="/codex",
            )
        )
    )
    assert "usage: /codex" in reply.text.lower()
    assert reply.approval_request_id is None


def test_myday_brief_returns_operational_snapshot(test_env):
    register_provider("local", lambda model: _StubProvider())
    (Path(test_env["vault"]) / "ops-notes.md").write_text(
        "# Ops\nTODO: investigate flaky sync\nOPENLOOP: decide cadence\n",
        encoding="utf-8",
    )

    config_path = Path(test_env["temp_dir"]) / "gateway-myday.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-myday"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    req_id = runtime.policy.create_approval_request(
        session_id="main:p:person_ops",
        agent_id="main",
        tool_name="run_command",
        person_id="person_ops",
        payload={"display": "echo hi", "pattern": "cmdsha:test"},
    )
    integration = runtime.integration_store.upsert(
        name="github_main",
        integration_type="github",
        status="active",
        config={},
    )
    run_id = runtime.integration_store.record_run_start(
        integration_id=integration.integration_id, trigger="manual"
    )
    runtime.integration_store.record_run_complete(run_id=run_id, status="failed", error_text="boom")

    runtime.session_store.create(
        session_id="ops:errors", provider="local", model="echo", web_mode="off"
    )
    runtime.session_store.append_event("ops:errors", "runtime_error", {"error": "x"})

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_myday",
                text="/myday",
            )
        )
    )
    assert "MyDay Brief" in reply.text
    assert "Open loops:" in reply.text
    assert "Approvals:" in reply.text
    assert req_id in reply.text
    assert "Integrations:" in reply.text
    assert "Gateway errors (24h):" in reply.text
    assert "Do next:" in reply.text
    assert reply.approval_request_id is None


def test_ops_alias_returns_myday_brief(test_env):
    register_provider("local", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-ops-alias.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-ops-alias"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_ops_alias",
                text="/ops",
            )
        )
    )
    assert "MyDay Brief" in reply.text
    assert reply.approval_request_id is None


def test_codex_bridge_creates_approval_request(test_env):
    register_provider("local", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-codex-approval.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-codex-approval"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_codex_approval",
                text="/codex list open loops in this repo",
            )
        )
    )
    assert reply.approval_request_id is not None
    assert "approval required" in reply.text.lower()
    request = runtime.policy.get_request(reply.approval_request_id or "")
    assert request is not None
    assert request.get("tool_name") == "codex_bridge"
    payload_data = request.get("payload", {})
    assert payload_data.get("display", "") == "/codex <instruction>"
    assert int(payload_data.get("prompt_event_id") or 0) > 0


def test_codex_bridge_runs_after_approval(test_env):
    register_provider("local", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-codex-run.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-codex-run"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    first = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_codex_run",
                text="/codex summarize changed files",
            )
        )
    )
    assert first.approval_request_id is not None
    req_id = first.approval_request_id or ""

    calls: list[dict[str, str]] = []

    async def _fake_run_codex_exec(*, prompt: str, argv: list[str], cwd: str, output_path: Path):
        calls.append(
            {"prompt": prompt, "cwd": cwd, "argv0": argv[0], "output_path": str(output_path)}
        )
        return True, "codex bridge ok"

    runtime._run_codex_exec = _fake_run_codex_exec  # type: ignore[method-assign]

    approved = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_codex_run",
                text=f"/approve {req_id}",
            )
        )
    )
    assert approved.text == "codex bridge ok"
    assert approved.approval_request_id == req_id
    assert calls and calls[0]["prompt"] == "summarize changed files"

    second = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_codex_run",
                text="/codex summarize changed files",
            )
        )
    )
    assert second.approval_request_id is not None
    assert "approval required" in second.text.lower()
    assert second.approval_request_id != req_id


def test_telegram_allowlist_blocks_unauthorized_peer(test_env):
    register_provider("local", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-telegram-allowlist.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-telegram-allowlist"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {"enabled": True, "host": "127.0.0.1", "port": 8787},
            "telegram": {
                "enabled": True,
                "token": "dummy-token",
                "allowed_peer_ids": ["peer_allowed"],
            },
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    blocked = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_blocked",
                text="/codex test",
            )
        )
    )
    assert blocked.text == "Unauthorized channel identity."
    assert blocked.approval_request_id is None

    allowed = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_allowed",
                text="/codex test",
            )
        )
    )
    assert allowed.approval_request_id is not None
    assert "approval required" in allowed.text.lower()


def test_telegram_codex_disabled_returns_block_message(test_env):
    register_provider("local", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-telegram-codex-disabled.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-telegram-codex-disabled"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {"enabled": True, "host": "127.0.0.1", "port": 8787},
            "telegram": {
                "enabled": True,
                "token": "dummy-token",
                "allowed_peer_ids": ["peer_allowed"],
                "codex_enabled": False,
            },
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    blocked = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_allowed",
                text="/codex test",
            )
        )
    )
    assert blocked.text == "Codex bridge is disabled for Telegram."
    assert blocked.approval_request_id is None

    normal = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_allowed",
                text="hello",
            )
        )
    )
    assert normal.text == "stub-response"


def test_approval_not_found_uses_resolved_person_scope_session_id(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-approval-not-found.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-approval-not-found"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    reply = asyncio.run(
        runtime.resolve_approval_request(
            request_id="missing_request",
            approve=True,
            channel="http",
            peer_id="peer/with spaces",
        )
    )
    assert "not found" in reply.text.lower()
    assert reply.session_id.startswith("main:p:person_")
    assert "/" not in reply.session_id
    assert " " not in reply.session_id
    snapshot = asyncio.run(runtime.metrics_snapshot())
    assert int(snapshot.get("approval_rejects_total") or 0) >= 1


def test_gateway_realtime_runner_failure_returns_fallback_and_runtime_error_event(test_env):
    register_provider("runtime_fail", lambda model: _FailProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-runtime-fail.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-runtime-fail"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "runtime_fail",
                "model": "fail-stub",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_runtime_fail",
                text="trigger failure",
            )
        )
    )
    assert "internal runtime error" in reply.text.lower()

    events = runtime.session_store.list_events(reply.session_id, after_event_id=0, limit=200)
    runtime_errors = [e for e in events if e.type == "runtime_error"]
    assert runtime_errors
    assert "provider boom" in str(runtime_errors[-1].payload.get("error") or "").lower()

    snapshot = asyncio.run(runtime.metrics_snapshot())
    assert int(snapshot.get("messages_errors_total") or 0) >= 1


def test_http_chat_returns_runtime_error_fallback_instead_of_500(test_env):
    register_provider("http_runtime_fail", lambda model: _FailProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-http-runtime-fail.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-runtime-fail"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "http_runtime_fail",
                "model": "fail-stub",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    adapter = HTTPChannelAdapter(host="127.0.0.1", port=0, runtime=runtime)

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        chat = client.post(
            "/chat", json={"channel_peer_id": "peer_http_runtime_fail", "message": "hello"}
        )
        assert chat.status_code == 200
        body = chat.json()
        assert "internal runtime error" in str(body.get("reply") or "").lower()

        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert "sb_gateway_messages_errors_total" in metrics.text


def test_gateway_runtime_error_event_redacts_secrets(test_env):
    register_provider("runtime_secret_fail", lambda model: _SecretFailProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-runtime-secret-fail.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-runtime-secret-fail"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "runtime_secret_fail",
                "model": "secret-fail-stub",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_runtime_secret_fail",
                text="trigger failure",
            )
        )
    )
    events = runtime.session_store.list_events(reply.session_id, after_event_id=0, limit=200)
    runtime_errors = [e for e in events if e.type == "runtime_error"]
    assert runtime_errors
    error_text = str(runtime_errors[-1].payload.get("error") or "")
    assert "[REDACTED]" in error_text
    assert "sk-ABCDEF1234567890ZZZZ" not in error_text
    assert "user@example.com" not in error_text


def test_gateway_missing_runner_returns_fallback_and_logs_runtime_error(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-missing-runner.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-missing-runner"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": [],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    runtime.runners.pop("main", None)

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_missing_runner",
                text="hello",
            )
        )
    )
    assert "internal runtime error" in reply.text.lower()

    events = runtime.session_store.list_events(reply.session_id, after_event_id=0, limit=100)
    runtime_errors = [event for event in events if event.type == "runtime_error"]
    assert runtime_errors
    assert "runner is not configured" in str(runtime_errors[-1].payload.get("error") or "").lower()


def test_tool_registry_blocks_workspace_prefix_escape(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path)
    workspace = Path(temp_dir) / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    outside = Path(temp_dir) / "workspace-other"
    outside.mkdir(parents=True, exist_ok=True)
    secret = outside / "secret.txt"
    secret.write_text("secret", encoding="utf-8")

    registry = ToolRegistry(
        workspace_root=workspace, permission_policy=policy, tools_allowlist=["read_file"]
    )
    result = asyncio.run(
        registry.execute(
            "read_file",
            {"path": str(secret)},
            ToolContext(session_id="sess_path", agent_id="main", person_id="person_1"),
        )
    )

    assert result.status == "error"
    assert "Path escapes workspace" in str(result.output.get("error"))


def test_permission_policy_person_scope_isolated(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path)
    registry = ToolRegistry(workspace_root=Path(temp_dir), permission_policy=policy)

    async def _run() -> None:
        ctx_a = ToolContext(session_id="sess_perm_person", agent_id="main", person_id="person_a")
        first = await registry.execute("run_command", {"command": "uname -s"}, ctx_a)
        assert first.status == "needs_approval"
        assert first.request_id

        ok, _ = policy.resolve_approval(first.request_id, approve=True, scope="person")
        assert ok is True

        allowed = await registry.execute("run_command", {"command": "uname -s"}, ctx_a)
        assert allowed.status != "needs_approval"

        ctx_b = ToolContext(session_id="sess_perm_person", agent_id="main", person_id="person_b")
        second = await registry.execute("run_command", {"command": "uname -s"}, ctx_b)
        assert second.status == "needs_approval"

    asyncio.run(_run())

    with _runtime_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT decision, scope, scope_id
            FROM approvals
            WHERE command_pattern LIKE 'cmdsha:%'
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """
        ).fetchone()
    assert row is not None
    assert str(row[0]).lower() == "allow"
    assert str(row[1]).lower() == "person"
    assert str(row[2]) == "person_a"


def test_permission_policy_approval_is_bound_to_exact_command(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    policy = PermissionPolicy(db_path)
    registry = ToolRegistry(workspace_root=Path(temp_dir), permission_policy=policy)

    async def _run() -> None:
        ctx = ToolContext(session_id="sess_perm_exact", agent_id="main", person_id="person_exact")

        first = await registry.execute("run_command", {"command": "uname -s"}, ctx)
        assert first.status == "needs_approval"
        assert first.request_id

        ok, _ = policy.resolve_approval(first.request_id, approve=True, scope="person")
        assert ok is True

        allowed = await registry.execute("run_command", {"command": "uname -s"}, ctx)
        assert allowed.status != "needs_approval"

        different = await registry.execute("run_command", {"command": "uname -a"}, ctx)
        assert different.status == "needs_approval"

    asyncio.run(_run())


def test_gateway_rejects_cross_identity_approval(test_env):
    register_provider("approval_owner_test", lambda model: _ApprovalToolProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-approval-owner.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-approval-owner"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "researcher").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    (agents_root / "researcher" / "SOUL.md").write_text("research soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "approval_owner_test",
                "model": "approval-stub",
                "tools_allowlist": ["run_command"],
                "routing_prefixes": [],
            },
            {
                "id": "researcher",
                "name": "Researcher",
                "soul_path": str(agents_root / "researcher" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
                "routing_prefixes": ["/research"],
            },
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    first = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_owner_a",
                text="Run uname -s",
            )
        )
    )
    assert first.approval_request_id
    req_id = first.approval_request_id
    assert req_id is not None

    wrong = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_owner_b",
                text=f"/approve {req_id}",
            )
        )
    )
    assert "different identity" in wrong.text.lower()

    request = runtime.policy.get_request(req_id)
    assert request is not None
    assert request["status"] == "pending"
    events = runtime.session_store.list_events(
        str(request["session_id"]), after_event_id=0, limit=200
    )
    deny_events = [
        e
        for e in events
        if e.type == "approval_deny" and str(e.payload.get("request_id") or "") == req_id
    ]
    assert deny_events
    assert str(deny_events[-1].payload.get("reason") or "") == "identity_mismatch"
    snapshot = asyncio.run(runtime.metrics_snapshot())
    assert int(snapshot.get("approval_rejects_total") or 0) >= 1

    ok = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_owner_a",
                text=f"/approve {req_id}",
            )
        )
    )
    assert "approved" in ok.text.lower()

    request = runtime.policy.get_request(req_id)
    assert request is not None
    assert request["status"] == "approved"


def test_http_adapter_token_auth_blocks_unauthorized_requests(test_env):
    pytest.importorskip("fastapi")
    config_path = Path(test_env["temp_dir"]) / "gateway-http-token.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-token"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "approval_mode": "read_only",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "secret-token",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    http_cfg = runtime.config.channels.http
    adapter = HTTPChannelAdapter(
        host="127.0.0.1",
        port=0,
        runtime=runtime,
        auth_mode=http_cfg.auth_mode,
        auth_token=http_cfg.auth_token,
    )

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        blocked = client.post("/chat", json={"channel_peer_id": "peer_token_1", "message": "hello"})
        assert blocked.status_code == 401

        verbose_health_blocked = client.get("/health?verbose=true")
        assert verbose_health_blocked.status_code == 401

        allowed = client.post(
            "/chat",
            headers={"Authorization": "Bearer secret-token"},
            json={"channel_peer_id": "peer_token_1", "message": "hello"},
        )
        assert allowed.status_code == 200

        verbose_health_allowed = client.get(
            "/health?verbose=true", headers={"Authorization": "Bearer secret-token"}
        )
        assert verbose_health_allowed.status_code == 200
        assert verbose_health_allowed.json().get("status") == "ok"


def test_http_adapter_chat_rate_limit_returns_429(test_env):
    pytest.importorskip("fastapi")
    config_path = Path(test_env["temp_dir"]) / "gateway-http-rate-limit-chat.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-rate-limit-chat"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "none",
                "rate_limit_per_minute": 2,
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    http_cfg = runtime.config.channels.http
    adapter = HTTPChannelAdapter(
        host="127.0.0.1",
        port=0,
        runtime=runtime,
        rate_limit_per_minute=http_cfg.rate_limit_per_minute,
    )

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        assert (
            client.post(
                "/chat", json={"channel_peer_id": "peer_rate_1", "message": "one"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/chat", json={"channel_peer_id": "peer_rate_1", "message": "two"}
            ).status_code
            == 200
        )
        limited = client.post("/chat", json={"channel_peer_id": "peer_rate_1", "message": "three"})
        assert limited.status_code == 429


def test_http_adapter_verbose_health_rate_limit_returns_429(test_env):
    pytest.importorskip("fastapi")
    config_path = Path(test_env["temp_dir"]) / "gateway-http-rate-limit-health.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-rate-limit-health"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "health-token",
                "rate_limit_per_minute": 1,
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    http_cfg = runtime.config.channels.http
    adapter = HTTPChannelAdapter(
        host="127.0.0.1",
        port=0,
        runtime=runtime,
        auth_mode=http_cfg.auth_mode,
        auth_token=http_cfg.auth_token,
        rate_limit_per_minute=http_cfg.rate_limit_per_minute,
    )
    runtime.adapters["http"] = adapter

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        headers = {"Authorization": "Bearer health-token"}
        assert client.get("/health?verbose=true", headers=headers).status_code == 200
        limited = client.get("/health?verbose=true", headers=headers)
        assert limited.status_code == 429


def test_http_adapter_trusted_proxy_auth_enforces_user_allowlist(test_env):
    pytest.importorskip("fastapi")
    config_path = Path(test_env["temp_dir"]) / "gateway-http-proxy.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-proxy"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "trusted_proxy",
                "trusted_proxies": ["testclient"],
                "trusted_proxy_user_header": "x-forwarded-user",
                "trusted_proxy_required_headers": ["x-forwarded-proto"],
                "trusted_proxy_allow_users": ["allowed@example.com"],
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    http_cfg = runtime.config.channels.http
    adapter = HTTPChannelAdapter(
        host="127.0.0.1",
        port=0,
        runtime=runtime,
        auth_mode=http_cfg.auth_mode,
        trusted_proxies=tuple(http_cfg.trusted_proxies),
        trusted_proxy_user_header=http_cfg.trusted_proxy_user_header,
        trusted_proxy_required_headers=tuple(http_cfg.trusted_proxy_required_headers),
        trusted_proxy_allow_users=tuple(http_cfg.trusted_proxy_allow_users),
    )

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        missing = client.post(
            "/chat",
            headers={"x-forwarded-user": "allowed@example.com"},
            json={"channel_peer_id": "peer_proxy_1", "message": "hello"},
        )
        assert missing.status_code == 401

        denied = client.post(
            "/chat",
            headers={
                "x-forwarded-user": "blocked@example.com",
                "x-forwarded-proto": "https",
            },
            json={"channel_peer_id": "peer_proxy_1", "message": "hello"},
        )
        assert denied.status_code == 403

        allowed = client.post(
            "/chat",
            headers={
                "x-forwarded-user": "allowed@example.com",
                "x-forwarded-proto": "https",
            },
            json={"channel_peer_id": "peer_proxy_1", "message": "hello"},
        )
        assert allowed.status_code == 200


def test_http_health_verbose_includes_runtime_metrics(test_env):
    pytest.importorskip("fastapi")
    config_path = Path(test_env["temp_dir"]) / "gateway-http-health.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-health"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "approval_mode": "read_only",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    adapter = HTTPChannelAdapter(host="127.0.0.1", port=0, runtime=runtime)
    runtime.adapters["http"] = adapter

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        base = client.get("/health")
        assert base.status_code == 200
        assert base.json().get("status") == "ok"
        assert set(base.json().keys()) == {"status"}

        verbose = client.get("/health?verbose=true")
        assert verbose.status_code == 200
        body = verbose.json()
        assert body.get("status") == "ok"
        assert "runner_count" in body
        assert "inflight_idempotency" in body
        assert "outbound_queue" in body
        assert "inbound_dedupe" in body
        assert "approval_requests" in body
        assert "write_queue" in body
        execution_mode = body.get("execution_mode")
        assert isinstance(execution_mode, dict)
        assert execution_mode.get("approval_mode") == "read_only"
        assert execution_mode.get("permission_mode") == "plan"
        assert execution_mode.get("source") == "approval_mode"
        assert execution_mode.get("bypass_enabled") is False
        assert "http" in body.get("adapters", [])


def test_http_metrics_endpoint_exposes_prometheus_payload(test_env):
    pytest.importorskip("fastapi")
    config_path = Path(test_env["temp_dir"]) / "gateway-http-metrics.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-metrics"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "metrics-token",
                "rate_limit_per_minute": 20,
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    http_cfg = runtime.config.channels.http
    adapter = HTTPChannelAdapter(
        host="127.0.0.1",
        port=0,
        runtime=runtime,
        auth_mode=http_cfg.auth_mode,
        auth_token=http_cfg.auth_token,
        rate_limit_per_minute=http_cfg.rate_limit_per_minute,
    )
    runtime.adapters["http"] = adapter

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        unauthorized = client.get("/metrics")
        assert unauthorized.status_code == 401

        headers = {"Authorization": "Bearer metrics-token"}
        chat = client.post(
            "/chat",
            headers=headers,
            json={"channel_peer_id": "peer_metrics_1", "message": "hello metrics"},
        )
        assert chat.status_code == 200

        metrics = client.get("/metrics", headers=headers)
        assert metrics.status_code == 200
        assert "text/plain" in metrics.headers.get("content-type", "")
        body = metrics.text
        assert "sb_gateway_messages_total" in body
        assert "sb_gateway_runner_count" in body
        assert "sb_gateway_inflight_idempotency" in body
        assert "sb_gateway_approval_pending" in body
        assert "sb_gateway_approval_pending_stale_24h" in body
        assert "sb_gateway_outbound_pending" in body
        assert "sb_gateway_write_queue_depth" in body
        assert "sb_gateway_outbound_oldest_pending_age_s" in body
        assert "sb_gateway_execution_mode_approval_read_only 0" in body
        assert "sb_gateway_execution_mode_approval_safe 1" in body
        assert "sb_gateway_execution_mode_approval_full 0" in body
        assert "sb_gateway_execution_mode_permission_plan 0" in body
        assert "sb_gateway_execution_mode_permission_ask 1" in body
        assert "sb_gateway_execution_mode_bypass_enabled 0" in body


def test_http_metrics_endpoint_respects_rate_limit(test_env):
    pytest.importorskip("fastapi")
    config_path = Path(test_env["temp_dir"]) / "gateway-http-metrics-rate-limit.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-metrics-rate-limit"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "token",
                "auth_token": "metrics-limit-token",
                "rate_limit_per_minute": 1,
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    http_cfg = runtime.config.channels.http
    adapter = HTTPChannelAdapter(
        host="127.0.0.1",
        port=0,
        runtime=runtime,
        auth_mode=http_cfg.auth_mode,
        auth_token=http_cfg.auth_token,
        rate_limit_per_minute=http_cfg.rate_limit_per_minute,
    )

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        headers = {"Authorization": "Bearer metrics-limit-token"}
        assert client.get("/metrics", headers=headers).status_code == 200
        limited = client.get("/metrics", headers=headers)
        assert limited.status_code == 429


def test_http_adapter_replays_idempotent_request_without_duplicate_events(test_env):
    pytest.importorskip("fastapi")
    from brain.providers import LocalEchoProvider

    register_provider(
        "local_echo_idem", lambda model: LocalEchoProvider(model=model or "local-echo")
    )
    config_path = Path(test_env["temp_dir"]) / "gateway-http-idempotency.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-idempotency"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local_echo_idem",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    adapter = HTTPChannelAdapter(host="127.0.0.1", port=0, runtime=runtime)

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        first = client.post(
            "/chat",
            json={
                "channel_peer_id": "peer_idem_1",
                "message": "hello idem",
                "idempotency_key": "idem-key-1",
            },
        )
        assert first.status_code == 200
        first_body = first.json()
        assert first_body["degraded"] is True
        assert first_body["degradation_reason"] == "local_echo_provider"

        second = client.post(
            "/chat",
            json={
                "channel_peer_id": "peer_idem_1",
                "message": "hello idem",
                "idempotency_key": "idem-key-1",
            },
        )
        assert second.status_code == 200
        second_body = second.json()

    assert second_body["reply"] == first_body["reply"]
    assert second_body["session_id"] == first_body["session_id"]
    assert second_body["degraded"] is True
    assert second_body["degradation_reason"] == "local_echo_provider"
    events = runtime.session_store.list_events(
        first_body["session_id"], after_event_id=0, limit=200
    )
    user_events = [event for event in events if event.type == "user_message"]
    assert len(user_events) == 1


def test_http_adapter_rejects_idempotency_key_reuse_for_different_payload(test_env):
    pytest.importorskip("fastapi")
    config_path = Path(test_env["temp_dir"]) / "gateway-http-idempotency-conflict.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-http-idempotency-conflict"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    adapter = HTTPChannelAdapter(host="127.0.0.1", port=0, runtime=runtime)

    from fastapi.testclient import TestClient

    with TestClient(adapter.app) as client:
        first = client.post(
            "/chat",
            json={
                "channel_peer_id": "peer_idem_conflict",
                "message": "first payload",
                "idempotency_key": "idem-conflict-1",
            },
        )
        assert first.status_code == 200

        second = client.post(
            "/chat",
            json={
                "channel_peer_id": "peer_idem_conflict",
                "message": "different payload",
                "idempotency_key": "idem-conflict-1",
            },
        )
        assert second.status_code == 409
        assert "different request" in str(second.json().get("detail", "")).lower()

    snapshot = asyncio.run(runtime.metrics_snapshot())
    assert int(snapshot.get("idempotency_conflicts_total") or 0) >= 1


def test_runtime_idempotency_serializes_concurrent_duplicate_messages(test_env):
    register_provider("slow_idem", lambda model: _SlowProvider())
    _SlowProvider.calls = 0

    config_path = Path(test_env["temp_dir"]) / "gateway-idem-concurrent.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-idem-concurrent"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "slow_idem",
                "model": "slow-stub",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    async def _run():
        env1 = MessageEnvelope.create(
            channel="http",
            peer_id="peer_concurrent_idem",
            text="hello concurrent",
            metadata={"idempotency_key": "idem-concurrent-1"},
        )
        env2 = MessageEnvelope.create(
            channel="http",
            peer_id="peer_concurrent_idem",
            text="hello concurrent",
            metadata={"idempotency_key": "idem-concurrent-1"},
        )
        return await asyncio.gather(runtime.handle_message(env1), runtime.handle_message(env2))

    first, second = asyncio.run(_run())
    assert first.text == second.text == "slow-response"
    assert _SlowProvider.calls == 1
    events = runtime.session_store.list_events(first.session_id, after_event_id=0, limit=100)
    assert len([event for event in events if event.type == "user_message"]) == 1
    assert len([event for event in events if event.type == "assistant_text"]) == 1


def test_runtime_idempotency_cache_survives_runtime_restart(test_env):
    register_provider("slow_idem_restart", lambda model: _SlowProvider())
    _SlowProvider.calls = 0

    config_path = Path(test_env["temp_dir"]) / "gateway-idem-restart.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-idem-restart"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "slow_idem_restart",
                "model": "slow-stub",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    runtime_one = GatewayRuntime(config_path=config_path)
    first = asyncio.run(
        runtime_one.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_restart_idem",
                text="hello restart",
                metadata={"idempotency_key": "idem-restart-1"},
            )
        )
    )

    runtime_two = GatewayRuntime(config_path=config_path)
    second = asyncio.run(
        runtime_two.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_restart_idem",
                text="hello restart",
                metadata={"idempotency_key": "idem-restart-1"},
            )
        )
    )
    assert first.text == second.text == "slow-response"
    assert _SlowProvider.calls == 1
    events = runtime_two.session_store.list_events(first.session_id, after_event_id=0, limit=100)
    assert len([event for event in events if event.type == "user_message"]) == 1


def test_compaction_preserves_prior_summary_across_turns(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    event_log = _event_log(db_path)
    store = SessionStore(event_log)
    session_id = "sess_compact_chain"
    store.create(session_id=session_id, provider="local", model="echo", web_mode="off")

    for idx in range(8):
        store.append_event(session_id, "user_message", {"text": f"alpha-{idx} " + ("x" * 500)})
        store.append_event(session_id, "assistant_text", {"text": f"a-{idx}"})

    constitution = Path(temp_dir) / "CONSTITUTION.md"
    soul = Path(temp_dir) / "SOUL.md"
    constitution.write_text("constitution", encoding="utf-8")
    soul.write_text("soul", encoding="utf-8")

    runner = AgentRunner(
        agent_id="main",
        provider=_StubProvider(),
        session_store=store,
        tools=ToolRegistry(
            workspace_root=Path(temp_dir),
            permission_policy=PermissionPolicy(db_path),
            tools_allowlist=["read_file"],
        ),
        prompt_composer=PromptComposer(constitution_path=constitution, soul_path=soul),
        runtime_memory=_NoopMemory(),
        config=AgentRuntimeConfig(max_steps=2, token_limit=220, preserve_recent_events=2),
    )
    asyncio.run(
        runner.run_turn(
            text="first compaction",
            context=AgentRuntimeContext(
                agent_id="main",
                session_id=session_id,
                channel="http",
                peer_id="person_1",
            ),
        )
    )
    first_summary_events = [
        e
        for e in store.list_events(session_id, after_event_id=0, limit=500)
        if e.type == "system_summary"
    ]
    assert first_summary_events
    first_summary = str(first_summary_events[-1].payload.get("summary_text") or "")
    assert "alpha-" in first_summary

    for idx in range(8):
        store.append_event(session_id, "user_message", {"text": f"beta-{idx} " + ("y" * 500)})
        store.append_event(session_id, "assistant_text", {"text": f"b-{idx}"})

    asyncio.run(
        runner.run_turn(
            text="second compaction",
            context=AgentRuntimeContext(
                agent_id="main",
                session_id=session_id,
                channel="http",
                peer_id="person_1",
            ),
        )
    )

    summaries = [
        e
        for e in store.list_events(session_id, after_event_id=0, limit=1000)
        if e.type == "system_summary"
    ]
    assert len(summaries) >= 2
    latest_summary = str(summaries[-1].payload.get("summary_text") or "")
    assert "alpha-" in latest_summary
    assert "beta-" in latest_summary


def test_load_gateway_config_resolves_relative_paths(temp_dir):
    cfg_dir = Path(temp_dir) / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "workspace").mkdir(parents=True, exist_ok=True)
    (cfg_dir / "agents" / "main").mkdir(parents=True, exist_ok=True)
    (cfg_dir / "agents" / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    (cfg_dir / "agents" / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")

    config_path = cfg_dir / "gateway.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "workspace_root": "./workspace",
                "agents": [
                    {
                        "id": "main",
                        "name": "Main",
                        "soul_path": "agents/main/SOUL.md",
                        "constitution_path": "agents/CONSTITUTION.md",
                        "provider": "local",
                        "model": "local-echo",
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    config = load_gateway_config(config_path)
    assert config.workspace_root == (cfg_dir / "workspace").resolve()
    assert config.agents[0].soul_path == (cfg_dir / "agents" / "main" / "SOUL.md").resolve()
    assert config.agents[0].constitution_path == (cfg_dir / "agents" / "CONSTITUTION.md").resolve()
    assert config.resolved_execution_mode().approval_mode.value == "safe"


def test_load_gateway_config_resolves_legacy_permission_mode(temp_dir):
    cfg_dir = Path(temp_dir) / "cfg-mode"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "workspace").mkdir(parents=True, exist_ok=True)
    (cfg_dir / "agents" / "main").mkdir(parents=True, exist_ok=True)
    (cfg_dir / "agents" / "main" / "SOUL.md").write_text("soul", encoding="utf-8")
    (cfg_dir / "agents" / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")

    config_path = cfg_dir / "gateway.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "workspace_root": "./workspace",
                "permission_mode": "plan",
                "agents": [
                    {
                        "id": "main",
                        "name": "Main",
                        "soul_path": "agents/main/SOUL.md",
                        "constitution_path": "agents/CONSTITUTION.md",
                        "provider": "local",
                        "model": "local-echo",
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    config = load_gateway_config(config_path)
    resolved = config.resolved_execution_mode()
    assert resolved.permission_mode.value == "plan"
    assert resolved.approval_mode.value == "read_only"


def test_gateway_runtime_applies_configured_approval_mode(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-approval-mode.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-approval-mode"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "approval_mode": "read_only",
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    assert runtime.execution_mode.approval_mode.value == "read_only"
    assert runtime.policy.approval_mode.value == "read_only"


def test_gateway_runtime_prompt_uses_workspace_instruction_layers(test_env):
    workspace = Path(test_env["temp_dir"]) / "workspace-instructions"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / ".git").mkdir(parents=True, exist_ok=True)
    (workspace / "AGENTS.md").write_text("workspace gateway instructions", encoding="utf-8")

    config_path = Path(test_env["temp_dir"]) / "gateway-workspace-instructions.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-workspace-instructions"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(workspace),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    runtime = GatewayRuntime(config_path=config_path)
    rendered = runtime.runners["main"].prompt_composer.compose(PromptContext())
    assert "workspace gateway instructions" in rendered


def test_gateway_startup_validation_rejects_non_loopback_without_auth(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-startup-auth-none.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-startup-auth-none"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {"enabled": True, "host": "0.0.0.0", "port": 8787, "auth_mode": "none"}
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    with pytest.raises(RuntimeError, match="auth_mode=none"):
        runtime.validate_startup_config()


def test_gateway_startup_validation_rejects_token_mode_without_token(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-startup-token-missing.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-startup-token-missing"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {"enabled": True, "host": "127.0.0.1", "port": 8787, "auth_mode": "token"}
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    with pytest.raises(RuntimeError, match="requires auth_token"):
        runtime.validate_startup_config()


def test_gateway_startup_validation_rejects_trusted_proxy_without_proxies(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-startup-trusted-proxy-missing.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-startup-trusted-proxy-missing"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8787,
                "auth_mode": "trusted_proxy",
            }
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    with pytest.raises(RuntimeError, match="trusted_proxies"):
        runtime.validate_startup_config()


def test_gateway_startup_validation_allows_loopback_without_auth(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-startup-loopback.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-startup-loopback"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {
            "http": {"enabled": True, "host": "127.0.0.1", "port": 8787, "auth_mode": "none"}
        },
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)
    runtime.validate_startup_config()


def test_session_scope_per_channel_peer_splits_by_channel(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-scope-channel.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-scope-channel"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_channel_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    first = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_scope_same",
                text="hello",
                metadata={"person_id": "person_scope"},
            )
        )
    )
    second = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_scope_same",
                text="hello",
                metadata={"person_id": "person_scope"},
            )
        )
    )
    assert first.session_id != second.session_id
    assert ":cp:http:person_scope" in first.session_id
    assert ":cp:telegram:person_scope" in second.session_id


def test_session_scope_per_thread_splits_by_thread_id(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-scope-thread.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-scope-thread"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_thread",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    first = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_scope_thread",
                thread_id="thread_a",
                text="hello",
                metadata={"person_id": "person_scope"},
            )
        )
    )
    second = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_scope_thread",
                thread_id="thread_b",
                text="hello",
                metadata={"person_id": "person_scope"},
            )
        )
    )
    assert first.session_id != second.session_id
    assert ":th:http:thread_a:person_scope" in first.session_id
    assert ":th:http:thread_b:person_scope" in second.session_id


def test_session_scope_main_only_uses_single_shared_session(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-scope-main-only.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-scope-main-only"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "main_only",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    first = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_main_only_1",
                text="hello",
                metadata={"person_id": "person_main_1"},
            )
        )
    )
    second = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="telegram",
                peer_id="peer_main_only_2",
                text="hello",
                metadata={"person_id": "person_main_2"},
            )
        )
    )
    assert first.session_id == "main:main"
    assert second.session_id == "main:main"


def test_session_scope_sanitizes_untrusted_person_and_thread_components(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-scope-sanitize.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-scope-sanitize"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_thread",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": True, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    reply = asyncio.run(
        runtime.handle_message(
            MessageEnvelope.create(
                channel="http",
                peer_id="peer_scope_sanitize",
                thread_id="../weird thread::id",
                text="hello",
                metadata={"person_id": "person ../evil:abc"},
            )
        )
    )
    assert " " not in reply.session_id
    assert "/" not in reply.session_id
    assert ".." not in reply.session_id
    assert ":th:http:weird_thread_id:person_evil_abc" in reply.session_id


def test_heartbeat_isolated_session_and_delivery(test_env):
    register_provider("heartbeat_stub", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-heartbeat.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-heartbeat"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "session_scope": "per_peer",
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "heartbeat_stub",
                "model": "stub",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    sent: list[tuple[str, str]] = []

    class _CaptureAdapter:
        async def send(
            self, peer_id: str, text: str, thread_id: str | None = None, **kwargs
        ) -> None:
            _ = (thread_id, kwargs)
            sent.append((peer_id, text))

    runtime.adapters["http"] = _CaptureAdapter()
    heartbeat = HeartbeatConfig(
        id="hb_scope",
        schedule="interval:30",
        agent_id="main",
        prompt="heartbeat status",
        target_channels=["http"],
        target_peer_ids=["peer_heartbeat"],
        person_id="person_heartbeat",
        session_isolation=True,
    )
    asyncio.run(runtime.run_heartbeat(heartbeat))

    assert sent
    assert sent[0][0] == "peer_heartbeat"
    assert sent[0][1]

    events = runtime.session_store.list_events(
        "main:cron:hb_scope:person_heartbeat",
        after_event_id=0,
        limit=100,
    )
    assert any(e.type == "assistant_text" for e in events)
    assert any(e.type == "heartbeat_run" for e in events)
    assert any(e.type == "heartbeat_delivery" for e in events)
    delivery = next(e for e in events if e.type == "heartbeat_delivery")
    assert int(delivery.payload.get("attempted") or 0) == 1
    assert int(delivery.payload.get("delivered") or 0) == 1
    assert int(delivery.payload.get("failed") or 0) == 0


def test_heartbeat_skips_noise_only_runtime_fallback_delivery(test_env):
    register_provider("heartbeat_empty_stub", lambda model: _EmptyProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-heartbeat-empty.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-heartbeat-empty"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "heartbeat_empty_stub",
                "model": "empty-stub",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    sent: list[tuple[str, str]] = []

    class _CaptureAdapter:
        async def send(
            self, peer_id: str, text: str, thread_id: str | None = None, **kwargs
        ) -> None:
            _ = (thread_id, kwargs)
            sent.append((peer_id, text))

    runtime.adapters["http"] = _CaptureAdapter()
    heartbeat = HeartbeatConfig(
        id="hb_empty",
        schedule="interval:30",
        agent_id="main",
        prompt="heartbeat status",
        target_channels=["http"],
        target_peer_ids=["peer_heartbeat"],
        person_id="person_heartbeat",
        session_isolation=True,
    )
    asyncio.run(runtime.run_heartbeat(heartbeat))

    assert sent == []
    counts = runtime.outbound_queue.counts()
    assert int(counts.get("pending") or 0) == 0
    assert int(counts.get("delivered") or 0) == 0

    events = runtime.session_store.list_events(
        "main:cron:hb_empty:person_heartbeat",
        after_event_id=0,
        limit=100,
    )
    delivery = next(e for e in events if e.type == "heartbeat_delivery")
    assert int(delivery.payload.get("attempted") or 0) == 0
    assert int(delivery.payload.get("delivered") or 0) == 0
    assert int(delivery.payload.get("failed") or 0) == 0
    assert int(delivery.payload.get("skipped") or 0) == 1
    assert str(delivery.payload.get("skip_reason") or "") == "noise_only_response"


def test_heartbeat_skips_approval_required_reply_delivery(test_env):
    register_provider("heartbeat_approval_stub", lambda model: _ApprovalToolProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-heartbeat-approval.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-heartbeat-approval"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "heartbeat_approval_stub",
                "model": "approval-stub",
                "tools_allowlist": ["run_command"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    sent: list[tuple[str, str]] = []

    class _CaptureAdapter:
        async def send(
            self, peer_id: str, text: str, thread_id: str | None = None, **kwargs
        ) -> None:
            _ = (thread_id, kwargs)
            sent.append((peer_id, text))

    runtime.adapters["http"] = _CaptureAdapter()
    heartbeat = HeartbeatConfig(
        id="hb_approval",
        schedule="interval:30",
        agent_id="main",
        prompt="run uname -s",
        target_channels=["http"],
        target_peer_ids=["peer_heartbeat"],
        person_id="person_heartbeat",
        session_isolation=True,
    )
    asyncio.run(runtime.run_heartbeat(heartbeat))

    assert sent == []
    events = runtime.session_store.list_events(
        "main:cron:hb_approval:person_heartbeat",
        after_event_id=0,
        limit=200,
    )
    delivery = next(e for e in events if e.type == "heartbeat_delivery")
    assert int(delivery.payload.get("attempted") or 0) == 0
    assert int(delivery.payload.get("skipped") or 0) == 1
    assert str(delivery.payload.get("skip_reason") or "") == "approval_required_response"


def test_heartbeat_trigger_invalid_schedule_returns_none(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-invalid-schedule.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-invalid-schedule"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    assert runtime._heartbeat_trigger("interval:not-a-number") is None
    assert runtime._heartbeat_trigger("cron:not-a-cron") is None
    assert runtime._heartbeat_trigger("random:42") is None


def test_heartbeat_records_error_event_when_runner_fails(test_env):
    register_provider("heartbeat_fail", lambda model: _FailProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-heartbeat-fail.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-heartbeat-fail"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "heartbeat_fail",
                "model": "fail-stub",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    heartbeat = HeartbeatConfig(
        id="hb_fail",
        schedule="interval:30",
        agent_id="main",
        prompt="heartbeat fail",
        target_channels=[],
        target_peer_ids=[],
        person_id="person_fail",
        session_isolation=True,
    )
    asyncio.run(runtime.run_heartbeat(heartbeat))

    events = runtime.session_store.list_events(
        "main:cron:hb_fail:person_fail",
        after_event_id=0,
        limit=200,
    )
    error_events = [e for e in events if e.type == "heartbeat_error"]
    assert error_events
    assert "provider boom" in str(error_events[-1].payload.get("error", "")).lower()


def test_heartbeat_error_event_redacts_secrets(test_env):
    register_provider("heartbeat_secret_fail", lambda model: _SecretFailProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-heartbeat-secret-fail.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-heartbeat-secret-fail"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "heartbeat_secret_fail",
                "model": "secret-fail-stub",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    heartbeat = HeartbeatConfig(
        id="hb_secret_fail",
        schedule="interval:30",
        agent_id="main",
        prompt="heartbeat fail",
        target_channels=[],
        target_peer_ids=[],
        person_id="person_fail",
        session_isolation=True,
    )
    asyncio.run(runtime.run_heartbeat(heartbeat))

    events = runtime.session_store.list_events(
        "main:cron:hb_secret_fail:person_fail",
        after_event_id=0,
        limit=200,
    )
    error_events = [e for e in events if e.type == "heartbeat_error"]
    assert error_events
    error_text = str(error_events[-1].payload.get("error") or "")
    assert "[REDACTED]" in error_text
    assert "sk-ABCDEF1234567890ZZZZ" not in error_text
    assert "user@example.com" not in error_text


def test_heartbeat_delivery_failure_is_recorded(test_env):
    register_provider("heartbeat_delivery_stub", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-heartbeat-delivery.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-heartbeat-delivery"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "heartbeat_delivery_stub",
                "model": "stub",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    delivered: list[str] = []

    class _PartialAdapter:
        async def send(
            self, peer_id: str, text: str, thread_id: str | None = None, **kwargs
        ) -> None:
            _ = (text, thread_id, kwargs)
            if peer_id == "peer_bad":
                raise RuntimeError("send failed")
            delivered.append(peer_id)

    runtime.adapters["http"] = _PartialAdapter()
    heartbeat = HeartbeatConfig(
        id="hb_delivery",
        schedule="interval:30",
        agent_id="main",
        prompt="heartbeat delivery",
        target_channels=["http"],
        target_peer_ids=["peer_ok", "peer_bad"],
        person_id="person_delivery",
        session_isolation=True,
    )
    asyncio.run(runtime.run_heartbeat(heartbeat))

    assert "peer_ok" in delivered
    events = runtime.session_store.list_events(
        "main:cron:hb_delivery:person_delivery",
        after_event_id=0,
        limit=200,
    )
    delivery_events = [e for e in events if e.type == "heartbeat_delivery"]
    assert delivery_events
    payload = delivery_events[-1].payload
    assert int(payload.get("attempted") or 0) == 2
    assert int(payload.get("delivered") or 0) == 1
    assert int(payload.get("failed") or 0) == 1
    assert payload.get("errors")


def test_outbound_queue_recovers_failed_heartbeat_delivery(test_env):
    register_provider("heartbeat_recover_stub", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-heartbeat-recover.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-heartbeat-recover"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "heartbeat_recover_stub",
                "model": "stub",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    sent: list[str] = []

    class _FlakyAdapter:
        def __init__(self) -> None:
            self.calls = 0

        async def send(
            self, peer_id: str, text: str, thread_id: str | None = None, **kwargs
        ) -> None:
            _ = (text, thread_id, kwargs)
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("first send fails")
            sent.append(peer_id)

    adapter = _FlakyAdapter()
    runtime.adapters["http"] = adapter
    heartbeat = HeartbeatConfig(
        id="hb_recover",
        schedule="interval:30",
        agent_id="main",
        prompt="heartbeat recover",
        target_channels=["http"],
        target_peer_ids=["peer_recover"],
        person_id="person_recover",
        session_isolation=True,
    )
    asyncio.run(runtime.run_heartbeat(heartbeat))

    counts = runtime.outbound_queue.counts()
    assert int(counts.get("pending") or 0) >= 1

    with get_connection(_runtime_db_path(runtime.settings.paths.db_path)) as conn:
        conn.execute(
            "UPDATE gateway_outbound_queue SET next_attempt_at = 0 WHERE status = 'pending'"
        )

    recovered = asyncio.run(runtime.recover_pending_outbound_deliveries(limit=20))
    assert int(recovered.get("recovered") or 0) == 1
    assert sent == ["peer_recover"]

    counts = runtime.outbound_queue.counts()
    assert int(counts.get("delivered") or 0) >= 1


def test_outbound_queue_recovers_stale_sending_rows(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-outbound-stale-sending.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-outbound-stale-sending"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    queue_id = runtime.outbound_queue.enqueue(
        channel="http",
        peer_id="peer_stale",
        thread_id=None,
        text_payload="stale payload",
        session_id="main:cron:stale:person",
        agent_id="main",
        heartbeat_id="hb_stale",
        next_attempt_at=0.0,
    )
    attempts = runtime.outbound_queue.mark_attempt(queue_id)
    assert attempts == 1

    with get_connection(_runtime_db_path(runtime.settings.paths.db_path)) as conn:
        conn.execute(
            "UPDATE gateway_outbound_queue SET updated_at = '2000-01-01T00:00:00+00:00' WHERE queue_id = ?",  # noqa: E501
            (queue_id,),
        )

    recovered = runtime.outbound_queue.recover_stale_sending(stale_after_s=1)
    assert recovered == 1

    row = runtime.outbound_queue.get(queue_id)
    assert row is not None
    assert row.status == "pending"


def test_outbound_queue_requeue_failed_only_updates_failed_rows(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    queue = OutboundDeliveryQueue(db_path)

    failed_id = queue.enqueue(
        channel="http",
        peer_id="peer_failed",
        thread_id=None,
        text_payload="failed payload",
        session_id="main:cron:failed:person",
        agent_id="main",
        heartbeat_id="hb_failed",
        next_attempt_at=0.0,
    )
    queue.mark_attempt(failed_id)
    queue.mark_failed(failed_id, error="send failed")

    pending_id = queue.enqueue(
        channel="http",
        peer_id="peer_pending",
        thread_id=None,
        text_payload="pending payload",
        session_id="main:cron:pending:person",
        agent_id="main",
        heartbeat_id="hb_pending",
        next_attempt_at=0.0,
    )

    requeued = queue.requeue_failed(
        queue_ids=[failed_id, pending_id], reset_attempts=True, immediate=True
    )
    assert requeued == 1

    failed_row = queue.get(failed_id)
    assert failed_row is not None
    assert failed_row.status == "pending"
    assert failed_row.attempts == 0

    pending_row = queue.get(pending_id)
    assert pending_row is not None
    assert pending_row.status == "pending"
    assert pending_row.attempts == 0


def test_outbound_queue_purge_terminal_by_age(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    _init_db(db_path)
    queue = OutboundDeliveryQueue(db_path)

    delivered_old = queue.enqueue(
        channel="http",
        peer_id="peer_old",
        thread_id=None,
        text_payload="old delivered",
        session_id="main:cron:purge:person",
        agent_id="main",
        heartbeat_id="hb_purge",
        next_attempt_at=0.0,
    )
    queue.mark_delivered(delivered_old)

    with _runtime_connection(db_path) as conn:
        conn.execute(
            "UPDATE gateway_outbound_queue SET updated_at = '2000-01-01T00:00:00+00:00' WHERE queue_id = ?",  # noqa: E501
            (delivered_old,),
        )

    delivered_recent = queue.enqueue(
        channel="http",
        peer_id="peer_recent",
        thread_id=None,
        text_payload="recent delivered",
        session_id="main:cron:purge:person",
        agent_id="main",
        heartbeat_id="hb_purge",
        next_attempt_at=0.0,
    )
    queue.mark_delivered(delivered_recent)

    removed = queue.purge_terminal(status="delivered", older_than_s=60)
    assert removed == 1
    assert queue.get(delivered_old) is None
    recent_row = queue.get(delivered_recent)
    assert recent_row is not None
    assert recent_row.status == "delivered"


def test_outbound_queue_redacts_sensitive_error_text(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    run_migrations(db_path)
    queue = OutboundDeliveryQueue(db_path)

    queue_id = queue.enqueue(
        channel="http",
        peer_id="peer_error_redact",
        thread_id=None,
        text_payload="payload",
        session_id="main:cron:redact:person",
        agent_id="main",
        heartbeat_id="hb_redact",
        next_attempt_at=0.0,
    )
    queue.mark_failed(queue_id, error="send failed sk-ABCDEF1234567890ZZZZ user@example.com")
    row = queue.get(queue_id)
    assert row is not None
    assert row.status == "failed"
    assert "[REDACTED]" in str(row.last_error or "")
    assert "sk-ABCDEF1234567890ZZZZ" not in str(row.last_error or "")
    assert "user@example.com" not in str(row.last_error or "")

    queue.mark_retry(
        queue_id, attempts=1, error="retry failed sk-ABCDEF1234567890ZZZZ user@example.com"
    )
    row = queue.get(queue_id)
    assert row is not None
    assert row.status == "pending"
    assert "[REDACTED]" in str(row.last_error or "")
    assert "sk-ABCDEF1234567890ZZZZ" not in str(row.last_error or "")
    assert "user@example.com" not in str(row.last_error or "")


def test_heartbeat_missing_adapter_counts_attempts_as_failed(test_env):
    register_provider("heartbeat_missing_adapter_stub", lambda model: _StubProvider())
    config_path = Path(test_env["temp_dir"]) / "gateway-heartbeat-missing-adapter.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-heartbeat-missing-adapter"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "heartbeat_missing_adapter_stub",
                "model": "stub",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    heartbeat = HeartbeatConfig(
        id="hb_missing_adapter",
        schedule="interval:30",
        agent_id="main",
        prompt="heartbeat missing adapter",
        target_channels=["http"],
        target_peer_ids=["peer1", "peer2"],
        person_id="person_missing_adapter",
        session_isolation=True,
    )
    asyncio.run(runtime.run_heartbeat(heartbeat))

    events = runtime.session_store.list_events(
        "main:cron:hb_missing_adapter:person_missing_adapter",
        after_event_id=0,
        limit=200,
    )
    delivery_events = [e for e in events if e.type == "heartbeat_delivery"]
    assert delivery_events
    payload = delivery_events[-1].payload
    assert int(payload.get("attempted") or 0) == 2
    assert int(payload.get("delivered") or 0) == 0
    assert int(payload.get("failed") or 0) == 2
    assert any("adapter_unavailable:http" in str(err) for err in payload.get("errors", []))


def test_recover_pending_outbound_missing_adapter_requeues_claimed_delivery(test_env):
    config_path = Path(test_env["temp_dir"]) / "gateway-outbound-recover-missing-adapter.yaml"
    agents_root = Path(test_env["temp_dir"]) / "agents-outbound-recover-missing-adapter"
    (agents_root / "main").mkdir(parents=True, exist_ok=True)
    (agents_root / "CONSTITUTION.md").write_text("constitution", encoding="utf-8")
    (agents_root / "main" / "SOUL.md").write_text("main soul", encoding="utf-8")
    payload = {
        "workspace_root": str(Path(test_env["temp_dir"])),
        "channels": {"http": {"enabled": False, "host": "127.0.0.1", "port": 8787}},
        "agents": [
            {
                "id": "main",
                "name": "Main",
                "soul_path": str(agents_root / "main" / "SOUL.md"),
                "constitution_path": str(agents_root / "CONSTITUTION.md"),
                "provider": "local",
                "model": "local-echo",
                "tools_allowlist": ["read_file"],
            }
        ],
    }
    config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    runtime = GatewayRuntime(config_path=config_path)

    queue_id = runtime.outbound_queue.enqueue(
        channel="http",
        peer_id="peer_missing",
        thread_id=None,
        text_payload="test payload",
        session_id="main:cron:test:person",
        agent_id="main",
        heartbeat_id="hb_test",
        next_attempt_at=0.0,
    )
    recovered = asyncio.run(runtime.recover_pending_outbound_deliveries(limit=10))
    assert int(recovered.get("recovered") or 0) == 0
    assert int(recovered.get("skipped") or 0) == 1

    row = runtime.outbound_queue.get(queue_id)
    assert row is not None
    assert row.status == "pending"
    assert row.attempts >= 1
