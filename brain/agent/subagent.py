"""Sub-agent spawning and management for multi-agent capabilities."""

from __future__ import annotations

import inspect
import json
import re
import threading
import uuid
from concurrent.futures import CancelledError, Future, TimeoutError
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable

from brain.a2a import A2ABus
from brain.agent.delegation import (
    normalize_delegated_work_definition,
    render_child_delegation_context,
)
from brain.agent.lanes import LaneManager, LaneTask
from brain.agent.subagent_store import SubAgentStore
from brain.errors import SubAgentError
from brain.runtime.delegation_topology import (
    DelegationEdge,
    DelegationEnforcementMode,
    DelegationTopologyStore,
)


class SubAgentStatus(Enum):
    """Status of a sub-agent."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


RAW_OUTPUT_PREVIEW_CHARS = 4000
FINDING_SUMMARY_CHARS = 700
MAX_FINDINGS = 8
MAX_SOURCES = 20
_SOURCE_REF_RE = re.compile(
    r"(?P<path>(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.@+-]+(?:\.[A-Za-z0-9_.-]+)?)(?::(?P<line>\d+))?"
)
_VERIFICATION_STATUSES = {
    "verified",
    "partially_verified",
    "unverified",
    "failed",
    "unknown",
}


def _coerce_confidence(value: Any) -> float | None:
    if value is None:
        return None
    try:
        confidence = float(value)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    return max(0.0, min(1.0, confidence))


def _normalize_verification_status(value: Any) -> str:
    status = str(value or "").strip().lower().replace("-", "_")
    return status if status in _VERIFICATION_STATUSES else "unknown"


def _truncate_text(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 15)].rstrip() + " [truncated]"


def _source_from_value(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        path = (
            value.get("source_path")
            or value.get("path")
            or value.get("url")
            or value.get("uri")
            or value.get("ref")
            or value.get("reference")
        )
        if not path:
            return None
        source = {"source_path": str(path)}
        for key in ("line", "anchor", "title", "kind", "score"):
            if value.get(key) is not None:
                source[key] = value[key]
        return source
    if isinstance(value, str) and value.strip():
        return {"source_path": value.strip()}
    return None


def _dedupe_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    deduped: list[dict[str, Any]] = []
    for source in sources:
        path = str(source.get("source_path") or "").strip()
        if not path:
            continue
        anchor = str(source.get("anchor") or source.get("line") or "")
        key = (path, anchor)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(source)
        if len(deduped) >= MAX_SOURCES:
            break
    return deduped


def _extract_sources_from_text(text: str) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for match in _SOURCE_REF_RE.finditer(text):
        path = match.group("path")
        if not path:
            continue
        source: dict[str, Any] = {"source_path": path}
        line = match.group("line")
        if line:
            source["line"] = int(line)
        sources.append(source)
    return _dedupe_sources(sources)


def _structured_payload_from_text(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped or stripped[0] not in "[{":
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, list):
        return {"findings": parsed}
    return None


def _finding_from_value(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        summary = (
            value.get("summary")
            or value.get("finding")
            or value.get("text")
            or value.get("claim")
            or value.get("message")
        )
        if summary is None:
            return None
        finding: dict[str, Any] = {
            "summary": _truncate_text(summary, FINDING_SUMMARY_CHARS),
            "sources": _dedupe_sources(
                [
                    source
                    for source in (
                        _source_from_value(item)
                        for item in (
                            value.get("sources")
                            or value.get("evidence")
                            or value.get("citations")
                            or []
                        )
                    )
                    if source is not None
                ]
            ),
            "confidence": _coerce_confidence(value.get("confidence")),
            "verification_status": _normalize_verification_status(
                value.get("verification_status") or value.get("status")
            ),
        }
        return finding
    if isinstance(value, str) and value.strip():
        return {
            "summary": _truncate_text(value, FINDING_SUMMARY_CHARS),
            "sources": _extract_sources_from_text(value),
            "confidence": None,
            "verification_status": "unknown",
        }
    return None


def normalize_subagent_output(output: Any, *, error: str | None = None) -> dict[str, Any]:
    """Return a compact, structured envelope for sub-agent findings.

    The legacy text output remains available separately. This envelope gives
    orchestrators a consistent synthesis surface without requiring every caller
    or older sub-agent prompt to already emit structured JSON.
    """
    raw_text = "" if output is None else str(output)
    payload = _structured_payload_from_text(raw_text)
    findings: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    confidence: float | None = None
    verification_status = "failed" if error else "unknown"

    if payload is not None:
        raw_findings = payload.get("findings") or payload.get("compressed_findings") or []
        if isinstance(raw_findings, (str, dict)):
            raw_findings = [raw_findings]
        if isinstance(raw_findings, list):
            for item in raw_findings[:MAX_FINDINGS]:
                finding = _finding_from_value(item)
                if finding is not None:
                    findings.append(finding)
                    sources.extend(finding.get("sources") or [])
        raw_sources = (
            payload.get("sources") or payload.get("evidence") or payload.get("citations") or []
        )
        if isinstance(raw_sources, (str, dict)):
            raw_sources = [raw_sources]
        if isinstance(raw_sources, list):
            sources.extend(
                source for source in (_source_from_value(item) for item in raw_sources) if source
            )
        confidence = _coerce_confidence(payload.get("confidence"))
        verification_status = _normalize_verification_status(
            payload.get("verification_status") or payload.get("status") or verification_status
        )

    if not findings and raw_text.strip():
        findings.append(
            {
                "summary": _truncate_text(raw_text, FINDING_SUMMARY_CHARS),
                "sources": _extract_sources_from_text(raw_text),
                "confidence": None,
                "verification_status": verification_status,
            }
        )
        sources.extend(findings[0]["sources"])

    sources = _dedupe_sources(sources)
    if confidence is None:
        finding_confidences = [
            finding["confidence"]
            for finding in findings
            if isinstance(finding.get("confidence"), (int, float))
        ]
        if finding_confidences:
            confidence = round(sum(finding_confidences) / len(finding_confidences), 3)
    if verification_status == "unknown":
        finding_statuses = {
            finding.get("verification_status")
            for finding in findings
            if finding.get("verification_status") != "unknown"
        }
        if len(finding_statuses) == 1:
            verification_status = str(next(iter(finding_statuses)))
        elif finding_statuses:
            verification_status = "partially_verified"

    return {
        "schema_version": "subagent.result.v1",
        "findings": findings,
        "sources": sources,
        "confidence": confidence,
        "verification_status": verification_status,
        "raw_output_preview": _truncate_text(raw_text, RAW_OUTPUT_PREVIEW_CHARS),
        "raw_output_truncated": len(raw_text) > RAW_OUTPUT_PREVIEW_CHARS,
    }


@dataclass
class SubAgentConfig:
    """Configuration for spawning a sub-agent."""

    name: str
    task: str  # The task description/prompt
    agent_type: str = "default"  # Type of agent to spawn
    lane: str = "default"  # Execution lane
    timeout_s: int = 300
    max_steps: int = 6
    top_k: int = 5
    web_mode: str = "auto"
    think_level: str = "off"
    recursion_depth: int = 0
    max_recursion_depth: int = 2
    max_tool_calls: int = 6
    max_wall_time_sec: int = 300
    memory_write_scope: str = "none"
    allow_external_side_effects: bool = False
    parent_session_id: str | None = None
    parent_run_id: str | None = None
    delegation_pattern: str = "orchestrator_worker"
    ownership_scope: tuple[str, ...] = ()
    worktree_id: str = ""
    mailbox_id: str = ""
    cancel_token: str = ""
    synthesis_trace_id: str = ""
    work_definition: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)  # Additional context

    def to_summary_dict(self) -> dict[str, Any]:
        """Return compact operator-facing config metadata."""
        return {
            "name": self.name,
            "agent_type": self.agent_type,
            "lane": self.lane,
            "timeout_s": self.timeout_s,
            "max_steps": self.max_steps,
            "top_k": self.top_k,
            "web_mode": self.web_mode,
            "think_level": self.think_level,
            "recursion_depth": self.recursion_depth,
            "max_recursion_depth": self.max_recursion_depth,
            "max_tool_calls": self.max_tool_calls,
            "max_wall_time_sec": self.max_wall_time_sec,
            "memory_write_scope": self.memory_write_scope,
            "allow_external_side_effects": self.allow_external_side_effects,
            "parent_session_id": self.parent_session_id,
            "parent_run_id": self.parent_run_id,
            "delegation_pattern": self.delegation_pattern,
            "ownership_scope": list(self.ownership_scope),
            "worktree_id": self.worktree_id,
            "mailbox_id": self.mailbox_id,
            "cancel_token": self.cancel_token,
            "synthesis_trace_id": self.synthesis_trace_id,
            "work_definition": dict(self.work_definition),
        }


@dataclass
class SubAgentResult:
    """Result from a sub-agent execution."""

    agent_id: str
    status: SubAgentStatus
    output: str | None = None
    error: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    duration_ms: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    normalized_result: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.normalized_result:
            self.normalized_result = normalize_subagent_output(self.output, error=self.error)

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "status": self.status.value,
            "output": self.output,
            "error": self.error,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_ms": self.duration_ms,
            "tool_calls_count": len(self.tool_calls),
            "normalized_result": self.normalized_result,
        }


class SubAgentHandle:
    """
    Handle for tracking and interacting with a spawned sub-agent.
    """

    def __init__(
        self,
        agent_id: str,
        config: SubAgentConfig,
        lane_task: LaneTask | None = None,
        a2a_message_id: str | None = None,
    ):
        self.agent_id = agent_id
        self.config = config
        self._lane_task = lane_task
        self._a2a_message_id = a2a_message_id
        self._status = SubAgentStatus.PENDING
        self._result: SubAgentResult | None = None
        self._lock = threading.Lock()

    @property
    def status(self) -> SubAgentStatus:
        with self._lock:
            return self._status

    @property
    def is_done(self) -> bool:
        return self.status in {
            SubAgentStatus.COMPLETED,
            SubAgentStatus.FAILED,
            SubAgentStatus.CANCELLED,
        }

    def get_result(self, timeout: float | None = None) -> SubAgentResult:
        """Wait for and return the result."""
        lane_future = self._lane_task.future if self._lane_task else None
        if lane_future is not None and self._result is None:
            try:
                raw = lane_future.result(timeout=timeout)
                if isinstance(raw, SubAgentResult):
                    self.set_result(raw)
                else:
                    self.set_result(
                        SubAgentResult(
                            agent_id=self.agent_id,
                            status=SubAgentStatus.COMPLETED,
                            output=str(raw),
                        )
                    )
            except TimeoutError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                # Preserve existing status for polling callers.
                pass
            except CancelledError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                self.set_result(
                    SubAgentResult(
                        agent_id=self.agent_id,
                        status=SubAgentStatus.CANCELLED,
                        error="Sub-agent was cancelled",
                    )
                )
            except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                self.set_result(
                    SubAgentResult(
                        agent_id=self.agent_id,
                        status=SubAgentStatus.FAILED,
                        error=str(exc),
                    )
                )

        with self._lock:
            if self._result is None:
                self._result = SubAgentResult(
                    agent_id=self.agent_id,
                    status=self._status,
                    error="No result available",
                )
            return self._result

    def set_result(self, result: SubAgentResult) -> None:
        """Set the result (called by executor)."""
        with self._lock:
            self._result = result
            self._status = result.status

    def cancel(self) -> bool:
        """Attempt to cancel the sub-agent."""
        if self._lane_task and self._lane_task.future:
            cancelled = self._lane_task.future.cancel()
            if cancelled:
                with self._lock:
                    self._status = SubAgentStatus.CANCELLED
            return cancelled
        return False

    def snapshot(self) -> dict[str, Any]:
        """Return the current operator-facing state for this sub-agent."""
        result = self.get_result(timeout=0) if self.is_done else None
        payload = {
            "agent_id": self.agent_id,
            "status": self.status.value,
            "config": self.config.to_summary_dict(),
            "a2a_message_id": self._a2a_message_id,
            "parent_session_id": self.config.parent_session_id,
            "parent_run_id": self.config.parent_run_id,
            "task": self.config.task,
        }
        if result is not None:
            payload.update(
                {
                    "output": result.output,
                    "error": result.error,
                    "started_at": result.started_at,
                    "completed_at": result.completed_at,
                    "duration_ms": result.duration_ms,
                    "tool_calls_count": len(result.tool_calls),
                    "normalized_result": result.normalized_result,
                }
            )
        return payload


# Type for harness factory function
HarnessFactory = Callable[[SubAgentConfig], Any]


def _run_harness_turn(
    harness: Any,
    *,
    session_id: str,
    user_message: str,
    top_k: int,
    web_mode: str,
    skill_context: str,
) -> Any:
    """Call a harness turn, passing skill_context when the harness supports it."""

    run_turn = harness.run_turn
    kwargs: dict[str, Any] = {
        "session_id": session_id,
        "history": [],
        "user_message": user_message,
        "top_k": top_k,
        "web_mode": web_mode,
        "show_citations": False,
    }
    try:
        params = inspect.signature(run_turn).parameters
        supports_skill_context = "skill_context" in params or any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
        )
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        supports_skill_context = False
    if supports_skill_context:
        kwargs["skill_context"] = skill_context
    return run_turn(**kwargs)


class SubAgentRegistry:
    """
    Registry for spawning and tracking sub-agents.

    Manages sub-agent lifecycle across execution lanes.
    """

    def __init__(
        self,
        lane_manager: LaneManager | None = None,
        max_concurrent: int = 5,
        a2a_bus: A2ABus | None = None,
        store: SubAgentStore | None = None,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
        delegation_topology_store: DelegationTopologyStore | None = None,
        delegation_enforcement: DelegationEnforcementMode = "observe",
        delegation_scope: str = "subagent",
    ):
        if delegation_enforcement not in {"off", "observe", "enforce"}:
            raise ValueError("delegation_enforcement must be one of: off, observe, enforce")
        self._lane_manager = lane_manager or LaneManager()
        self._max_concurrent = max_concurrent
        self._a2a_bus = a2a_bus
        self._store = store
        self._event_callback = event_callback
        self._delegation_topology_store = delegation_topology_store
        self._delegation_enforcement = delegation_enforcement
        self._delegation_scope = delegation_scope
        self._agents: dict[str, SubAgentHandle] = {}
        self._lock = threading.Lock()

    def _publish_snapshot(self, handle: SubAgentHandle, *, event_type: str) -> None:
        snapshot = {
            **handle.snapshot(),
            "event_type": event_type,
        }
        if self._store is not None:
            try:
                self._store.upsert_snapshot(snapshot, event_type=event_type)
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
        if self._event_callback is not None:
            try:
                self._event_callback(snapshot)
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

    def spawn(
        self,
        config: SubAgentConfig,
        harness_factory: HarnessFactory,
    ) -> SubAgentHandle:
        """
        Spawn a new sub-agent.

        Args:
            config: Configuration for the sub-agent
            harness_factory: Factory function to create agent harness

        Returns:
            Handle to track the sub-agent
        """
        # Check concurrent limit
        normalized_config = self._normalize_config(config)
        self._validate_boundaries(normalized_config)
        self._evaluate_delegation_edge(normalized_config)

        with self._lock:
            active = sum(1 for h in self._agents.values() if not h.is_done)
            if active >= self._max_concurrent:
                raise SubAgentError(
                    f"Maximum concurrent sub-agents ({self._max_concurrent}) reached",
                    agent_type=normalized_config.agent_type,
                )
        if normalized_config.recursion_depth >= normalized_config.max_recursion_depth:
            raise SubAgentError(
                "Maximum recursive delegation depth reached",
                agent_type=normalized_config.agent_type,
            )

        agent_id = f"subagent_{uuid.uuid4().hex[:12]}"
        a2a_message_id: str | None = None
        if self._a2a_bus is not None:
            try:
                a2a_message_id = self._a2a_bus.publish(
                    from_agent="orchestrator",
                    to_agent=normalized_config.agent_type,
                    task=normalized_config.task,
                    payload=normalized_config.context,
                    correlation_id=agent_id,
                )
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                a2a_message_id = None

        def execute() -> SubAgentResult:
            started_at = datetime.now(timezone.utc).isoformat()
            started_perf = datetime.now(timezone.utc)
            try:
                # Create harness via factory
                harness = harness_factory(normalized_config)

                # Run the agent task
                # This is a simplified execution - real implementation would
                # call harness.run_turn() with appropriate parameters
                result = _run_harness_turn(
                    harness,
                    session_id=agent_id,
                    user_message=normalized_config.task,
                    top_k=normalized_config.top_k,
                    web_mode=normalized_config.web_mode,
                    skill_context=render_child_delegation_context(normalized_config),
                )
                completed_at = datetime.now(timezone.utc)

                return SubAgentResult(
                    agent_id=agent_id,
                    status=SubAgentStatus.COMPLETED,
                    output=result.text,
                    started_at=started_at,
                    completed_at=completed_at.isoformat(),
                    duration_ms=int((completed_at - started_perf).total_seconds() * 1000),
                    tool_calls=[
                        {
                            "budget_scope": {
                                "recursion_depth": normalized_config.recursion_depth + 1,
                                "max_recursion_depth": normalized_config.max_recursion_depth,
                                "max_tool_calls": normalized_config.max_tool_calls,
                                "max_wall_time_sec": normalized_config.max_wall_time_sec,
                                "memory_write_scope": normalized_config.memory_write_scope,
                                "allow_external_side_effects": normalized_config.allow_external_side_effects,  # noqa: E501
                            }
                        }
                    ],
                )

            except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                completed_at = datetime.now(timezone.utc)
                return SubAgentResult(
                    agent_id=agent_id,
                    status=SubAgentStatus.FAILED,
                    error=str(exc),
                    started_at=started_at,
                    completed_at=completed_at.isoformat(),
                    duration_ms=int((completed_at - started_perf).total_seconds() * 1000),
                )

        # Submit to lane
        lane_task = self._lane_manager.submit(
            task_id=agent_id,
            fn=execute,
            lane=config.lane,
        )

        handle = SubAgentHandle(
            agent_id=agent_id,
            config=normalized_config,
            lane_task=lane_task,
            a2a_message_id=a2a_message_id,
        )
        handle._status = SubAgentStatus.RUNNING

        with self._lock:
            self._agents[agent_id] = handle
        self._publish_snapshot(handle, event_type="spawned")

        if lane_task.future is not None:

            def _on_done(future: Future[Any]) -> None:
                try:
                    raw = future.result()
                    if isinstance(raw, SubAgentResult):
                        handle.set_result(raw)
                    else:
                        handle.set_result(
                            SubAgentResult(
                                agent_id=agent_id,
                                status=SubAgentStatus.COMPLETED,
                                output=str(raw),
                            )
                        )
                    self._publish_snapshot(handle, event_type="completed")
                    if self._a2a_bus is not None and handle._a2a_message_id is not None:
                        self._a2a_bus.ack(
                            message_id=handle._a2a_message_id,
                            result={"agent_id": agent_id, "status": handle.status.value},
                        )
                except CancelledError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    handle.set_result(
                        SubAgentResult(
                            agent_id=agent_id,
                            status=SubAgentStatus.CANCELLED,
                            error="Sub-agent was cancelled",
                        )
                    )
                    self._publish_snapshot(handle, event_type="cancelled")
                    if self._a2a_bus is not None and handle._a2a_message_id is not None:
                        self._a2a_bus.nack(
                            message_id=handle._a2a_message_id,
                            error="cancelled",
                        )
                except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    handle.set_result(
                        SubAgentResult(
                            agent_id=agent_id,
                            status=SubAgentStatus.FAILED,
                            error=str(exc),
                        )
                    )
                    self._publish_snapshot(handle, event_type="failed")
                    if self._a2a_bus is not None and handle._a2a_message_id is not None:
                        self._a2a_bus.nack(
                            message_id=handle._a2a_message_id,
                            error=str(exc),
                        )

            lane_task.future.add_done_callback(_on_done)

        return handle

    def _evaluate_delegation_edge(self, config: SubAgentConfig) -> None:
        if self._delegation_topology_store is None:
            return
        edge = self._delegation_edge_for_config(config)
        decision = self._delegation_topology_store.evaluate(
            edge,
            mode=self._delegation_enforcement,
        )
        if not decision.allowed:
            raise SubAgentError(decision.reason, agent_type=config.agent_type)

    def _delegation_edge_for_config(self, config: SubAgentConfig) -> DelegationEdge:
        parent_agent = str(config.context.get("parent_agent_id") or "").strip()
        parent_run = str(config.parent_run_id or "").strip()
        parent_session = str(config.parent_session_id or "").strip()
        source_id = parent_agent or parent_run or parent_session or "orchestrator"
        return DelegationEdge(
            scope=self._delegation_scope,
            source_kind="agent",
            source_id=source_id,
            target_kind="subagent",
            target_id=str(config.agent_type or "default"),
            relation="spawn_subagent",
            metadata={
                "name": config.name,
                "lane": config.lane,
                "delegation_pattern": config.delegation_pattern,
                "parent_session_id": parent_session,
                "parent_run_id": parent_run,
                "ownership_scope": list(config.ownership_scope),
            },
        )

    @staticmethod
    def _normalize_config(config: SubAgentConfig) -> SubAgentConfig:
        child_depth = max(0, int(config.recursion_depth)) + 1
        max_tool_calls = max(0, int(config.max_tool_calls))
        max_wall_time_sec = max(1, int(config.max_wall_time_sec))
        bounded_timeout_s = max(1, min(int(config.timeout_s), max_wall_time_sec))
        bounded_steps = max(1, min(int(config.max_steps), max_tool_calls + 1))
        memory_write_scope = str(config.memory_write_scope or "none").strip().lower()
        if memory_write_scope not in {"none", "proposal_only"}:
            memory_write_scope = "none"
        ownership_scope = tuple(
            config.ownership_scope or (f"task:{config.name or config.agent_type or 'subagent'}",)
        )
        worktree_id = config.worktree_id or (
            f"worktree:{config.parent_run_id or config.name or config.agent_type}"
        )
        mailbox_id = config.mailbox_id or (
            f"mailbox:{config.parent_session_id or config.name or config.agent_type}"
        )
        cancel_token = config.cancel_token or f"cancel:{uuid.uuid4().hex[:12]}"
        synthesis_trace_id = (
            config.synthesis_trace_id
            or config.parent_run_id
            or config.parent_session_id
            or f"synthesis:{uuid.uuid4().hex[:12]}"
        )
        bounded_context = dict(config.context)
        bounded_context["budget_scope"] = {
            "recursion_depth": child_depth,
            "max_recursion_depth": max(0, int(config.max_recursion_depth)),
            "max_tool_calls": max_tool_calls,
            "max_wall_time_sec": max_wall_time_sec,
            "memory_write_scope": memory_write_scope,
            "allow_external_side_effects": False,
        }
        bounded_context["delegation_boundary"] = {
            "delegation_pattern": str(config.delegation_pattern or "orchestrator_worker"),
            "ownership_scope": list(ownership_scope),
            "worktree_id": worktree_id,
            "mailbox_id": mailbox_id,
            "cancel_token": cancel_token,
            "synthesis_trace_id": synthesis_trace_id,
        }
        work_definition = normalize_delegated_work_definition(
            task=config.task,
            name=config.name,
            agent_type=config.agent_type,
            ownership_scope=ownership_scope,
            delegation_pattern=str(config.delegation_pattern or "orchestrator_worker"),
            work_definition=config.work_definition,
            context=bounded_context,
        )
        bounded_context["work_definition"] = work_definition
        bounded_context["institutional_reasoning_mode"] = "recursive"
        return replace(
            config,
            timeout_s=bounded_timeout_s,
            max_steps=bounded_steps,
            max_tool_calls=max_tool_calls,
            max_wall_time_sec=max_wall_time_sec,
            memory_write_scope=memory_write_scope,
            allow_external_side_effects=False,
            delegation_pattern=str(config.delegation_pattern or "orchestrator_worker"),
            ownership_scope=ownership_scope,
            worktree_id=worktree_id,
            mailbox_id=mailbox_id,
            cancel_token=cancel_token,
            synthesis_trace_id=synthesis_trace_id,
            work_definition=work_definition,
            context=bounded_context,
        )

    def _validate_boundaries(self, config: SubAgentConfig) -> None:
        pattern = str(config.delegation_pattern or "").strip()
        if pattern not in {"orchestrator_worker", "evaluator_optimizer"}:
            raise SubAgentError(
                f"Unsupported sub-agent delegation pattern: {pattern}",
                agent_type=config.agent_type,
            )
        missing = [
            name
            for name, value in (
                ("ownership_scope", config.ownership_scope),
                ("worktree_id", config.worktree_id),
                ("mailbox_id", config.mailbox_id),
                ("cancel_token", config.cancel_token),
                ("synthesis_trace_id", config.synthesis_trace_id),
            )
            if not value
        ]
        if missing:
            raise SubAgentError(
                "Sub-agent boundary metadata is incomplete: " + ", ".join(missing),
                agent_type=config.agent_type,
            )
        with self._lock:
            active = [handle for handle in self._agents.values() if not handle.is_done]
        for handle in active:
            overlap = set(handle.config.ownership_scope).intersection(config.ownership_scope)
            if overlap:
                raise SubAgentError(
                    "Sub-agent ownership scope overlaps an active child: "
                    + ", ".join(sorted(overlap)),
                    agent_type=config.agent_type,
                )

    def get(self, agent_id: str) -> SubAgentHandle | None:
        """Get a sub-agent handle by ID."""
        with self._lock:
            return self._agents.get(agent_id)

    def check(self, agent_id: str) -> SubAgentResult | None:
        """Check status of a sub-agent without blocking."""
        handle = self.get(agent_id)
        if handle is None:
            return None

        if handle._lane_task and handle._lane_task.future and handle._lane_task.future.done():
            return handle.get_result(timeout=0)

        if handle.is_done:
            return handle.get_result(timeout=0)

        # Return interim status
        return SubAgentResult(
            agent_id=agent_id,
            status=handle.status,
        )

    def wait(self, agent_id: str, timeout: float | None = None) -> SubAgentResult:
        """Wait for a sub-agent to complete."""
        handle = self.get(agent_id)
        if handle is None:
            raise SubAgentError(f"Sub-agent not found: {agent_id}", agent_id=agent_id)
        return handle.get_result(timeout=timeout)

    def describe(
        self, agent_id: str, *, wait: bool = False, timeout: float | None = None
    ) -> dict[str, Any] | None:
        """Return a rich snapshot for one sub-agent."""
        handle = self.get(agent_id)
        if handle is None:
            return None
        if wait:
            handle.get_result(timeout=timeout)
        elif handle._lane_task and handle._lane_task.future and handle._lane_task.future.done():
            handle.get_result(timeout=0)
        return handle.snapshot()

    def cancel(self, agent_id: str) -> bool:
        """Cancel a sub-agent."""
        handle = self.get(agent_id)
        if handle is None:
            return False
        cancelled = handle.cancel()
        if cancelled:
            self._publish_snapshot(handle, event_type="cancel_requested")
        return cancelled

    def list(
        self,
        *,
        active_only: bool = False,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List tracked sub-agents with compact config and result metadata."""
        with self._lock:
            handles = list(self._agents.values())

        snapshots: list[dict[str, Any]] = []
        normalized_status = str(status or "").strip().lower() or None
        for handle in handles:
            if active_only and handle.is_done:
                continue
            snapshot = self.describe(handle.agent_id, wait=False)
            if snapshot is None:
                continue
            if normalized_status and str(snapshot.get("status") or "").lower() != normalized_status:
                continue
            snapshots.append(snapshot)

        snapshots.sort(
            key=lambda item: (
                str(item.get("completed_at") or ""),
                str(item.get("started_at") or ""),
                str(item.get("agent_id") or ""),
            ),
            reverse=True,
        )
        return snapshots

    def list_active(self) -> list[str]:
        """List IDs of active sub-agents."""
        with self._lock:
            return [agent_id for agent_id, handle in self._agents.items() if not handle.is_done]

    def cleanup_completed(self, max_age_s: int = 3600) -> int:
        """Remove completed sub-agents older than max_age_s."""
        from datetime import timedelta

        cutoff = datetime.now(timezone.utc) - timedelta(seconds=max_age_s)
        removed = 0

        with self._lock:
            to_remove = []
            for agent_id, handle in self._agents.items():
                if handle.is_done:
                    result = handle.get_result(timeout=0)
                    if result.completed_at:
                        try:
                            completed = datetime.fromisoformat(result.completed_at)
                            if completed < cutoff:
                                to_remove.append(agent_id)
                        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                            pass

            for agent_id in to_remove:
                del self._agents[agent_id]
                removed += 1

        return removed

    def shutdown(self) -> None:
        """Shutdown the registry and all lanes."""
        self._lane_manager.shutdown(wait=True)
