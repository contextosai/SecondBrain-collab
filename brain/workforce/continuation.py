"""Continuation helpers for dependency-aware workforce runs."""

from __future__ import annotations

from typing import Any

from brain.agent.subagent import normalize_subagent_output
from brain.background_sessions.runtime import run_background_session_once, start_background_session
from brain.background_sessions.store import BackgroundSessionStore
from brain.workforce.models import WorkforceRoleSpec, WorkforceSpec


def continue_workforce_run(
    runner: Any,
    *,
    run_id: str,
    spec: WorkforceSpec | None = None,
    detach: bool = True,
) -> dict[str, Any]:
    """Continue a dependency-aware detached workforce run."""

    run = runner.store.get_run(run_id)
    if run is None:
        raise ValueError(f"Unknown workforce run: {run_id}")
    if str(run.get("status") or "") in {"completed", "dry_run", "failed", "cancelled"}:
        return run
    spec = spec or _resolve_spec_for_run(runner, run)
    selected_projects = runner._selected_projects(
        spec,
        project_ids=[str(item) for item in run.get("selected_project_ids") or []],
    )
    work_graph = runner._work_graph_snapshot()
    metadata = dict(run.get("metadata") or {})
    artifact_map = dict(metadata.get("artifacts") or {})
    role_waves = runner._role_waves(spec)
    role_handoffs = dict(metadata.get("role_handoffs") or {})

    while True:
        role_runs, completed_roles, blocking_roles, failed_roles, role_handoffs = (
            _refresh_role_handoffs(
                runner,
                spec=spec,
                run_id=run_id,
                role_handoffs=role_handoffs,
            )
        )
        launched_role_ids = {str(row.get("role_id") or "") for row in role_runs}
        pending_roles = [
            role for wave in role_waves for role in wave if role.id not in launched_role_ids
        ]

        if failed_roles:
            return runner.store.update_run(
                run_id,
                status="failed",
                metadata={
                    **metadata,
                    "artifacts": artifact_map,
                    "role_dependency_waves": [[role.id for role in wave] for wave in role_waves],
                    "role_handoffs": role_handoffs,
                    "failed_role_ids": failed_roles,
                    "pending_role_ids": [role.id for role in pending_roles],
                },
            )
        if blocking_roles:
            return runner.store.update_run(
                run_id,
                status="running",
                metadata={
                    **metadata,
                    "artifacts": artifact_map,
                    "role_dependency_waves": [[role.id for role in wave] for wave in role_waves],
                    "role_handoffs": role_handoffs,
                    "waiting_role_ids": blocking_roles,
                    "pending_role_ids": [role.id for role in pending_roles],
                    "dependency_mode": "waiting_for_prerequisites",
                },
            )
        if not pending_roles:
            return _finalize_run(
                runner,
                spec=spec,
                run=run,
                selected_projects=selected_projects,
                work_graph=work_graph,
                artifact_map=artifact_map,
                role_runs=role_runs,
                role_handoffs=role_handoffs,
                role_waves=role_waves,
            )

        ready_roles = [
            role for role in pending_roles if set(role.depends_on).issubset(completed_roles)
        ]
        if not ready_roles:
            return runner.store.update_run(
                run_id,
                status="running",
                metadata={
                    **metadata,
                    "artifacts": artifact_map,
                    "role_dependency_waves": [[role.id for role in wave] for wave in role_waves],
                    "role_handoffs": role_handoffs,
                    "pending_role_ids": [role.id for role in pending_roles],
                    "dependency_mode": "waiting_for_ready_wave",
                },
            )

        for role in ready_roles:
            _launch_role_run(
                runner,
                spec=spec,
                role=role,
                run_id=run_id,
                selected_projects=selected_projects,
                work_graph=work_graph,
                role_handoffs=role_handoffs,
                detach=detach,
            )

        if detach:
            refreshed_run = runner.store.get_run(run_id) or run
            launched_role_ids = {
                str(row.get("role_id") or "") for row in refreshed_run.get("role_runs") or []
            }
            still_pending = [
                role.id for wave in role_waves for role in wave if role.id not in launched_role_ids
            ]
            return runner.store.update_run(
                run_id,
                status="running",
                metadata={
                    **metadata,
                    "artifacts": artifact_map,
                    "role_dependency_waves": [[role.id for role in wave] for wave in role_waves],
                    "role_handoffs": role_handoffs,
                    "role_run_count": len(refreshed_run.get("role_runs") or []),
                    "pending_role_ids": still_pending,
                    "dependency_mode": "detached_wave_launched",
                },
            )


def _resolve_spec_for_run(runner: Any, run: dict[str, Any]) -> WorkforceSpec:
    from brain.workforce.registry import WorkforceRegistry

    workforce_id = str(run.get("workforce_id") or "").strip()
    row = WorkforceRegistry(settings=runner.settings).get_workforce(
        workforce_id,
        include_disabled=True,
    )
    if row is None:
        raise ValueError(f"Unknown workforce for run: {workforce_id}")
    return row.spec


def _refresh_role_handoffs(
    runner: Any,
    *,
    spec: WorkforceSpec,
    run_id: str,
    role_handoffs: dict[str, dict[str, Any]],
) -> tuple[
    list[dict[str, Any]],
    set[str],
    list[str],
    list[str],
    dict[str, dict[str, Any]],
]:
    """Refresh role-run state from durable background sessions."""

    session_store = BackgroundSessionStore(runner.settings.paths.db_path)
    role_by_id = {role.id: role for role in spec.roles}
    refreshed_role_runs: list[dict[str, Any]] = []
    completed_roles: set[str] = set()
    blocking_roles: list[str] = []
    failed_roles: list[str] = []

    for role_run in runner.store.list_role_runs(run_id=run_id):
        role_id = str(role_run.get("role_id") or "")
        role = role_by_id.get(role_id)
        if role is None:
            refreshed_role_runs.append(role_run)
            continue

        session_id = str(role_run.get("session_id") or "")
        session = session_store.get(session_id) if session_id else None
        metadata = dict(role_run.get("metadata") or {})
        status = str(role_run.get("status") or "")

        if session is not None:
            status = session.status
            normalized_result = normalize_subagent_output(
                session.last_output,
                error=session.last_error or None,
            )
            metadata["last_output_preview"] = runner._preview_text(session.last_output)
            metadata["last_error"] = session.last_error
            artifact_uri = runner._write_role_output_artifact(
                spec=spec,
                run_id=run_id,
                role=role,
                session=session,
                normalized_result=normalized_result,
            )
            if artifact_uri:
                metadata["last_output_artifact_uri"] = artifact_uri
        else:
            normalized_result = dict(metadata.get("normalized_result") or {})
            artifact_uri = str(role_run.get("artifact_uri") or "")

        handoff = runner._role_handoff(
            role=role,
            session_id=session_id,
            status=status,
            normalized_result=normalized_result,
            raw_output=session.last_output if session is not None else "",
            last_error=session.last_error if session is not None else "",
            artifact_uri=artifact_uri,
        )
        metadata["normalized_result"] = normalized_result
        metadata["handoff"] = handoff
        role_handoffs[role.id] = handoff

        if status == "completed":
            completed_roles.add(role.id)
        elif status in {"failed", "cancelled"}:
            failed_roles.append(role.id)
        else:
            blocking_roles.append(role.id)

        if status != role_run.get("status") or metadata != role_run.get("metadata"):
            role_run = runner.store.update_role_run(
                str(role_run["role_run_id"]),
                status=status,
                artifact_uri=artifact_uri,
                metadata=metadata,
            )
        refreshed_role_runs.append(role_run)

    return (
        refreshed_role_runs,
        completed_roles,
        blocking_roles,
        failed_roles,
        role_handoffs,
    )


def _launch_role_run(
    runner: Any,
    *,
    spec: WorkforceSpec,
    role: WorkforceRoleSpec,
    run_id: str,
    selected_projects: list[dict[str, Any]],
    work_graph: dict[str, Any],
    role_handoffs: dict[str, dict[str, Any]],
    detach: bool,
) -> None:
    request = runner._build_session_request(
        spec=spec,
        role=role,
        run_id=run_id,
        selected_projects=selected_projects,
        work_graph=work_graph,
        role_handoffs=role_handoffs,
        detach=detach,
    )
    if detach and runner.services.session_supervisor is not None:
        session = runner.services.session_supervisor.start_session(request)
    else:
        session = start_background_session(
            services=runner.services,
            request=request,
            schedule=detach,
        )
        if not detach:
            session = run_background_session_once(
                session.session_id,
                services=runner.services,
            )
    work_package = runner._role_work_package(spec=spec, role=role)
    normalized_result = normalize_subagent_output(session.last_output)
    artifact_uri = runner._write_role_output_artifact(
        spec=spec,
        run_id=run_id,
        role=role,
        session=session,
        normalized_result=normalized_result,
    )
    handoff = runner._role_handoff(
        role=role,
        session_id=session.session_id,
        status=session.status,
        normalized_result=normalized_result,
        raw_output=session.last_output,
        last_error=session.last_error,
        artifact_uri=artifact_uri,
    )
    role_handoffs[role.id] = handoff
    runner.store.create_role_run(
        run_id=run_id,
        workforce_id=spec.id,
        role_id=role.id,
        project_id=None,
        session_id=session.session_id,
        status=session.status,
        artifact_uri=artifact_uri,
        metadata={
            "engine": role.engine,
            "runner_kind": role.runner_kind,
            "provider": request.provider,
            "model": request.model,
            "skills": role.skills,
            "toolsets": role.toolsets,
            "write_capable": role.write_capable,
            "work_package": work_package,
            "prerequisite_handoffs": [
                role_handoffs[dep] for dep in role.depends_on if dep in role_handoffs
            ],
            "normalized_result": normalized_result,
            "handoff": handoff,
            "last_output_preview": runner._preview_text(session.last_output),
            "last_output_artifact_uri": artifact_uri,
        },
    )


def _finalize_run(
    runner: Any,
    *,
    spec: WorkforceSpec,
    run: dict[str, Any],
    selected_projects: list[dict[str, Any]],
    work_graph: dict[str, Any],
    artifact_map: dict[str, str],
    role_runs: list[dict[str, Any]],
    role_handoffs: dict[str, dict[str, Any]],
    role_waves: list[list[WorkforceRoleSpec]],
) -> dict[str, Any]:
    run_id = str(run["run_id"])
    current = runner.store.get_run(run_id) or run
    current_metadata = dict(current.get("metadata") or {})
    if str(current.get("status") or "") == "completed":
        return current

    final_metadata = dict(current_metadata)
    for key in (
        "pending_role_ids",
        "waiting_role_ids",
        "failed_role_ids",
        "dependency_mode",
    ):
        final_metadata.pop(key, None)

    if final_metadata.get("lesson_id"):
        return runner.store.update_run(
            run_id,
            status="completed",
            metadata={
                **final_metadata,
                "artifacts": artifact_map or final_metadata.get("artifacts") or {},
                "role_dependency_waves": [[role.id for role in wave] for wave in role_waves],
                "role_run_count": len(role_runs),
                "role_handoffs": role_handoffs,
            },
        )

    lesson = runner.store.create_lesson(
        workforce_id=spec.id,
        run_id=run_id,
        title=f"{spec.title} run review",
        body=(
            "Review generated dashboard, role sessions, and project continuity "
            "artifacts before promoting any operational lesson."
        ),
        evidence_refs=[artifact_map.get("dashboard", "")],
        metadata={"source": "workforce_runner"},
    )
    proposals = runner._create_role_proposals(
        spec=spec,
        run_id=run_id,
        role_runs=role_runs,
        artifact_map=artifact_map,
    )
    lessons_path = runner.artifacts.write_lessons(spec.id)
    dashboard_uri = runner.artifacts.write_dashboard(
        spec=spec,
        run_id=run_id,
        selected_projects=selected_projects,
        work_graph=work_graph,
        role_runs=role_runs,
        proposals=proposals,
    )
    return runner.store.update_run(
        run_id,
        status="completed",
        dashboard_uri=dashboard_uri,
        metadata={
            **final_metadata,
            "artifacts": {
                **artifact_map,
                "dashboard": dashboard_uri,
                "lessons": lessons_path,
            },
            "role_dependency_waves": [[role.id for role in wave] for wave in role_waves],
            "lesson_id": lesson.lesson_id,
            "role_run_count": len(role_runs),
            "proposal_count": len(proposals),
            "role_handoffs": role_handoffs,
        },
    )


__all__ = ["continue_workforce_run"]
