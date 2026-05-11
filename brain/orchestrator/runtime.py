"""Think -> Plan -> Act runtime for task graphs."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from brain.a2a import A2ABus, ADKA2ATransport
from brain.agent_builder.runtime import AgentRuntime
from brain.config import get_settings
from brain.institutional import InstitutionalMemoryStore
from brain.institutional.models import DecisionRight
from brain.institutional.protocols import load_role_protocols
from brain.institutional.runtime import build_task_graph_artifacts, merge_institutional_metadata
from brain.kernel import RunContext
from brain.memory.review_queue import MemoryReviewQueueStore
from brain.obs import GLOBAL_METRICS, DecisionTraceStore
from brain.state import EventLog
from brain.tasks import TaskGraph, TaskPlanner

from .action_gateway import ActionGateway
from .budgets import BudgetPolicy, BudgetTracker
from .cache import ActionCache


@lru_cache(maxsize=4)
def _protocol_registry_for_path(path: str):
    return load_role_protocols(Path(path))


@dataclass
class OrchestratorRuntime:
    planner: TaskPlanner
    gateway: ActionGateway
    event_log: EventLog
    budget_policy: BudgetPolicy | None = None
    action_cache: ActionCache | None = None
    a2a_bus: A2ABus | None = None
    a2a_runtime: AgentRuntime | None = None
    trace_store: DecisionTraceStore | None = None

    def plan(self, goal: str, session_id: str | None = None) -> TaskGraph:
        graph = self.planner.plan(goal)
        trace_id = f"{session_id or graph.task_graph_id}:tasks.plan"
        self.event_log.log_event(
            event_type="tasks.plan",
            actor="agent",
            session_id=session_id,
            inputs={"goal": goal},
            outputs={"task_graph_id": graph.task_graph_id, "step_count": len(graph.steps)},
            status="completed",
            trace_id=trace_id,
            metadata={"source": "OrchestratorRuntime.plan"},
        )
        return graph

    def run(
        self,
        task_graph_id: str,
        yes: bool = False,
        session_id: str | None = None,
        compiled_envelope: dict[str, Any] | Any | None = None,
        resume_from_existing: bool = False,
        resume_from_step: str | None = None,
        force_step: str | None = None,
    ) -> TaskGraph:
        graph = self.planner.load(task_graph_id)
        if graph is None:
            raise ValueError(f"Task graph not found: {task_graph_id}")

        tracker = BudgetTracker(policy=self.budget_policy or BudgetPolicy())
        cache = self.action_cache
        started_at = datetime.now(timezone.utc).isoformat()
        run_start = time.perf_counter()
        compiled_controls = self._extract_compiled_controls(compiled_envelope)
        policy_manifest: list[dict[str, Any]] = list(compiled_controls["policy_manifest"])
        tool_manifest: list[dict[str, Any]] = (
            list(compiled_controls["tool_manifest"])
            if compiled_envelope is not None
            else self._build_tool_manifest(graph)
        )
        evidence_manifest: list[dict[str, Any]] = list(compiled_controls["evidence_manifest"])
        allowed_tools: set[str] = set(compiled_controls["allowed_tools"])
        decision_log: list[dict[str, Any]] = []
        tool_calls: list[dict[str, Any]] = []
        step_results: list[dict[str, Any]] = []
        trace_error: dict[str, Any] | None = None

        self.planner.update_graph_status(task_graph_id, "running")
        run_trace_id = f"{session_id or task_graph_id}:tasks.run"
        self.event_log.log_event(
            event_type="tasks.run.start",
            actor="agent",
            session_id=session_id,
            inputs={"task_graph_id": task_graph_id, "yes": yes},
            outputs={"status": "running"},
            status="running",
            trace_id=run_trace_id,
            metadata={"source": "OrchestratorRuntime.run"},
        )

        completed: set[str] = set()
        rerun_set = self.compute_resume_targets(
            graph,
            resume_from_existing=resume_from_existing,
            resume_from_step=resume_from_step,
            force_step=force_step,
        )
        if resume_from_existing:
            for existing in graph.steps:
                if existing.status == "completed" and existing.step_id not in rerun_set:
                    completed.add(existing.step_id)
        for step in graph.steps:
            if (
                resume_from_existing
                and step.status == "completed"
                and step.step_id not in rerun_set
            ):
                continue
            tracker.on_step()
            if any(dep not in completed for dep in step.dependencies):
                step.status = "blocked"
                self.planner.update_step(task_graph_id, step)
                continue

            step.status = "running"
            self.planner.update_step(task_graph_id, step)
            start = time.perf_counter()
            capability_used: str | None = None
            if compiled_envelope is not None:
                capability_used = self._first_disallowed_capability(
                    step.tool_requirements, allowed_tools
                )
            if capability_used:
                result = {
                    "error": f"Capability not allowed by compiled tool manifest: {capability_used}",
                    "error_code": "COMPILED_TOOL_DENIED",
                    "retryable": False,
                }
            else:
                capability_used, result = self._execute_step(
                    graph,
                    step,
                    yes=yes,
                    session_id=session_id,
                    cache=cache,
                )
            step_latency_ms = int((time.perf_counter() - start) * 1000)
            tracker.on_tool_call(step_latency_ms)

            call_status = "success"

            if "error" in result:
                step.status = "failed"
                step.output = result
                self.planner.update_step(task_graph_id, step)
                graph.status = "failed"
                call_status = "failed"
                trace_error = result
                self._record_policy_manifest(policy_manifest, result)
                decision_log.append(
                    {
                        "decision_id": f"{step.step_id}.execute",
                        "result": "deny",
                        "tool_id": capability_used or "none",
                        "reason": str(result.get("error", "execution error")),
                    }
                )
                step_results.append(
                    {
                        "step_id": step.step_id,
                        "title": step.title,
                        "tool_id": capability_used,
                        "status": "failed",
                        "output": result,
                    }
                )
                tool_calls.append(
                    {
                        "tool_id": capability_used or "none",
                        "status": call_status,
                        "latency_ms": step_latency_ms,
                        "step_id": step.step_id,
                        "trace_id": f"{session_id or graph.task_graph_id}:{capability_used or 'none'}:{step.step_id}",  # noqa: E501
                    }
                )
                self._finalize_run(task_graph_id, session_id, status="failed", tracker=tracker)
                self._record_trace(
                    graph=graph,
                    session_id=session_id,
                    started_at=started_at,
                    run_start=run_start,
                    status="failed",
                    policy_manifest=policy_manifest,
                    tool_manifest=tool_manifest,
                    evidence_manifest=evidence_manifest,
                    decision_log=decision_log,
                    tool_calls=tool_calls,
                    step_results=step_results,
                    error=trace_error,
                    yes=yes,
                    compiled_controls_used=bool(compiled_envelope),
                    resume_from_existing=resume_from_existing,
                    resume_from_step=resume_from_step,
                    force_step=force_step,
                )
                return self.planner.load(task_graph_id) or graph

            if result.get("status") == "paused" and result.get("reason") == "approval_required":
                step.status = "blocked"
                step.output = result
                self.planner.update_step(task_graph_id, step)
                graph.status = "blocked"
                call_status = "rejected"
                decision_log.append(
                    {
                        "decision_id": f"{step.step_id}.approval",
                        "result": "escalate",
                        "tool_id": capability_used or "none",
                        "approval_gate": result.get("approval_gate"),
                        "precedent_refs": result.get("precedent_refs", []),
                    }
                )
                step_results.append(
                    {
                        "step_id": step.step_id,
                        "title": step.title,
                        "tool_id": capability_used,
                        "status": "blocked",
                        "output": result,
                    }
                )
                tool_calls.append(
                    {
                        "tool_id": capability_used or "none",
                        "status": call_status,
                        "latency_ms": step_latency_ms,
                        "step_id": step.step_id,
                        "trace_id": f"{session_id or graph.task_graph_id}:{capability_used or 'none'}:{step.step_id}",  # noqa: E501
                    }
                )
                trace_error = {
                    "error": "Approval required",
                    "approval_gate": result.get("approval_gate"),
                    "handoff": result.get("handoff"),
                }
                self._finalize_run(task_graph_id, session_id, status="blocked", tracker=tracker)
                self._record_trace(
                    graph=graph,
                    session_id=session_id,
                    started_at=started_at,
                    run_start=run_start,
                    status="blocked",
                    policy_manifest=policy_manifest,
                    tool_manifest=tool_manifest,
                    evidence_manifest=evidence_manifest,
                    decision_log=decision_log,
                    tool_calls=tool_calls,
                    step_results=step_results,
                    error=trace_error,
                    yes=yes,
                    compiled_controls_used=bool(compiled_envelope),
                    resume_from_existing=resume_from_existing,
                    resume_from_step=resume_from_step,
                    force_step=force_step,
                )
                return self.planner.load(task_graph_id) or graph

            step.status = "completed"
            step.output = result
            self.planner.update_step(task_graph_id, step)
            completed.add(step.step_id)
            step_results.append(
                {
                    "step_id": step.step_id,
                    "title": step.title,
                    "tool_id": capability_used,
                    "status": "completed",
                    "output": result,
                }
            )
            decision_log.append(
                {
                    "decision_id": f"{step.step_id}.execute",
                    "result": "allow",
                    "tool_id": capability_used or "none",
                }
            )
            tool_calls.append(
                {
                    "tool_id": capability_used or "none",
                    "status": call_status,
                    "latency_ms": step_latency_ms,
                    "step_id": step.step_id,
                    "trace_id": f"{session_id or graph.task_graph_id}:{capability_used or 'none'}:{step.step_id}",  # noqa: E501
                }
            )

        self._finalize_run(task_graph_id, session_id, status="completed", tracker=tracker)
        graph.status = "completed"
        self._record_trace(
            graph=graph,
            session_id=session_id,
            started_at=started_at,
            run_start=run_start,
            status="completed",
            policy_manifest=policy_manifest,
            tool_manifest=tool_manifest,
            evidence_manifest=evidence_manifest,
            decision_log=decision_log,
            tool_calls=tool_calls,
            step_results=step_results,
            error=None,
            yes=yes,
            compiled_controls_used=bool(compiled_envelope),
            resume_from_existing=resume_from_existing,
            resume_from_step=resume_from_step,
            force_step=force_step,
        )
        return self.planner.load(task_graph_id) or graph

    def _invoke_cached(
        self,
        capability: str,
        args: dict,
        *,
        yes: bool,
        session_id: str | None,
        cache: ActionCache | None,
        trace_suffix: str | None = None,
    ) -> dict:
        def _is_cacheable(payload: dict[str, Any]) -> bool:
            if "error" in payload:
                return False
            status = str(payload.get("status", "")).lower()
            if status in {"paused", "blocked", "failed"}:
                return False
            return True

        if cache is not None:
            cached = cache.get(capability, args)
            if cached is not None and _is_cacheable(cached):
                GLOBAL_METRICS.incr(f"runtime.cache_hit.{capability}")
                return cached

        invoke_with_context = getattr(self.gateway, "invoke_with_context", None)
        if callable(invoke_with_context):
            tool_result = invoke_with_context(
                capability,
                args,
                run_context=RunContext(
                    session_id=session_id,
                    actor="agent",
                    permission_mode="auto_edit" if yes else "ask",
                    trace_id=f"{session_id or 'runtime'}:{capability}:{trace_suffix or 'call'}",
                    metadata={"source": "OrchestratorRuntime._invoke_cached"},
                ),
                confirm_write=yes,
            )
            result = tool_result.to_legacy_dict()
        else:
            result = self.gateway.invoke(
                capability,
                args,
                session_id=session_id,
                confirm_write=yes,
            )

        if cache is not None and _is_cacheable(result):
            cache.set(capability, args, result)
            GLOBAL_METRICS.incr(f"runtime.cache_set.{capability}")
        return result

    def _execute_step(
        self,
        graph: TaskGraph,
        step,
        yes: bool,
        session_id: str | None,
        cache: ActionCache | None,
    ) -> tuple[str | None, dict[str, Any]]:
        protocol_violations = self._step_protocol_violations(step)
        if protocol_violations:
            capability = step.tool_requirements[0] if step.tool_requirements else None
            return capability, {
                "error": "Institutional protocol denied execution: "
                + "; ".join(protocol_violations),
                "error_code": "INSTITUTIONAL_PROTOCOL_EXECUTION_DENIED",
                "protocol_violations": protocol_violations,
                "retryable": False,
            }
        precedent_gate = self._step_institutional_precedent_gate(step, confirm_write=yes)
        if precedent_gate is not None:
            capability = step.tool_requirements[0] if step.tool_requirements else None
            return capability, precedent_gate
        dispatch = self._capability_dispatch(
            graph,
            step,
            yes=yes,
            session_id=session_id,
            cache=cache,
        )
        for capability in step.tool_requirements:
            handler = dispatch.get(capability)
            if handler is not None:
                return capability, handler()
        return None, {"note": "No-op step."}

    @staticmethod
    def _step_protocol_violations(step: Any) -> list[str]:
        settings = get_settings()
        registry = _protocol_registry_for_path(
            str(settings.control_plane.role_protocol_registry_path)
        )
        return registry.execution_violations(
            step.owner_role,
            DecisionRight.EXECUTE,
            requires_side_effects=bool(getattr(step, "write_action", False)),
        )

    def _step_institutional_precedent_gate(
        self,
        step: Any,
        *,
        confirm_write: bool,
    ) -> dict[str, Any] | None:
        if confirm_write or not bool(getattr(step, "write_action", False)):
            return None
        tool_ids = [
            str(tool_id) for tool_id in getattr(step, "tool_requirements", []) or [] if str(tool_id)
        ]
        if not tool_ids:
            return None
        context = InstitutionalMemoryStore(Path(self.event_log.db_path)).planning_context_for_tools(
            tool_ids,
            protocol_id="constitutional_society_v1",
            limit_per_tool=3,
        )
        precedent_refs: list[str] = []
        notes: list[str] = []
        for tool_id in tool_ids:
            payload = context.get(tool_id)
            if not payload:
                continue
            precedent_refs.extend([str(ref) for ref in payload.get("record_refs", []) if str(ref)])
            notes.extend([str(note) for note in payload.get("notes", []) if str(note)])
        if not precedent_refs:
            return None
        approval_gate = str(getattr(step, "approval_gate", None) or "GATE_INSTITUTIONAL_PRECEDENT")
        return {
            "status": "paused",
            "reason": "approval_required",
            "approval_gate": approval_gate,
            "precedent_refs": list(dict.fromkeys(precedent_refs)),
            "handoff": {
                "queue": "institutional_review",
                "precedent_notes": list(dict.fromkeys(notes)),
            },
        }

    def _capability_dispatch(
        self,
        graph: TaskGraph,
        step,
        *,
        yes: bool,
        session_id: str | None,
        cache: ActionCache | None,
    ) -> dict[str, Callable[[], dict[str, Any]]]:
        """Map task step requirements to executable capability handlers."""
        return {
            "vault_search": lambda: self._invoke_cached(
                "vault_search",
                {"query": step.description or step.title, "top_k": 5},
                yes=yes,
                session_id=session_id,
                cache=cache,
                trace_suffix=step.step_id,
            ),
            "decision_lookup": lambda: self._invoke_cached(
                "decision_lookup",
                {"limit": 10},
                yes=yes,
                session_id=session_id,
                cache=cache,
                trace_suffix=step.step_id,
            ),
            "filesystem_read": lambda: {"note": "No file write performed in safe mode."},
            "ingest": lambda: self._invoke_cached(
                "ingest",
                {"path": "vault"},
                yes=yes,
                session_id=session_id,
                cache=cache,
                trace_suffix=step.step_id,
            ),
            "a2a_delegate": lambda: self._delegate_a2a(
                step,
                graph=graph,
                session_id=session_id,
            ),
        }

    @staticmethod
    def _resolve_a2a_delegate_config(graph: TaskGraph, step_id: str) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "to_agent": "specialist",
            "via": "local",
            "agent_card": None,
            "model": "gemini-2.0-flash",
            "payload": {},
            "execute_local": True,
        }
        metadata = graph.metadata if isinstance(graph.metadata, dict) else {}
        delegate = metadata.get("a2a_delegate")
        if not isinstance(delegate, dict):
            return defaults

        to_agent = delegate.get("to_agent")
        if isinstance(to_agent, str) and to_agent.strip():
            defaults["to_agent"] = to_agent.strip()
        via = str(delegate.get("via", "local")).strip().lower()
        if via in {"local", "adk"}:
            defaults["via"] = via
        agent_card = delegate.get("agent_card")
        if isinstance(agent_card, str) and agent_card.strip():
            defaults["agent_card"] = agent_card.strip()
        model = delegate.get("model")
        if isinstance(model, str) and model.strip():
            defaults["model"] = model.strip()
        payload = delegate.get("payload")
        if isinstance(payload, dict):
            defaults["payload"] = dict(payload)
        execute_local = delegate.get("execute_local")
        if isinstance(execute_local, bool):
            defaults["execute_local"] = execute_local

        by_step = delegate.get("by_step")
        if not isinstance(by_step, dict):
            return defaults
        step_cfg = by_step.get(step_id)
        if not isinstance(step_cfg, dict):
            return defaults

        step_to_agent = step_cfg.get("to_agent")
        if isinstance(step_to_agent, str) and step_to_agent.strip():
            defaults["to_agent"] = step_to_agent.strip()
        step_via = str(step_cfg.get("via", defaults["via"])).strip().lower()
        if step_via in {"local", "adk"}:
            defaults["via"] = step_via
        step_agent_card = step_cfg.get("agent_card")
        if isinstance(step_agent_card, str) and step_agent_card.strip():
            defaults["agent_card"] = step_agent_card.strip()
        step_model = step_cfg.get("model")
        if isinstance(step_model, str) and step_model.strip():
            defaults["model"] = step_model.strip()
        step_payload = step_cfg.get("payload")
        if isinstance(step_payload, dict):
            merged = dict(defaults["payload"])
            merged.update(step_payload)
            defaults["payload"] = merged
        step_execute_local = step_cfg.get("execute_local")
        if isinstance(step_execute_local, bool):
            defaults["execute_local"] = step_execute_local
        return defaults

    def _delegate_a2a(
        self,
        step,
        *,
        graph: TaskGraph,
        session_id: str | None,
    ) -> dict[str, Any]:
        if self.a2a_bus is None:
            return {"error": "A2A bus not configured"}
        delegate_cfg = self._resolve_a2a_delegate_config(graph, step.step_id)
        payload: dict[str, Any] = {
            "step_id": step.step_id,
            "task_graph_id": graph.task_graph_id,
        }
        custom_payload = delegate_cfg.get("payload")
        if isinstance(custom_payload, dict):
            payload.update(custom_payload)
        message_id = self.a2a_bus.publish(
            from_agent="orchestrator",
            to_agent=str(delegate_cfg.get("to_agent", "specialist")),
            task=step.description or step.title,
            payload=payload,
            correlation_id=session_id,
        )
        result: dict[str, Any] = {
            "status": "queued",
            "message_id": message_id,
            "to_agent": str(delegate_cfg.get("to_agent", "specialist")),
        }
        if delegate_cfg.get("via") == "local":
            a2a_runtime = self._get_a2a_runtime()
            target_agent = str(delegate_cfg.get("to_agent", "specialist"))
            if (
                a2a_runtime is not None
                and bool(delegate_cfg.get("execute_local", True))
                and a2a_runtime.can_execute_locally(target_agent)
            ):
                execution = a2a_runtime.execute_message(message_id)
                result["execution"] = {
                    "message_id": execution.message_id,
                    "task_id": execution.task_id,
                    "context_id": execution.context_id,
                    "to_agent_id": execution.to_agent_id,
                    "intent": execution.intent,
                    "status": execution.status,
                    "result": execution.result,
                    "error": execution.error,
                }
                if execution.status == "completed":
                    result["status"] = "completed"
                    result["result"] = execution.result or {}
                elif execution.status != "unsupported":
                    result["error"] = execution.error or "Local A2A execution failed."
        if delegate_cfg.get("via") != "adk":
            return result

        agent_card = delegate_cfg.get("agent_card")
        if not isinstance(agent_card, str) or not agent_card:
            result["adk_dispatch"] = {
                "ok": False,
                "error": "Missing a2a_delegate.agent_card for ADK relay.",
            }
            return result
        try:
            relay = ADKA2ATransport(model=str(delegate_cfg.get("model", "gemini-2.0-flash"))).send(
                from_agent="orchestrator",
                to_agent=str(delegate_cfg.get("to_agent", "specialist")),
                task=step.description or step.title,
                payload=payload,
                agent_card=agent_card,
                correlation_id=session_id,
            )
            result["adk_dispatch"] = {"ok": True, **relay}
        except Exception as exc:
            result["adk_dispatch"] = {"ok": False, "error": str(exc)}
        return result

    def _get_a2a_runtime(self) -> AgentRuntime | None:
        if self.a2a_bus is None:
            return None
        if self.a2a_runtime is None:
            self.a2a_runtime = AgentRuntime(
                db_path=get_settings().paths.db_path,
                from_agent_id="orchestrator",
                event_log=self.event_log,
            )
        return self.a2a_runtime

    def _finalize_run(
        self,
        task_graph_id: str,
        session_id: str | None,
        *,
        status: str,
        tracker: BudgetTracker,
    ) -> None:
        run_trace_id = f"{session_id or task_graph_id}:tasks.run"
        self.planner.update_graph_status(task_graph_id, status)
        self.event_log.log_event(
            event_type="tasks.run.end",
            actor="agent",
            session_id=session_id,
            inputs={"task_graph_id": task_graph_id},
            outputs={
                "status": status,
                "budget": {
                    "steps": tracker.steps,
                    "tool_calls": tracker.tool_calls,
                    "latency_ms": tracker.latency_ms,
                },
            },
            status=status,
            trace_id=run_trace_id,
            metadata={"source": "OrchestratorRuntime._finalize_run"},
        )
        GLOBAL_METRICS.incr(f"runtime.{status}")

    def _build_tool_manifest(self, graph: TaskGraph) -> list[dict[str, Any]]:
        get_contract = getattr(self.gateway.registry, "get_contract", None)
        manifest: dict[str, dict[str, Any]] = {}
        for step in graph.steps:
            for capability in step.tool_requirements:
                if capability in manifest:
                    continue
                constraints: dict[str, Any] = {}
                if callable(get_contract):
                    contract = get_contract(capability)
                    if contract is not None:
                        constraints = dict(getattr(contract, "arg_constraints", {}) or {})
                manifest[capability] = {
                    "adapter_id": "local",
                    "capabilities": [capability],
                    "constraints": constraints,
                }
        return list(manifest.values())

    @staticmethod
    def _extract_compiled_controls(
        compiled_envelope: dict[str, Any] | Any | None,
    ) -> dict[str, Any]:
        if compiled_envelope is None:
            return {
                "policy_manifest": [],
                "tool_manifest": [],
                "evidence_manifest": [],
                "allowed_tools": set(),
            }
        if hasattr(compiled_envelope, "model_dump"):
            payload = compiled_envelope.model_dump(mode="json")
        elif isinstance(compiled_envelope, dict):
            payload = compiled_envelope
        else:
            payload = {}

        manifests = payload.get("manifests", {}) if isinstance(payload, dict) else {}
        policy_manifest = manifests.get("policy_manifest", [])
        tool_manifest = manifests.get("tool_manifest", [])
        evidence_manifest = manifests.get("evidence_manifest", [])

        allowed_tools: set[str] = set()
        if isinstance(tool_manifest, list):
            for entry in tool_manifest:
                if not isinstance(entry, dict):
                    continue
                for capability in entry.get("capabilities", []) or []:
                    if isinstance(capability, str) and capability:
                        allowed_tools.add(capability)

        return {
            "policy_manifest": policy_manifest if isinstance(policy_manifest, list) else [],
            "tool_manifest": tool_manifest if isinstance(tool_manifest, list) else [],
            "evidence_manifest": evidence_manifest if isinstance(evidence_manifest, list) else [],
            "allowed_tools": allowed_tools,
        }

    @staticmethod
    def _first_disallowed_capability(
        required: list[str] | tuple[str, ...],
        allowed: set[str],
    ) -> str | None:
        for capability in required:
            if capability not in allowed:
                return capability
        return None

    @staticmethod
    def _compute_rerun_set(graph: TaskGraph, from_step: str) -> set[str]:
        step_ids = {step.step_id for step in graph.steps}
        if from_step not in step_ids:
            raise ValueError(f"Unknown step_id for resume: {from_step}")

        dependents: dict[str, set[str]] = {step_id: set() for step_id in step_ids}
        for step in graph.steps:
            for dep in step.dependencies:
                if dep in dependents:
                    dependents[dep].add(step.step_id)

        rerun: set[str] = set()
        stack: list[str] = [from_step]
        while stack:
            current = stack.pop()
            if current in rerun:
                continue
            rerun.add(current)
            stack.extend(sorted(dependents.get(current, set())))
        return rerun

    @staticmethod
    def _compute_force_rerun_set(graph: TaskGraph, force_step: str) -> set[str]:
        step_ids = {step.step_id for step in graph.steps}
        if force_step not in step_ids:
            raise ValueError(f"Unknown step_id for resume: {force_step}")
        return {force_step}

    @staticmethod
    def compute_resume_targets(
        graph: TaskGraph,
        *,
        resume_from_existing: bool,
        resume_from_step: str | None,
        force_step: str | None,
    ) -> set[str]:
        if resume_from_step and force_step:
            raise ValueError("Use either --from-step or --force-step, not both.")
        if force_step and not resume_from_existing:
            raise ValueError("--force-step is only valid with resume mode.")
        if not resume_from_existing:
            return set()
        if force_step:
            return OrchestratorRuntime._compute_force_rerun_set(graph, force_step)
        if resume_from_step:
            return OrchestratorRuntime._compute_rerun_set(graph, resume_from_step)
        return set()

    @staticmethod
    def _record_policy_manifest(
        policy_manifest: list[dict[str, Any]], result: dict[str, Any]
    ) -> None:
        details = result.get("details", {}) if isinstance(result, dict) else {}
        if not isinstance(details, dict):
            return
        active_rules = details.get("active_policy_rules")
        if not active_rules or not isinstance(active_rules, list):
            return
        policy_manifest.append(
            {
                "bundle_id": "active_set",
                "rule_ids": [str(rule_id) for rule_id in active_rules if rule_id],
            }
        )

    def _resolve_trace_store(self) -> DecisionTraceStore | None:
        if self.trace_store is not None:
            return self.trace_store
        db_path = getattr(self.event_log, "db_path", None)
        if db_path is None:
            return None
        return DecisionTraceStore(Path(db_path))

    def _record_trace(
        self,
        *,
        graph: TaskGraph,
        session_id: str | None,
        started_at: str,
        run_start: float,
        status: str,
        policy_manifest: list[dict[str, Any]],
        tool_manifest: list[dict[str, Any]],
        evidence_manifest: list[dict[str, Any]],
        decision_log: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]],
        step_results: list[dict[str, Any]],
        error: dict[str, Any] | None,
        yes: bool,
        compiled_controls_used: bool,
        resume_from_existing: bool,
        resume_from_step: str | None,
        force_step: str | None,
    ) -> None:
        store = self._resolve_trace_store()
        if store is None:
            return
        try:
            institutional_store = InstitutionalMemoryStore(Path(self.event_log.db_path))
            enriched_decision_log = institutional_store.enrich_decision_log(
                decision_log,
                protocol_id="constitutional_society_v1",
            )
            institutional = build_task_graph_artifacts(
                graph,
                policy_manifest=policy_manifest,
                evidence_manifest=evidence_manifest,
                decision_log=enriched_decision_log,
                step_results=step_results,
            )
            institutional.policy_decisions = institutional_store.enrich_policy_decisions(
                institutional.policy_decisions,
                protocol_id=institutional.protocol_id,
            )
            trace_id = store.record(
                request_id=graph.task_graph_id,
                task_graph_id=graph.task_graph_id,
                goal=graph.goal,
                status=status,
                started_at=started_at,
                ended_at=datetime.now(timezone.utc).isoformat(),
                latency_ms=int((time.perf_counter() - run_start) * 1000),
                session_id=session_id,
                correlation_id=session_id or graph.task_graph_id,
                policy_manifest=policy_manifest,
                tool_manifest=tool_manifest,
                evidence_manifest=evidence_manifest,
                decision_log=enriched_decision_log,
                tool_calls=tool_calls,
                step_results=step_results,
                error=error,
                metadata=merge_institutional_metadata(
                    {
                        "write_confirmed": yes,
                        "compiled_controls_used": compiled_controls_used,
                        "resume_from_existing": resume_from_existing,
                        "resume_from_step": resume_from_step,
                        "force_step": force_step,
                    },
                    institutional,
                ),
            )
            self.event_log.log_event(
                event_type="trace.persisted",
                actor="agent",
                session_id=session_id,
                inputs={"task_graph_id": graph.task_graph_id},
                outputs={"trace_id": trace_id, "status": status},
                status="completed",
                trace_id=trace_id,
                metadata={"source": "OrchestratorRuntime._record_trace"},
            )
            institutional_store.persist_trace_precedents(
                institutional,
                source_trace_id=trace_id,
                source_run_id=graph.task_graph_id,
            )
            if institutional.memory_write_proposal.items:
                MemoryReviewQueueStore(
                    Path(self.event_log.db_path), event_log=self.event_log
                ).enqueue(
                    institutional.memory_write_proposal,
                    source_trace_id=trace_id,
                    source_run_id=graph.task_graph_id,
                    protocol_id=institutional.protocol_id,
                    surface=institutional.surface,
                    metadata={"goal": graph.goal},
                )
        except Exception as exc:
            self.event_log.log_event(
                event_type="trace.persist.failed",
                actor="agent",
                session_id=session_id,
                inputs={"task_graph_id": graph.task_graph_id},
                outputs={"error": str(exc)},
                status="failed",
                trace_id=f"{session_id or graph.task_graph_id}:trace.persist",
                metadata={"source": "OrchestratorRuntime._record_trace"},
            )
