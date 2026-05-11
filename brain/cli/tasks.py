"""Task planning and execution commands."""

import hashlib
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.adapters import AdapterRegistry
from brain.agent_harness import (
    AgentRunnerKind,
    AgentRunStatus,
    AgentRunTraceEvent,
    AgentRunTraceStore,
    TaskRun,
)
from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_a2a_bus,
    get_consent_store,
    get_decision_catalog,
    get_event_log,
    get_file_hash_store,
    get_graph_store,
    get_retriever,
    get_trace_store,
    get_vector_store,
)
from brain.config import Settings
from brain.context import CodifiedContextService, ContextDriftDetector
from brain.context_packs import (
    CompilerRequest,
    ContextPackService,
    build_compiler_from_registry,
    load_active_policy_bundles,
)
from brain.db.topology import StateDatabase, resolve_db_path
from brain.orchestrator import (
    ActionCache,
    ActionGateway,
    ApprovalStore,
    BudgetPolicy,
    OrchestratorRuntime,
)
from brain.policies import (
    BundleRule,
    BundleThen,
    GuardrailPolicy,
    PermissionMode,
    PolicyBundle,
    PolicyBundleEvaluator,
    PolicyEngine,
    PolicyRule,
)
from brain.policies.approval_mode import parse_permission_mode
from brain.retrieve import HybridRetriever
from brain.state import EventLog
from brain.tasks import IntentRiskClassifier, TaskPlanner, list_task_templates
from brain.tasks.workspaces import TaskWorkspaceManager

# ---------- private helpers ----------


def _resolve_permission_mode_and_rules(
    requested_mode: Optional[str],
    guardrail_policy: GuardrailPolicy,
    settings: Settings,
) -> tuple[PermissionMode, tuple[PolicyRule, ...]]:
    mode_value = requested_mode or settings.policies.permission_mode
    try:
        mode = parse_permission_mode(mode_value)
    except ValueError:
        console.print(
            f"[red]Invalid permission mode:[/red] {mode_value}. Use ask, plan_only, auto_read, auto_edit_local, auto_safe, dangerous_requires_approval, or bypass."  # noqa: E501
        )
        raise typer.Exit(1)

    merged_rules = tuple(guardrail_policy.rules) + tuple(
        PolicyRule(
            effect=rule.effect,
            capability_pattern=rule.capability_pattern,
            args_pattern=rule.args_pattern,
        )
        for rule in settings.policies.rules
    )
    return mode, merged_rules


def _policy_scope_for_graph(graph) -> tuple[str, tuple[str, ...]]:
    risk_level = str(getattr(graph, "risk_level", "") or "").strip().lower()
    metadata = getattr(graph, "metadata", {}) or {}

    intents: list[str] = []
    intent_label = metadata.get("intent") if isinstance(metadata, dict) else None
    if isinstance(intent_label, str) and intent_label.strip():
        intents.append(intent_label.strip())
    goal = getattr(graph, "goal", None)
    if isinstance(goal, str) and goal.strip():
        intents.append(goal.strip())

    deduped = tuple(dict.fromkeys(intents))
    return risk_level, deduped


def _graph_template_required_gates(graph) -> tuple[str, ...]:
    metadata = getattr(graph, "metadata", {}) or {}
    if not isinstance(metadata, dict):
        return ()
    constraints = metadata.get("template_constraints", {})
    if not isinstance(constraints, dict):
        return ()
    raw = constraints.get("required_approval_gates", [])
    if not isinstance(raw, list):
        return ()
    return tuple(str(item).strip() for item in raw if str(item).strip())


def _apply_template_gate_enforcement(
    bundles: list[PolicyBundle],
    *,
    graph,
    enabled: bool,
) -> list[PolicyBundle]:
    if not enabled:
        return bundles

    required_gates = _graph_template_required_gates(graph)
    if not required_gates:
        return bundles

    capabilities = sorted(
        {
            capability
            for step in getattr(graph, "steps", [])
            for capability in getattr(step, "tool_requirements", [])
            if isinstance(capability, str) and capability
        }
    )
    if not capabilities:
        return bundles

    rules: list[BundleRule] = []
    for gate in required_gates:
        gate_key = "".join(ch if ch.isalnum() else "_" for ch in gate).strip("_").upper()
        for capability in capabilities:
            cap_key = "".join(ch if ch.isalnum() else "_" for ch in capability).strip("_").upper()
            rules.append(
                BundleRule(
                    rule_id=f"R_TEMPLATE_GATE_{gate_key}_{cap_key}",
                    applies_to={"task": capability},
                    when={"path": "action", "op": "eq", "value": capability},
                    then=BundleThen(allow=True, requires_approval_gate=gate),
                    rationale="Template-required approval gate enforcement",
                )
            )

    if not rules:
        return bundles

    synthetic = PolicyBundle(
        bundle_id="bundle_template_gate_enforcer",
        priority=10000,
        rules=tuple(rules),
    )
    return [*bundles, synthetic]


def _compile_runtime_envelope_for_task_goal(
    *,
    goal: str,
    settings: Settings,
    retriever: HybridRetriever,
    event_log: EventLog,
    registry: AdapterRegistry,
    policy: GuardrailPolicy,
    session_id: str | None,
    bundle_evaluator: PolicyBundleEvaluator | None = None,
    event_type: Optional[str] = "tasks.run.compile_controls",
) -> dict[str, Any]:
    pack_service = ContextPackService(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
        vault_path=settings.paths.vault,
        retriever=retriever,
        event_log=event_log,
    )
    context_pack = pack_service.build(
        intent=goal,
        top_k=settings.retrieval.top_k,
        web_mode="off",
        persist=False,
        include_plan=False,
    )
    compiler = build_compiler_from_registry(
        policy=policy,
        registry=registry,
        bundle_evaluator=bundle_evaluator,
    )
    request_hash = hashlib.sha1(
        f"{goal}:{datetime.now(timezone.utc).isoformat()}".encode("utf-8")
    ).hexdigest()[:12]
    envelope = compiler.compile(
        context_pack,
        CompilerRequest(
            request_id=f"req_{request_hash}",
            raw_user_message=goal,
            channel="chat",
            session_id=session_id,
            recent_events=[],
            token_budget_total=settings.context.max_tokens,
        ),
    )
    payload = envelope.model_dump(mode="json")
    if event_type:
        event_log.log_event(
            event_type=event_type,
            actor="agent",
            session_id=session_id,
            inputs={"goal": goal},
            outputs={
                "context_blocks": len(payload.get("compiled_prompt", {}).get("context_blocks", [])),
                "policy_manifest_count": len(
                    payload.get("manifests", {}).get("policy_manifest", [])
                ),
                "tool_manifest_count": len(payload.get("manifests", {}).get("tool_manifest", [])),
            },
            status="completed",
        )
    return payload


def _preview_resume_execution(
    *,
    graph,
    resume_from_existing: bool,
    resume_from_step: Optional[str],
    force_step: Optional[str],
) -> list[dict[str, str]]:
    rerun_set = OrchestratorRuntime.compute_resume_targets(
        graph,
        resume_from_existing=resume_from_existing,
        resume_from_step=resume_from_step,
        force_step=force_step,
    )
    completed: set[str] = set()
    rows: list[dict[str, str]] = []

    if resume_from_existing:
        for step in graph.steps:
            if step.status == "completed" and step.step_id not in rerun_set:
                completed.add(step.step_id)

    for step in graph.steps:
        if resume_from_existing and step.status == "completed" and step.step_id not in rerun_set:
            rows.append(
                {"step_id": step.step_id, "current": step.status, "action": "skip_completed"}
            )
            continue

        if any(dep not in completed for dep in step.dependencies):
            rows.append(
                {"step_id": step.step_id, "current": step.status, "action": "blocked_dependency"}
            )
            continue

        rows.append({"step_id": step.step_id, "current": step.status, "action": "run"})
        completed.add(step.step_id)

    return rows


def _run_workspace_git(workspace_path: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(workspace_path), *args],
        capture_output=True,
        text=True,
    )


def _workspace_candidate_commits(
    workspace_path: Path,
    *,
    base_ref: str,
    head: str,
) -> list[dict[str, str]]:
    if not base_ref or not head or base_ref == head:
        return []
    result = _run_workspace_git(
        workspace_path,
        ["log", "--reverse", "--format=%H%x1f%s%x1f%an%x1f%aI", f"{base_ref}..{head}"],
    )
    if result.returncode != 0:
        return []
    commits: list[dict[str, str]] = []
    for line in result.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 4:
            continue
        commits.append(
            {
                "commit": parts[0],
                "subject": parts[1],
                "author": parts[2],
                "authored_at": parts[3],
            }
        )
    return commits


def _workspace_status_payload(record) -> dict[str, Any]:
    payload = record.model_dump(mode="json")
    workspace_path = Path(record.workspace_path)
    path_exists = workspace_path.exists()
    workspace_kind = str(record.metadata.get("workspace_reason") or "unknown")
    merge_blockers: list[str] = []
    git_payload: dict[str, Any] = {
        "available": False,
        "clean": False,
        "head": "",
        "base_ref": record.base_ref,
        "status_short": [],
        "changed_files": [],
        "has_candidate_commit": False,
        "candidate_commits": [],
        "candidate_commit_count": 0,
        "merge_ready": False,
        "merge_blockers": merge_blockers,
    }

    if not path_exists:
        merge_blockers.append("path_missing")
    elif record.dry_run:
        merge_blockers.append("dry_run_workspace")
    else:
        head_result = _run_workspace_git(workspace_path, ["rev-parse", "HEAD"])
        status_result = _run_workspace_git(workspace_path, ["status", "--short"])
        if head_result.returncode != 0 or status_result.returncode != 0:
            merge_blockers.append("git_status_unavailable")
            git_payload["error"] = (head_result.stderr or status_result.stderr or "").strip()
        else:
            status_lines = [line for line in status_result.stdout.splitlines() if line.strip()]
            changed_files = [line[3:].strip() for line in status_lines if len(line) >= 4]
            head = head_result.stdout.strip()
            clean = not status_lines
            has_candidate_commit = bool(record.base_ref and head != record.base_ref)
            if not clean:
                merge_blockers.append("uncommitted_changes")
            if not has_candidate_commit:
                merge_blockers.append("no_candidate_commit")
            git_payload.update(
                {
                    "available": True,
                    "clean": clean,
                    "head": head,
                    "status_short": status_lines,
                    "changed_files": changed_files,
                    "has_candidate_commit": has_candidate_commit,
                    "candidate_commits": _workspace_candidate_commits(
                        workspace_path,
                        base_ref=record.base_ref,
                        head=head,
                    ),
                    "merge_ready": clean and has_candidate_commit,
                }
            )
            git_payload["candidate_commit_count"] = len(git_payload["candidate_commits"])

    return {
        **payload,
        "path_exists": path_exists,
        "workspace_kind": workspace_kind,
        "git": git_payload,
        "merge_ready": bool(git_payload["merge_ready"]),
        "merge_blockers": merge_blockers,
    }


def _workspace_promote_payload(
    record,
    *,
    apply: bool,
    require_review: bool = False,
    reviewed_by: str | None = None,
) -> dict[str, Any]:
    status_payload = _workspace_status_payload(record)
    blockers = list(status_payload.get("merge_blockers") or [])
    repo_root = Path(str(record.metadata.get("repo_root") or Path.cwd())).resolve()
    workspace_path = Path(record.workspace_path)
    head = str(status_payload.get("git", {}).get("head") or "")
    reviewer = str(reviewed_by or "").strip()
    if require_review and not reviewer:
        blockers.append("review_required")

    root_head = ""
    root_clean = False
    root_status_lines: list[str] = []
    if not repo_root.exists():
        blockers.append("repo_root_missing")
    else:
        root_head_result = _run_workspace_git(repo_root, ["rev-parse", "HEAD"])
        root_status_result = _run_workspace_git(repo_root, ["status", "--short"])
        if root_head_result.returncode != 0 or root_status_result.returncode != 0:
            blockers.append("repo_git_status_unavailable")
        else:
            root_head = root_head_result.stdout.strip()
            root_status_lines = [
                line for line in root_status_result.stdout.splitlines() if line.strip()
            ]
            root_clean = not root_status_lines
            if not root_clean:
                blockers.append("repo_uncommitted_changes")
            if record.base_ref and root_head != record.base_ref:
                blockers.append("repo_head_moved_from_workspace_base")

    payload: dict[str, Any] = {
        "task_graph_id": record.task_graph_id,
        "workspace_id": record.workspace_id,
        "workspace_path": str(workspace_path),
        "repo_root": str(repo_root),
        "base_ref": record.base_ref,
        "workspace_head": head,
        "repo_head": root_head,
        "repo_clean": root_clean,
        "repo_status_short": root_status_lines,
        "require_review": require_review,
        "reviewed_by": reviewer,
        "candidate_commits": status_payload.get("git", {}).get("candidate_commits", []),
        "candidate_commit_count": status_payload.get("git", {}).get("candidate_commit_count", 0),
        "merge_ready": not blockers and bool(head),
        "merge_blockers": list(dict.fromkeys(blockers)),
        "applied": False,
        "command": ["git", "-C", str(repo_root), "merge", "--ff-only", head] if head else [],
    }
    if not apply or payload["merge_blockers"]:
        return payload

    result = subprocess.run(
        payload["command"],
        capture_output=True,
        text=True,
    )
    payload.update(
        {
            "applied": result.returncode == 0,
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }
    )
    if result.returncode != 0:
        payload["merge_ready"] = False
        payload["merge_blockers"].append("git_merge_failed")
    return payload


def _task_db_paths(base_path: Path) -> tuple[Path, Path]:
    return (
        resolve_db_path(base_path, StateDatabase.WORK),
        resolve_db_path(base_path, StateDatabase.RUNTIME),
    )


def _task_policy_preview_payload(task_graph_id: str) -> dict[str, Any]:
    settings = _ensure_initialized()
    work_db_path, runtime_db_path = _task_db_paths(settings.paths.db_path)
    planner = TaskPlanner(work_db_path)
    graph = planner.load(task_graph_id)
    if graph is None:
        console.print(f"[red]Task graph not found:[/red] {task_graph_id}")
        raise typer.Exit(1)

    scope_risk, scope_intents = _policy_scope_for_graph(graph)
    all_bundles = load_active_policy_bundles(runtime_db_path)
    scoped_bundles = load_active_policy_bundles(
        runtime_db_path,
        risk_level=scope_risk or None,
        intents=scope_intents or None,
    )
    scoped_ids = {bundle.bundle_id for bundle in scoped_bundles}
    active_gates = sorted(
        {
            str(rule.then.requires_approval_gate)
            for bundle in scoped_bundles
            for rule in bundle.rules
            if rule.then.requires_approval_gate
        }
    )
    template_constraints = (
        graph.metadata.get("template_constraints", {}) if isinstance(graph.metadata, dict) else {}
    )
    required_gates = [
        str(item)
        for item in (
            template_constraints.get("required_approval_gates", [])
            if isinstance(template_constraints, dict)
            else []
        )
        if str(item).strip()
    ]
    missing_required_gates = sorted(gate for gate in required_gates if gate not in active_gates)

    payload = {
        "task_graph_id": graph.task_graph_id,
        "goal": graph.goal,
        "risk_level": scope_risk,
        "intents": list(scope_intents),
        "template_required_gates": required_gates,
        "active_approval_gates": active_gates,
        "missing_required_gates": missing_required_gates,
        "active_bundle_ids": sorted(scoped_ids),
        "bundles": [
            {
                "bundle_id": bundle.bundle_id,
                "priority": bundle.priority,
                "selected": bundle.bundle_id in scoped_ids,
                "rule_count": len(bundle.rules),
                "invariant_count": len(bundle.invariants),
                "proof_obligation_count": len(bundle.proof_obligations),
            }
            for bundle in all_bundles
        ],
    }

    get_event_log().log_event(
        event_type="tasks.policy.preview",
        actor="user",
        session_id=task_graph_id,
        inputs={
            "task_graph_id": task_graph_id,
            "risk_level": scope_risk,
            "intents": list(scope_intents),
        },
        outputs={
            "bundle_count": len(all_bundles),
            "active_count": len(scoped_ids),
            "missing_required_gate_count": len(missing_required_gates),
        },
        status="completed",
    )
    return payload


def _task_trace_status(status: str) -> AgentRunStatus:
    normalized = str(status or "").strip().lower()
    if normalized in {"completed", "planned", "approved", "running"}:
        return AgentRunStatus.COMPLETED
    if normalized == "blocked":
        return AgentRunStatus.PAUSED
    if normalized in {"cancelled", "canceled"}:
        return AgentRunStatus.CANCELLED
    return AgentRunStatus.FAILED


def _record_task_trace(
    *,
    settings: Settings,
    event_type: str,
    task_graph_id: str,
    goal: str,
    status: str,
    payload: dict[str, Any],
) -> str:
    task_run = TaskRun(
        task_id=task_graph_id,
        session_id=task_graph_id,
        runner_kind=AgentRunnerKind.TASK,
        status=_task_trace_status(status),
        goal=goal,
        cwd=str(Path.cwd()),
        metadata={
            "operator_command": event_type,
            "task_graph_id": task_graph_id,
        },
    )
    trace = AgentRunTraceStore(settings.paths.state_dir).create(
        task_run=task_run,
        events=[
            AgentRunTraceEvent(
                event_type=event_type,
                status=status,
                summary=goal,
                payload=payload,
                session_id=task_graph_id,
            )
        ],
        metadata={"source": "sb tasks operator command"},
    )
    return trace.trace_id


def _render_task_policy_preview(payload: dict[str, Any], *, json_out: bool) -> None:
    if json_out:
        console.print(JSON.from_data(payload))
        return

    scope_intents = [str(item) for item in payload.get("intents", [])]
    required_gates = [str(item) for item in payload.get("template_required_gates", [])]
    active_gates = [str(item) for item in payload.get("active_approval_gates", [])]
    console.print(
        f"[bold]Task graph:[/bold] {payload.get('task_graph_id')}\n"
        f"[bold]Risk:[/bold] {payload.get('risk_level') or '-'}\n"
        f"[bold]Intents:[/bold] {', '.join(scope_intents) if scope_intents else '-'}\n"
        f"[bold]Template gates:[/bold] {', '.join(required_gates) if required_gates else '-'}\n"
        f"[bold]Active gates:[/bold] {', '.join(active_gates) if active_gates else '-'}"
    )
    missing_required_gates = [
        str(item) for item in payload.get("missing_required_gates", []) if str(item)
    ]
    if missing_required_gates:
        console.print(
            f"[yellow]Missing required gates:[/yellow] {', '.join(missing_required_gates)}"
        )
    table = Table(title=f"Policy Bundles: {payload.get('task_graph_id')}")
    table.add_column("Bundle", style="cyan")
    table.add_column("Priority", style="magenta")
    table.add_column("Selected", style="green")
    table.add_column("Rules", style="white")
    table.add_column("Invariants", style="yellow")
    table.add_column("Obligations", style="white")
    for bundle in payload.get("bundles", []):
        if not isinstance(bundle, dict):
            continue
        table.add_row(
            str(bundle.get("bundle_id") or ""),
            str(bundle.get("priority") or ""),
            "yes" if bundle.get("selected") else "no",
            str(bundle.get("rule_count") or 0),
            str(bundle.get("invariant_count") or 0),
            str(bundle.get("proof_obligation_count") or 0),
        )
    console.print(table)


def _run_codified_drift_preflight(
    *,
    settings: Settings,
    event_log: EventLog,
    retriever: HybridRetriever,
    strict: bool,
) -> None:
    if not settings.codified_context.enabled or not settings.codified_context.drift_check_enabled:
        return

    strict_mode = strict or settings.codified_context.drift_strict
    service = CodifiedContextService(
        registry_path=settings.codified_context.registry_path,
        retriever=retriever,
        workspace_root=Path.cwd(),
    )
    detector = ContextDriftDetector(
        codified_context=service,
        event_log=event_log,
        workspace_root=Path.cwd(),
    )
    report = detector.detect(base_ref=settings.codified_context.drift_base_ref, strict=strict_mode)
    if not report.stale_subsystems:
        return

    stale_ids = ", ".join(item.subsystem_id for item in report.stale_subsystems)
    console.print(f"[yellow]Codified context drift warning:[/yellow] {stale_ids}")
    if strict_mode:
        console.print("[red]Strict mode enabled. Fix subsystem specs before continuing.[/red]")
        raise typer.Exit(1)


def _execute_task_graph(
    *,
    task_graph_id: str,
    trace_event_type: str,
    yes: bool,
    approve_plan: bool,
    compiled_controls: bool,
    permission_mode: Optional[str],
    resume_from_existing: bool,
    resume_from_step: Optional[str],
    force_step: Optional[str],
    enforce_template_gates: bool,
    strict: bool = False,
    dry_run: bool = False,
) -> None:
    if resume_from_step and force_step:
        console.print("[red]Use either --from-step or --force-step, not both.[/red]")
        raise typer.Exit(1)
    if force_step and not resume_from_existing:
        console.print("[red]--force-step is only valid with resume mode.[/red]")
        raise typer.Exit(1)

    settings = _ensure_initialized()
    work_db_path, runtime_db_path = _task_db_paths(settings.paths.db_path)
    event_log = get_event_log()
    retriever = get_retriever()
    _run_codified_drift_preflight(
        settings=settings,
        event_log=event_log,
        retriever=retriever,
        strict=strict,
    )
    planner = TaskPlanner(work_db_path)
    graph_snapshot = planner.load(task_graph_id)
    if graph_snapshot is None:
        console.print(f"[red]Task graph not found:[/red] {task_graph_id}")
        raise typer.Exit(1)
    if dry_run:
        try:
            preview = _preview_resume_execution(
                graph=graph_snapshot,
                resume_from_existing=resume_from_existing,
                resume_from_step=resume_from_step,
                force_step=force_step,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        table = Table(title=f"Resume Dry-Run: {task_graph_id}")
        table.add_column("Step", style="cyan")
        table.add_column("Current", style="magenta")
        table.add_column("Action", style="green")
        for row in preview:
            table.add_row(row["step_id"], row["current"], row["action"])
        console.print(table)
        event_log.log_event(
            event_type="tasks.resume.dry_run",
            actor="user",
            session_id=task_graph_id,
            inputs={
                "task_graph_id": task_graph_id,
                "resume_from_existing": resume_from_existing,
                "resume_from_step": resume_from_step,
                "force_step": force_step,
            },
            outputs={"preview_steps": preview},
            status="completed",
        )
        trace_payload = {
            "task_graph_id": task_graph_id,
            "goal": graph_snapshot.goal,
            "status": "dry_run",
            "preview_steps": preview,
        }
        trace_id = _record_task_trace(
            settings=settings,
            event_type="tasks.resume.dry_run",
            task_graph_id=task_graph_id,
            goal=graph_snapshot.goal,
            status="completed",
            payload=trace_payload,
        )
        console.print(f"[dim]Trace:[/dim] {trace_id}")
        return
    plan_artifact = planner.get_plan_artifact(task_graph_id)
    if plan_artifact and str(plan_artifact.get("status")) == "planned":
        if not approve_plan:
            console.print(
                "[red]Plan approval required.[/red] Re-run with [cyan]--approve-plan[/cyan] or "
                "[cyan]sb tasks approve <task_graph_id>[/cyan]."
            )
            raise typer.Exit(1)
        planner.approve_plan(task_graph_id)
        event_log.log_event(
            event_type="tasks.plan.approve",
            actor="user",
            session_id=task_graph_id,
            inputs={"task_graph_id": task_graph_id},
            outputs={"status": "approved"},
            status="completed",
        )
    registry = AdapterRegistry(
        vault_path=settings.paths.vault,
        retriever=retriever,
        graph_store=get_graph_store(),
        decision_catalog=get_decision_catalog(),
        vector_store=get_vector_store(),
        file_hash_store=get_file_hash_store(),
        event_log=event_log,
    )
    policy = GuardrailPolicy()
    mode, merged_rules = _resolve_permission_mode_and_rules(permission_mode, policy, settings)
    scope_risk, scope_intents = _policy_scope_for_graph(graph_snapshot)
    bundles = load_active_policy_bundles(
        runtime_db_path,
        risk_level=scope_risk or None,
        intents=scope_intents or None,
    )
    bundles = _apply_template_gate_enforcement(
        bundles,
        graph=graph_snapshot,
        enabled=enforce_template_gates,
    )
    bundle_evaluator = PolicyBundleEvaluator(bundles=bundles) if bundles else None
    policy_engine = PolicyEngine(
        allowlist=policy.allowed_capabilities,
        deny_terms=policy.blocked_terms,
        mode=mode,
        rules=merged_rules,
        read_only_default=policy.read_only_default,
        bundle_evaluator=bundle_evaluator,
    )
    gateway = ActionGateway(
        registry=registry,
        event_log=event_log,
        allowlist=policy.allowed_capabilities,
        read_only_default=policy.read_only_default,
        policy_engine=policy_engine,
        approval_store=ApprovalStore(runtime_db_path),
        consent_store=get_consent_store(),
        sensitive_capabilities=policy.sensitive_capabilities,
    )
    compiled_envelope: dict[str, Any] | None = None
    if compiled_controls:
        try:
            compiled_envelope = _compile_runtime_envelope_for_task_goal(
                goal=graph_snapshot.goal,
                settings=settings,
                retriever=retriever,
                event_log=event_log,
                registry=registry,
                policy=policy,
                session_id=task_graph_id,
                bundle_evaluator=bundle_evaluator,
            )
        except Exception as exc:
            console.print(
                f"[yellow]Compiled controls unavailable, continuing without them:[/yellow] {exc}"
            )
            event_log.log_event(
                event_type="tasks.run.compile_controls.failed",
                actor="agent",
                session_id=task_graph_id,
                inputs={"task_graph_id": task_graph_id},
                outputs={"error": str(exc)},
                status="failed",
            )
    runtime = OrchestratorRuntime(
        planner=planner,
        gateway=gateway,
        event_log=event_log,
        budget_policy=BudgetPolicy(max_steps=20, max_latency_ms=30000, max_tool_calls=50),
        action_cache=ActionCache(work_db_path, ttl_seconds=300),
        a2a_bus=get_a2a_bus(),
        trace_store=get_trace_store(),
    )
    try:
        graph = runtime.run(
            task_graph_id=task_graph_id,
            yes=yes,
            session_id=task_graph_id,
            compiled_envelope=compiled_envelope,
            resume_from_existing=resume_from_existing,
            resume_from_step=resume_from_step,
            force_step=force_step,
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]Run status:[/green] {graph.status}")
    for step in graph.steps:
        console.print(f"- {step.step_id}: {step.status}")
    trace_payload = {
        "task_graph_id": graph.task_graph_id,
        "goal": graph.goal,
        "status": graph.status,
        "steps": [
            {
                "step_id": step.step_id,
                "status": step.status,
                "title": step.title,
                "write_action": step.write_action,
            }
            for step in graph.steps
        ],
    }
    trace_id = _record_task_trace(
        settings=settings,
        event_type=trace_event_type,
        task_graph_id=graph.task_graph_id,
        goal=graph.goal,
        status=graph.status,
        payload=trace_payload,
    )
    console.print(f"[dim]Trace:[/dim] {trace_id}")
    if graph.status == "completed":
        planner.mark_executed(task_graph_id)


# ---------- command registration ----------


def register(
    tasks_app: typer.Typer,
    app: typer.Typer,
    policy_app: typer.Typer | None = None,
) -> None:
    """Register tasks sub-commands and top-level aliases."""
    workspace_app = typer.Typer(help="Task workspace / worktree lifecycle.")
    tasks_app.add_typer(workspace_app, name="workspace")
    task_app = typer.Typer(help="Singular task workstream shortcuts.")
    app.add_typer(task_app, name="task")

    @workspace_app.command("prepare")
    def task_workspace_prepare(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        permission_mode: str = typer.Option("ask", "--permission-mode"),
        sandbox_mode: str = typer.Option("workspace-write", "--sandbox-mode"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Prepare or reuse an isolated workspace for a task graph."""
        settings = _ensure_initialized()
        manager = TaskWorkspaceManager(
            repo_root=Path.cwd(),
            db_path=settings.paths.db_path,
            event_log=get_event_log(),
        )
        try:
            record = manager.prepare(
                task_graph_id=task_graph_id,
                permission_mode=permission_mode,
                sandbox_mode=sandbox_mode,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        payload = record.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Workspace ready:[/green] {record.workspace_id}\n"
            f"[bold]Task graph:[/bold] {record.task_graph_id}\n"
            f"[bold]Path:[/bold] {record.workspace_path}\n"
            f"[bold]Dry run:[/bold] {'yes' if record.dry_run else 'no'}\n"
            f"[bold]Sandbox mode:[/bold] {record.sandbox_mode}"
        )

    @workspace_app.command("show")
    def task_workspace_show(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show the active workspace for a task graph."""
        settings = _ensure_initialized()
        manager = TaskWorkspaceManager(
            repo_root=Path.cwd(),
            db_path=settings.paths.db_path,
            event_log=get_event_log(),
        )
        record = manager.get(task_graph_id=task_graph_id)
        if record is None:
            console.print(f"[red]No active task workspace found:[/red] {task_graph_id}")
            raise typer.Exit(1)
        payload = record.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @workspace_app.command("list")
    def task_workspace_list(
        active_only: bool = typer.Option(False, "--active-only"),
        limit: int = typer.Option(100, "--limit", min=1, max=500),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List task workspaces."""
        settings = _ensure_initialized()
        manager = TaskWorkspaceManager(
            repo_root=Path.cwd(),
            db_path=settings.paths.db_path,
            event_log=get_event_log(),
        )
        records = manager.list(active_only=active_only, limit=limit)
        payload = {
            "count": len(records),
            "workspaces": [row.model_dump(mode="json") for row in records],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not records:
            console.print("[dim]No task workspaces found.[/dim]")
            return
        table = Table(title="Task Workspaces")
        table.add_column("Task Graph", style="cyan")
        table.add_column("Workspace", style="magenta")
        table.add_column("Status", style="green")
        table.add_column("Dry Run", style="yellow")
        table.add_column("Path", style="white")
        for row in records:
            table.add_row(
                row.task_graph_id,
                row.workspace_id,
                row.status,
                "yes" if row.dry_run else "no",
                str(row.workspace_path),
            )
        console.print(table)

    @workspace_app.command("status")
    def task_workspace_status(
        task_graph_id: Optional[str] = typer.Argument(
            None, help="Task graph id returned by tasks plan; omit to summarize workspaces"
        ),
        active_only: bool = typer.Option(False, "--active-only"),
        limit: int = typer.Option(100, "--limit", min=1, max=500),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Report workspace path, git cleanliness, and merge readiness."""
        settings = _ensure_initialized()
        manager = TaskWorkspaceManager(
            repo_root=Path.cwd(),
            db_path=settings.paths.db_path,
            event_log=get_event_log(),
        )
        if task_graph_id:
            record = manager.get(task_graph_id=task_graph_id)
            if record is None:
                console.print(f"[red]No active task workspace found:[/red] {task_graph_id}")
                raise typer.Exit(1)
            payload = _workspace_status_payload(record)
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
                return
            console.print(
                f"[bold]Task graph:[/bold] {payload['task_graph_id']}\n"
                f"[bold]Workspace:[/bold] {payload['workspace_id']}\n"
                f"[bold]Path:[/bold] {payload['workspace_path']}\n"
                f"[bold]Path exists:[/bold] {'yes' if payload['path_exists'] else 'no'}\n"
                f"[bold]Git clean:[/bold] {'yes' if payload['git']['clean'] else 'no'}\n"
                f"[bold]Merge ready:[/bold] {'yes' if payload['merge_ready'] else 'no'}"
            )
            if payload["merge_blockers"]:
                console.print("[yellow]Blockers:[/yellow] " + ", ".join(payload["merge_blockers"]))
            return

        records = manager.list(active_only=active_only, limit=limit)
        workspaces = [_workspace_status_payload(row) for row in records]
        payload = {
            "count": len(workspaces),
            "merge_ready_count": sum(1 for row in workspaces if row["merge_ready"]),
            "workspaces": workspaces,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not workspaces:
            console.print("[dim]No task workspaces found.[/dim]")
            return
        table = Table(title="Task Workspace Status")
        table.add_column("Task Graph", style="cyan")
        table.add_column("Workspace", style="magenta")
        table.add_column("State", style="green")
        table.add_column("Git", style="yellow")
        table.add_column("Merge Ready", style="white")
        table.add_column("Blockers", style="red")
        for row in workspaces:
            table.add_row(
                row["task_graph_id"],
                row["workspace_id"],
                row["status"],
                "clean" if row["git"]["clean"] else "dirty",
                "yes" if row["merge_ready"] else "no",
                ", ".join(row["merge_blockers"]) or "-",
            )
        console.print(table)

    @workspace_app.command("promote")
    def task_workspace_promote(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        apply: bool = typer.Option(False, "--apply", help="Fast-forward merge the candidate"),
        yes: bool = typer.Option(False, "--yes", "-y", help="Required with --apply"),
        require_review: bool = typer.Option(
            False,
            "--require-review",
            help="Require --reviewed-by before promotion is considered ready.",
        ),
        reviewed_by: Optional[str] = typer.Option(
            None,
            "--reviewed-by",
            help="Reviewer identity recorded with a reviewed promotion.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Dry-run or apply a safe fast-forward merge from a task worktree."""
        settings = _ensure_initialized()
        manager = TaskWorkspaceManager(
            repo_root=Path.cwd(),
            db_path=settings.paths.db_path,
            event_log=get_event_log(),
        )
        record = manager.get(task_graph_id=task_graph_id)
        if record is None:
            console.print(f"[red]No active task workspace found:[/red] {task_graph_id}")
            raise typer.Exit(1)
        if apply and not yes:
            console.print("[red]Refusing to promote without --yes.[/red]")
            raise typer.Exit(1)
        payload = _workspace_promote_payload(
            record,
            apply=apply,
            require_review=require_review,
            reviewed_by=reviewed_by,
        )
        manager.store.record_event(
            workspace_id=record.workspace_id,
            task_graph_id=record.task_graph_id,
            event_type="promoted" if payload.get("applied") else "promote_checked",
            payload=payload,
        )
        get_event_log().log_event(
            event_type="task.workspace.promote",
            actor="user",
            session_id=record.task_graph_id,
            inputs={
                "task_graph_id": task_graph_id,
                "workspace_id": record.workspace_id,
                "apply": apply,
            },
            outputs={
                "applied": payload.get("applied"),
                "merge_ready": payload.get("merge_ready"),
                "merge_blockers": payload.get("merge_blockers"),
            },
            status="completed" if not payload.get("merge_blockers") else "blocked",
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if apply and not payload.get("applied"):
                raise typer.Exit(1)
            return
        if payload.get("applied"):
            console.print(f"[green]Workspace promoted:[/green] {record.workspace_id}")
            return
        if payload.get("merge_blockers"):
            console.print(
                "[yellow]Promotion blocked:[/yellow] " + ", ".join(payload["merge_blockers"])
            )
            if apply:
                raise typer.Exit(1)
            return
        console.print("[green]Promotion ready.[/green]")
        console.print("Run again with `--apply --yes` to fast-forward merge.")

    @workspace_app.command("cleanup")
    def task_workspace_cleanup(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Release and remove the active workspace for a task graph."""
        settings = _ensure_initialized()
        manager = TaskWorkspaceManager(
            repo_root=Path.cwd(),
            db_path=settings.paths.db_path,
            event_log=get_event_log(),
        )
        result = manager.cleanup(task_graph_id=task_graph_id)
        payload = result.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if result.status in {"leaked"}:
                raise typer.Exit(1)
            return
        if result.status == "not_found":
            console.print(f"[yellow]{result.detail}[/yellow]")
            return
        if result.status == "leaked":
            console.print(f"[red]Workspace cleanup failed:[/red] {result.detail}")
            raise typer.Exit(1)
        console.print(
            f"[green]Workspace cleanup status:[/green] {result.status}\n"
            f"[bold]Path:[/bold] {result.cleaned_path or '-'}"
        )

    def _start_task_workstream(
        *,
        goal: str,
        worktree: bool,
        permission_mode: str,
        sandbox_mode: str,
        json_out: bool,
    ) -> None:
        settings = _ensure_initialized()
        work_db_path, _ = _task_db_paths(settings.paths.db_path)
        _run_codified_drift_preflight(
            settings=settings,
            event_log=get_event_log(),
            retriever=get_retriever(),
            strict=False,
        )
        planner = TaskPlanner(work_db_path)
        graph = planner.plan(goal)
        workspace_payload: dict[str, Any] | None = None
        if worktree:
            manager = TaskWorkspaceManager(
                repo_root=Path.cwd(),
                db_path=settings.paths.db_path,
                event_log=get_event_log(),
            )
            workspace = manager.prepare(
                task_graph_id=graph.task_graph_id,
                permission_mode=permission_mode,
                sandbox_mode=sandbox_mode,
            )
            workspace_payload = workspace.model_dump(mode="json")

        payload = {
            "task_graph_id": graph.task_graph_id,
            "goal": graph.goal,
            "risk_level": graph.risk_level,
            "status": graph.status,
            "verification_plan": graph.metadata.get("verification_plan", {}),
            "workspace": workspace_payload,
        }
        payload["trace_id"] = _record_task_trace(
            settings=settings,
            event_type="tasks.start",
            task_graph_id=graph.task_graph_id,
            goal=graph.goal,
            status=graph.status,
            payload=payload,
        )
        get_event_log().log_event(
            event_type="tasks.start",
            actor="user",
            session_id=graph.task_graph_id,
            inputs={"goal": goal, "worktree": worktree},
            outputs={
                "task_graph_id": graph.task_graph_id,
                "workspace_id": (workspace_payload or {}).get("workspace_id"),
            },
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Task graph:[/green] {graph.task_graph_id} (risk={graph.risk_level})")
        if workspace_payload:
            console.print(
                f"[green]Workspace ready:[/green] {workspace_payload.get('workspace_id')}\n"
                f"[bold]Path:[/bold] {workspace_payload.get('workspace_path')}"
            )
        else:
            console.print("[dim]No worktree requested.[/dim]")

    @tasks_app.command("start")
    def tasks_start(
        goal: str = typer.Argument(..., help="Goal to plan and optionally isolate"),
        worktree: bool = typer.Option(False, "--worktree/--no-worktree"),
        permission_mode: str = typer.Option("ask", "--permission-mode"),
        sandbox_mode: str = typer.Option("workspace-write", "--sandbox-mode"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Start a task workstream, optionally preparing an isolated workspace."""
        _start_task_workstream(
            goal=goal,
            worktree=worktree,
            permission_mode=permission_mode,
            sandbox_mode=sandbox_mode,
            json_out=json_out,
        )

    @task_app.command("start")
    def task_start_alias(
        goal: str = typer.Argument(..., help="Goal to plan and optionally isolate"),
        worktree: bool = typer.Option(False, "--worktree/--no-worktree"),
        permission_mode: str = typer.Option("ask", "--permission-mode"),
        sandbox_mode: str = typer.Option("workspace-write", "--sandbox-mode"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Shortcut for `sb tasks start`."""
        _start_task_workstream(
            goal=goal,
            worktree=worktree,
            permission_mode=permission_mode,
            sandbox_mode=sandbox_mode,
            json_out=json_out,
        )

    @tasks_app.command("plan")
    def tasks_plan(
        goal: str = typer.Argument(..., help="Goal to plan into a task graph"),
        delegate_step: list[str] = typer.Option(
            None,
            "--delegate-step",
            help="Route selected step_id via a2a_delegate capability (repeatable).",
        ),
        a2a_to_agent: Optional[str] = typer.Option(None, "--a2a-to-agent"),
        a2a_via: Optional[str] = typer.Option(None, "--a2a-via"),
        a2a_agent_card: Optional[str] = typer.Option(None, "--a2a-agent-card"),
        a2a_model: str = typer.Option("gemini-2.0-flash", "--a2a-model"),
        a2a_payload_json: Optional[str] = typer.Option(None, "--a2a-payload-json"),
        strict: bool = typer.Option(
            False, "--strict", help="Block if codified-context drift is detected"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Plan a deterministic task graph."""
        delegate_steps = list(delegate_step or [])
        settings = _ensure_initialized()
        work_db_path, _ = _task_db_paths(settings.paths.db_path)
        _run_codified_drift_preflight(
            settings=settings,
            event_log=get_event_log(),
            retriever=get_retriever(),
            strict=strict,
        )
        planner = TaskPlanner(work_db_path)
        graph = planner.plan(goal)
        changed = False

        if a2a_via is not None:
            a2a_via = a2a_via.strip().lower()
            if a2a_via not in {"local", "adk"}:
                console.print("[red]Invalid --a2a-via:[/red] use local or adk.")
                raise typer.Exit(1)
        if a2a_via == "adk" and not a2a_agent_card:
            console.print("[red]--a2a-agent-card is required when --a2a-via=adk.[/red]")
            raise typer.Exit(1)

        a2a_payload: dict[str, Any] = {}
        if a2a_payload_json is not None:
            try:
                parsed_payload = json.loads(a2a_payload_json)
                if not isinstance(parsed_payload, dict):
                    raise ValueError("a2a_payload_json must be a JSON object")
                a2a_payload = parsed_payload
            except (json.JSONDecodeError, ValueError) as exc:
                console.print(f"[red]Invalid --a2a-payload-json:[/red] {exc}")
                raise typer.Exit(1)

        if delegate_steps:
            step_map = {step.step_id: step for step in graph.steps}
            missing = [step_id for step_id in delegate_steps if step_id not in step_map]
            if missing:
                console.print(
                    f"[red]Unknown --delegate-step values:[/red] {', '.join(sorted(set(missing)))}"
                )
                raise typer.Exit(1)
            for step_id in delegate_steps:
                step_map[step_id].tool_requirements = ["a2a_delegate"]
            changed = True

        if any(
            value is not None for value in (a2a_to_agent, a2a_via, a2a_agent_card, a2a_payload_json)
        ):
            cfg = dict(graph.metadata.get("a2a_delegate", {}))
            if a2a_to_agent:
                cfg["to_agent"] = a2a_to_agent
            if a2a_via:
                cfg["via"] = a2a_via
            if a2a_agent_card:
                cfg["agent_card"] = a2a_agent_card
            if a2a_model and (a2a_via == "adk" or a2a_agent_card):
                cfg["model"] = a2a_model
            if a2a_payload:
                existing_payload = cfg.get("payload")
                if isinstance(existing_payload, dict):
                    merged_payload = dict(existing_payload)
                    merged_payload.update(a2a_payload)
                    cfg["payload"] = merged_payload
                else:
                    cfg["payload"] = a2a_payload
            graph.metadata["a2a_delegate"] = cfg
            changed = True

        if changed:
            planner.replace_graph(graph, sync_plan_artifact=True)
            graph = planner.load(graph.task_graph_id) or graph

        plan_artifact = planner.get_plan_artifact(graph.task_graph_id)
        get_event_log().log_event(
            event_type="tasks.plan",
            actor="user",
            inputs={
                "goal": goal,
                "delegate_steps": delegate_steps,
                "a2a_to_agent": a2a_to_agent,
                "a2a_via": a2a_via,
                "a2a_agent_card": a2a_agent_card,
                "a2a_payload_configured": bool(a2a_payload),
                "strict": strict,
            },
            outputs={
                "task_graph_id": graph.task_graph_id,
                "step_count": len(graph.steps),
                "plan_status": (plan_artifact or {}).get("status", "planned"),
                "a2a_delegate_configured": "a2a_delegate" in graph.metadata,
            },
            status="completed",
        )
        payload = graph.model_dump(mode="json")
        payload["plan_artifact"] = plan_artifact
        payload["trace_id"] = _record_task_trace(
            settings=settings,
            event_type="tasks.plan",
            task_graph_id=graph.task_graph_id,
            goal=graph.goal,
            status=graph.status,
            payload=payload,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Task graph:[/green] {graph.task_graph_id} (risk={graph.risk_level})")
        console.print(
            f"[dim]Plan artifact:[/dim] id={graph.task_graph_id} status={(plan_artifact or {}).get('status', 'planned')}"  # noqa: E501
        )
        for step in graph.steps:
            deps = f" deps={','.join(step.dependencies)}" if step.dependencies else ""
            write = " [write]" if step.write_action else ""
            console.print(f"- {step.step_id}: {step.title}{deps}{write}")

    @tasks_app.command("classify")
    def tasks_classify(
        goal: str = typer.Argument(..., help="Goal text to classify into intent and risk"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Classify intent and risk tier for deterministic planning."""
        classifier = IntentRiskClassifier()
        assessment = classifier.classify(goal)
        payload = {"goal": goal, **assessment.model_dump(mode="json")}
        get_event_log().log_event(
            event_type="tasks.classify",
            actor="user",
            inputs={"goal": goal},
            outputs={
                "intent": assessment.intent,
                "template_id": assessment.template_id,
                "risk_level": assessment.risk_level,
                "confidence": assessment.confidence,
                "signal_count": len(assessment.signals),
            },
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        table = Table(title="Intent/Risk Classification")
        table.add_column("Field", style="cyan")
        table.add_column("Value", style="white")
        table.add_row("goal", goal)
        table.add_row("intent", assessment.intent)
        table.add_row("template_id", assessment.template_id)
        table.add_row("risk_level", assessment.risk_level)
        table.add_row("confidence", str(assessment.confidence))
        table.add_row("signals", ", ".join(assessment.signals) if assessment.signals else "-")
        console.print(table)

    @tasks_app.command("templates")
    def tasks_templates(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List deterministic task templates and risk-tier constraints."""
        entries = list_task_templates()
        payload = {
            "count": len(entries),
            "templates": [
                {
                    "template_id": entry.template_id,
                    "intent": entry.intent,
                    "description": entry.description,
                    "required_approval_by_risk": {
                        str(level): list(gates)
                        for level, gates in entry.required_approval_by_risk.items()
                    },
                    "proof_obligations": list(entry.proof_obligations),
                }
                for entry in entries
            ],
        }
        get_event_log().log_event(
            event_type="tasks.templates.list",
            actor="user",
            inputs={},
            outputs={"count": len(entries)},
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        table = Table(title="Task Templates")
        table.add_column("Template", style="cyan")
        table.add_column("Intent", style="magenta")
        table.add_column("Approval Gates", style="green")
        table.add_column("Proof Obligations", style="yellow")
        table.add_column("Description", style="white")
        for entry in entries:
            gate_parts = []
            for level, gates in entry.required_approval_by_risk.items():
                gate_parts.append(f"{level}:{','.join(gates) if gates else '-'}")
            gates_text = "; ".join(gate_parts) if gate_parts else "-"
            obligations = ", ".join(entry.proof_obligations) if entry.proof_obligations else "-"
            table.add_row(
                entry.template_id, entry.intent, gates_text, obligations, entry.description
            )
        console.print(table)

    @tasks_app.command("run")
    def tasks_run(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        yes: bool = typer.Option(False, "--yes", "-y", help="Allow write actions"),
        approve_plan: bool = typer.Option(False, "--approve-plan"),
        compiled_controls: bool = typer.Option(True, "--compiled-controls/--no-compiled-controls"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        enforce_template_gates: bool = typer.Option(
            False, "--enforce-template-gates/--no-enforce-template-gates"
        ),
        strict: bool = typer.Option(
            False, "--strict", help="Block if codified-context drift is detected"
        ),
    ):
        """Execute a planned task graph via governed action gateway."""
        _execute_task_graph(
            task_graph_id=task_graph_id,
            trace_event_type="tasks.run",
            yes=yes,
            approve_plan=approve_plan,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode,
            resume_from_existing=False,
            resume_from_step=None,
            force_step=None,
            enforce_template_gates=enforce_template_gates,
            strict=strict,
            dry_run=False,
        )

    @tasks_app.command("act")
    def tasks_act(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        yes: bool = typer.Option(False, "--yes", "-y", help="Allow write actions"),
        approve_plan: bool = typer.Option(False, "--approve-plan"),
        compiled_controls: bool = typer.Option(True, "--compiled-controls/--no-compiled-controls"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        enforce_template_gates: bool = typer.Option(
            False, "--enforce-template-gates/--no-enforce-template-gates"
        ),
        strict: bool = typer.Option(
            False, "--strict", help="Block if codified-context drift is detected"
        ),
    ):
        """Alias for `sb tasks run` using the plan/act vocabulary."""
        _execute_task_graph(
            task_graph_id=task_graph_id,
            trace_event_type="tasks.act",
            yes=yes,
            approve_plan=approve_plan,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode,
            resume_from_existing=False,
            resume_from_step=None,
            force_step=None,
            enforce_template_gates=enforce_template_gates,
            strict=strict,
            dry_run=False,
        )

    @tasks_app.command("resume")
    def tasks_resume(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        yes: bool = typer.Option(False, "--yes", "-y", help="Allow write actions"),
        approve_plan: bool = typer.Option(False, "--approve-plan"),
        compiled_controls: bool = typer.Option(True, "--compiled-controls/--no-compiled-controls"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        from_step: Optional[str] = typer.Option(None, "--from-step"),
        force_step: Optional[str] = typer.Option(None, "--force-step"),
        dry_run: bool = typer.Option(False, "--dry-run"),
        enforce_template_gates: bool = typer.Option(
            False, "--enforce-template-gates/--no-enforce-template-gates"
        ),
        strict: bool = typer.Option(
            False, "--strict", help="Block if codified-context drift is detected"
        ),
    ):
        """Resume from pending/blocked/failed steps without rerunning completed steps."""
        _execute_task_graph(
            task_graph_id=task_graph_id,
            trace_event_type="tasks.resume",
            yes=yes,
            approve_plan=approve_plan,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode,
            resume_from_existing=True,
            resume_from_step=from_step,
            force_step=force_step,
            enforce_template_gates=enforce_template_gates,
            strict=strict,
            dry_run=dry_run,
        )

    @tasks_app.command("approve")
    def tasks_approve(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
    ):
        """Approve a plan artifact so it can be executed."""
        settings = _ensure_initialized()
        work_db_path, _ = _task_db_paths(settings.paths.db_path)
        planner = TaskPlanner(work_db_path)
        artifact = planner.get_plan_artifact(task_graph_id)
        if artifact is None:
            console.print(f"[red]Plan artifact not found:[/red] {task_graph_id}")
            raise typer.Exit(1)
        changed = planner.approve_plan(task_graph_id)
        if changed:
            get_event_log().log_event(
                event_type="tasks.plan.approve",
                actor="user",
                session_id=task_graph_id,
                inputs={"task_graph_id": task_graph_id},
                outputs={"status": "approved"},
                status="completed",
            )
            console.print(f"[green]Plan approved:[/green] {task_graph_id}")
            return
        console.print(f"[yellow]Plan already approved/executed:[/yellow] {task_graph_id}")

    @tasks_app.command("status")
    def tasks_status(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show task graph execution status and plan artifact lifecycle state."""
        settings = _ensure_initialized()
        work_db_path, _ = _task_db_paths(settings.paths.db_path)
        planner = TaskPlanner(work_db_path)
        graph = planner.load(task_graph_id)
        if graph is None:
            console.print(f"[red]Task graph not found:[/red] {task_graph_id}")
            raise typer.Exit(1)

        artifact = planner.get_plan_artifact(task_graph_id)
        steps_payload: list[dict[str, Any]] = []
        for step in graph.steps:
            row: dict[str, Any] = {
                "step_id": step.step_id,
                "title": step.title,
                "status": step.status,
                "write_action": step.write_action,
                "dependencies": step.dependencies,
            }
            if "a2a_delegate" in step.tool_requirements:
                row["a2a_delegate"] = OrchestratorRuntime._resolve_a2a_delegate_config(
                    graph,
                    step.step_id,
                )
            steps_payload.append(row)
        payload = {
            "task_graph_id": graph.task_graph_id,
            "goal": graph.goal,
            "risk_level": graph.risk_level,
            "metadata": graph.metadata,
            "status": graph.status,
            "created_at": graph.created_at,
            "steps": steps_payload,
            "plan_artifact": artifact,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print(
            f"[bold]Task graph:[/bold] {graph.task_graph_id}\n"
            f"[bold]Goal:[/bold] {graph.goal}\n"
            f"[bold]Risk:[/bold] {graph.risk_level}\n"
            f"[bold]Status:[/bold] {graph.status}"
        )
        if graph.metadata:
            intent = graph.metadata.get("intent")
            template_id = graph.metadata.get("template_id")
            confidence = graph.metadata.get("intent_confidence")
            if intent or template_id:
                console.print(
                    f"[bold]Intent:[/bold] {intent or '-'}  "
                    f"[bold]Template:[/bold] {template_id or '-'}  "
                    f"[bold]Confidence:[/bold] {confidence if confidence is not None else '-'}"
                )
        if artifact:
            console.print(
                f"[bold]Plan artifact:[/bold] {artifact.get('status')} "
                f"(approved_at={artifact.get('approved_at')}, executed_at={artifact.get('executed_at')})"  # noqa: E501
            )
        table = Table(title="Task Steps")
        table.add_column("Step", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Write", style="magenta")
        table.add_column("Title", style="white")
        for step in graph.steps:
            table.add_row(
                step.step_id, step.status, "yes" if step.write_action else "no", step.title
            )
        console.print(table)

    @tasks_app.command("policy")
    def tasks_policy(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Preview active policy bundles selected for this task graph's intent/risk scope."""
        _render_task_policy_preview(
            _task_policy_preview_payload(task_graph_id),
            json_out=json_out,
        )

    if policy_app is not None:

        @policy_app.command("preview")
        def policy_preview_alias(
            task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
            json_out: bool = typer.Option(False, "--json", help="Output JSON"),
        ) -> None:
            """Preview task-graph policy bundles (`sb policy <task_graph_id>` also works)."""
            _render_task_policy_preview(
                _task_policy_preview_payload(task_graph_id),
                json_out=json_out,
            )

    @tasks_app.command("explain")
    def tasks_explain(
        task_graph_id: str = typer.Argument(..., help="Task graph id returned by tasks plan"),
        yes: bool = typer.Option(False, "--yes", "-y"),
        compiled_controls: bool = typer.Option(True, "--compiled-controls/--no-compiled-controls"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        next_only: bool = typer.Option(False, "--next-only"),
        enforce_template_gates: bool = typer.Option(
            False, "--enforce-template-gates/--no-enforce-template-gates"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Explain why each task step is runnable or blocked."""
        settings = _ensure_initialized()
        work_db_path, runtime_db_path = _task_db_paths(settings.paths.db_path)
        planner = TaskPlanner(work_db_path)
        graph = planner.load(task_graph_id)
        if graph is None:
            console.print(f"[red]Task graph not found:[/red] {task_graph_id}")
            raise typer.Exit(1)

        event_log = get_event_log()
        retriever = get_retriever()
        registry = AdapterRegistry(
            vault_path=settings.paths.vault,
            retriever=retriever,
            graph_store=get_graph_store(),
            decision_catalog=get_decision_catalog(),
            vector_store=get_vector_store(),
            file_hash_store=get_file_hash_store(),
            event_log=event_log,
        )
        policy = GuardrailPolicy()
        mode, merged_rules = _resolve_permission_mode_and_rules(permission_mode, policy, settings)
        scope_risk, scope_intents = _policy_scope_for_graph(graph)
        bundles = load_active_policy_bundles(
            runtime_db_path,
            risk_level=scope_risk or None,
            intents=scope_intents or None,
        )
        bundles = _apply_template_gate_enforcement(
            bundles,
            graph=graph,
            enabled=enforce_template_gates,
        )
        bundle_evaluator = PolicyBundleEvaluator(bundles=bundles) if bundles else None
        policy_engine = PolicyEngine(
            allowlist=policy.allowed_capabilities,
            deny_terms=policy.blocked_terms,
            mode=mode,
            rules=merged_rules,
            read_only_default=policy.read_only_default,
            bundle_evaluator=bundle_evaluator,
        )
        approval_store = ApprovalStore(runtime_db_path)

        allowed_tools: set[str] = set()
        if compiled_controls:
            try:
                compiled = _compile_runtime_envelope_for_task_goal(
                    goal=graph.goal,
                    settings=settings,
                    retriever=retriever,
                    event_log=event_log,
                    registry=registry,
                    policy=policy,
                    session_id=task_graph_id,
                    bundle_evaluator=bundle_evaluator,
                    event_type=None,
                )
                manifests = compiled.get("manifests", {})
                for entry in manifests.get("tool_manifest", []) or []:
                    if not isinstance(entry, dict):
                        continue
                    for capability in entry.get("capabilities", []) or []:
                        if isinstance(capability, str) and capability:
                            allowed_tools.add(capability)
            except Exception:
                allowed_tools = set()

        completed = {s.step_id for s in graph.steps if s.status == "completed"}
        rows: list[dict[str, Any]] = []
        for step in graph.steps:
            reasons: list[str] = []
            cap_checks: list[dict[str, Any]] = []
            missing_deps = [dep for dep in step.dependencies if dep not in completed]
            if missing_deps:
                reasons.append(f"dependency_pending:{','.join(missing_deps)}")

            for capability in step.tool_requirements:
                cap_reasons: list[str] = []
                if allowed_tools and capability not in allowed_tools:
                    cap_reasons.append("compiled_tool_denied")

                decision = policy_engine.evaluate(
                    capability,
                    "{}",
                    is_read_only=registry.is_read_only(capability),
                    confirm_write=yes,
                    intent=graph.goal,
                    task=capability,
                    runtime_context={
                        "action": capability,
                        "session_id": task_graph_id,
                        "actor": "agent",
                    },
                )
                if not decision.allowed:
                    cap_reasons.append(f"policy:{decision.reason}")
                pending_gates = [
                    gate
                    for gate in decision.approval_gates
                    if not approval_store.is_approved(task_graph_id, gate)
                ]
                if pending_gates:
                    cap_reasons.append(f"approval_gate_pending:{','.join(sorted(pending_gates))}")
                if cap_reasons:
                    reasons.extend(cap_reasons)

                cap_checks.append(
                    {
                        "capability": capability,
                        "allowed": decision.allowed,
                        "approval_gates": list(decision.approval_gates),
                        "active_policy_rules": list(decision.active_policy_rules),
                        "reasons": cap_reasons or ["ok"],
                    }
                )

            evaluation = (
                "completed"
                if step.status == "completed"
                else ("blocked" if reasons else "runnable")
            )
            if evaluation == "completed":
                reasons = ["already_completed"]
            elif not reasons:
                reasons = ["all_checks_passed"]

            row_payload: dict[str, Any] = {
                "step_id": step.step_id,
                "title": step.title,
                "current_status": step.status,
                "evaluation": evaluation,
                "missing_dependencies": missing_deps,
                "tool_requirements": list(step.tool_requirements),
                "capability_checks": cap_checks,
                "reasons": reasons,
            }
            if "a2a_delegate" in step.tool_requirements:
                row_payload["a2a_delegate"] = OrchestratorRuntime._resolve_a2a_delegate_config(
                    graph,
                    step.step_id,
                )
            rows.append(row_payload)

        if next_only:
            rows = [
                row
                for row in rows
                if row.get("current_status") != "completed" and not row.get("missing_dependencies")
            ]

        payload = {
            "task_graph_id": graph.task_graph_id,
            "goal": graph.goal,
            "compiled_controls": bool(compiled_controls),
            "next_only": bool(next_only),
            "enforce_template_gates": bool(enforce_template_gates),
            "permission_mode": mode.value,
            "steps": rows,
        }
        event_log.log_event(
            event_type="tasks.explain",
            actor="user",
            session_id=task_graph_id,
            inputs={
                "task_graph_id": task_graph_id,
                "compiled_controls": compiled_controls,
                "next_only": next_only,
                "enforce_template_gates": enforce_template_gates,
                "permission_mode": mode.value,
            },
            outputs={"step_count": len(rows)},
            status="completed",
        )

        if json_out:
            console.print(JSON.from_data(payload))
            return

        title = f"Task Explain: {graph.task_graph_id}"
        if next_only:
            title = f"Task Explain (Next Only): {graph.task_graph_id}"
        table = Table(title=title)
        table.add_column("Step", style="cyan")
        table.add_column("Current", style="magenta")
        table.add_column("Evaluation", style="green")
        table.add_column("Reasons", style="white")
        for row in rows:
            table.add_row(
                str(row["step_id"]),
                str(row["current_status"]),
                str(row["evaluation"]),
                "; ".join(str(r) for r in row["reasons"]),
            )
        console.print(table)

    @tasks_app.command("gate-approve")
    def tasks_gate_approve(
        task_graph_id: str = typer.Argument(
            ..., help="Task graph/session id for the approval subject"
        ),
        gate_id: str = typer.Argument(..., help="Approval gate id"),
        decision: str = typer.Option("approved", "--decision", help="approved|denied|requested"),
        approver: Optional[str] = typer.Option(None, "--approver", help="Approver identity"),
        rationale: Optional[str] = typer.Option(None, "--rationale", help="Decision rationale"),
        expires_minutes: Optional[int] = typer.Option(None, "--expires-minutes", min=1),
    ):
        """Record a human approval decision for a task gate."""
        expires_at: str | None = None
        if expires_minutes is not None:
            expires_at = (
                datetime.now(timezone.utc) + timedelta(minutes=expires_minutes)
            ).isoformat()

        settings = _ensure_initialized()
        _, runtime_db_path = _task_db_paths(settings.paths.db_path)
        approval_id = ApprovalStore(runtime_db_path).record_decision(
            subject_id=task_graph_id,
            gate_id=gate_id,
            decision=decision,
            approver=approver,
            rationale=rationale,
            expires_at=expires_at,
            metadata={"source": "cli.tasks.gate-approve"},
        )
        get_event_log().log_event(
            event_type="tasks.gate.decision",
            actor=approver or "user",
            session_id=task_graph_id,
            inputs={"task_graph_id": task_graph_id, "gate_id": gate_id, "decision": decision},
            outputs={"approval_id": approval_id, "expires_at": expires_at},
            status="completed",
        )
        console.print(f"[green]Gate decision recorded:[/green] {approval_id}")

    @tasks_app.command("gate-list")
    def tasks_gate_list(
        task_graph_id: str = typer.Argument(
            ..., help="Task graph/session id for the approval subject"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List approval gate decisions for a task graph/session."""
        settings = _ensure_initialized()
        _, runtime_db_path = _task_db_paths(settings.paths.db_path)
        rows = ApprovalStore(runtime_db_path).list_subject(task_graph_id)
        if json_out:
            console.print(JSON.from_data(rows))
            return
        if not rows:
            console.print("[dim]No gate decisions recorded.[/dim]")
            return

        table = Table(title=f"Gate Decisions: {task_graph_id}")
        table.add_column("Gate", style="cyan")
        table.add_column("Decision", style="green")
        table.add_column("Approver", style="magenta")
        table.add_column("Created", style="white")
        table.add_column("Expires", style="yellow")
        for row in rows:
            table.add_row(
                str(row.get("gate_id", "")),
                str(row.get("decision", "")),
                str(row.get("approver") or ""),
                str(row.get("created_at", "")),
                str(row.get("expires_at") or ""),
            )
        console.print(table)

    # ---------- Top-level aliases ----------

    @app.command("plan")
    def plan_cmd(
        goal: str = typer.Argument(..., help="Goal to plan into a task graph"),
        delegate_step: list[str] = typer.Option(None, "--delegate-step"),
        a2a_to_agent: Optional[str] = typer.Option(None, "--a2a-to-agent"),
        a2a_via: Optional[str] = typer.Option(None, "--a2a-via"),
        a2a_agent_card: Optional[str] = typer.Option(None, "--a2a-agent-card"),
        a2a_model: str = typer.Option("gemini-2.0-flash", "--a2a-model"),
        a2a_payload_json: Optional[str] = typer.Option(None, "--a2a-payload-json"),
        strict: bool = typer.Option(False, "--strict"),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Shortcut for `sb tasks plan`."""
        tasks_plan(
            goal=goal,
            delegate_step=delegate_step,
            a2a_to_agent=a2a_to_agent,
            a2a_via=a2a_via,
            a2a_agent_card=a2a_agent_card,
            a2a_model=a2a_model,
            a2a_payload_json=a2a_payload_json,
            strict=strict,
            json_out=json_out,
        )

    @app.command("classify")
    def classify_cmd(
        goal: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ):
        """Shortcut for `sb tasks classify`."""
        tasks_classify(goal=goal, json_out=json_out)

    @app.command("templates")
    def templates_cmd(json_out: bool = typer.Option(False, "--json")):
        """Shortcut for `sb tasks templates`."""
        tasks_templates(json_out=json_out)

    @app.command("task-run", hidden=True)
    def run_cmd(
        task_graph_id: str = typer.Argument(...),
        yes: bool = typer.Option(False, "--yes", "-y"),
        approve_plan: bool = typer.Option(False, "--approve-plan"),
        compiled_controls: bool = typer.Option(True, "--compiled-controls/--no-compiled-controls"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        enforce_template_gates: bool = typer.Option(
            False, "--enforce-template-gates/--no-enforce-template-gates"
        ),
        strict: bool = typer.Option(False, "--strict"),
    ):
        """Shortcut for `sb tasks run`."""
        tasks_run(
            task_graph_id=task_graph_id,
            yes=yes,
            approve_plan=approve_plan,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode,
            enforce_template_gates=enforce_template_gates,
            strict=strict,
        )

    @app.command("act")
    def act_cmd(
        task_graph_id: str = typer.Argument(...),
        yes: bool = typer.Option(False, "--yes", "-y"),
        approve_plan: bool = typer.Option(False, "--approve-plan"),
        compiled_controls: bool = typer.Option(True, "--compiled-controls/--no-compiled-controls"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        enforce_template_gates: bool = typer.Option(
            False, "--enforce-template-gates/--no-enforce-template-gates"
        ),
        strict: bool = typer.Option(False, "--strict"),
    ):
        """Shortcut for `sb tasks act`."""
        tasks_act(
            task_graph_id=task_graph_id,
            yes=yes,
            approve_plan=approve_plan,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode,
            enforce_template_gates=enforce_template_gates,
            strict=strict,
        )

    @app.command("resume")
    def resume_cmd(
        task_graph_id: str = typer.Argument(...),
        yes: bool = typer.Option(False, "--yes", "-y"),
        approve_plan: bool = typer.Option(False, "--approve-plan"),
        compiled_controls: bool = typer.Option(True, "--compiled-controls/--no-compiled-controls"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        from_step: Optional[str] = typer.Option(None, "--from-step"),
        force_step: Optional[str] = typer.Option(None, "--force-step"),
        dry_run: bool = typer.Option(False, "--dry-run"),
        enforce_template_gates: bool = typer.Option(
            False, "--enforce-template-gates/--no-enforce-template-gates"
        ),
        strict: bool = typer.Option(False, "--strict"),
    ):
        """Shortcut for `sb tasks resume`."""
        tasks_resume(
            task_graph_id=task_graph_id,
            yes=yes,
            approve_plan=approve_plan,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode,
            from_step=from_step,
            force_step=force_step,
            enforce_template_gates=enforce_template_gates,
            strict=strict,
            dry_run=dry_run,
        )

    @app.command("approve")
    def approve_cmd(task_graph_id: str = typer.Argument(...)):
        """Shortcut for `sb tasks approve`."""
        tasks_approve(task_graph_id=task_graph_id)

    @app.command("status")
    def status_cmd(
        task_graph_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ):
        """Shortcut for `sb tasks status`."""
        tasks_status(task_graph_id=task_graph_id, json_out=json_out)

    @app.command("policy")
    def policy_cmd(
        task_graph_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ):
        """Shortcut for `sb tasks policy`."""
        tasks_policy(task_graph_id=task_graph_id, json_out=json_out)

    @app.command("explain")
    def explain_cmd(
        task_graph_id: str = typer.Argument(...),
        yes: bool = typer.Option(False, "--yes", "-y"),
        compiled_controls: bool = typer.Option(True, "--compiled-controls/--no-compiled-controls"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        next_only: bool = typer.Option(False, "--next-only"),
        enforce_template_gates: bool = typer.Option(
            False, "--enforce-template-gates/--no-enforce-template-gates"
        ),
        json_out: bool = typer.Option(False, "--json"),
    ):
        """Shortcut for `sb tasks explain`."""
        tasks_explain(
            task_graph_id=task_graph_id,
            yes=yes,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode,
            next_only=next_only,
            enforce_template_gates=enforce_template_gates,
            json_out=json_out,
        )
