"""Workforce runner backed by existing SecondBrain runtime primitives."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from brain.agent.subagent import normalize_subagent_output
from brain.background_sessions.automations import BackgroundSessionAutomationStore
from brain.background_sessions.models import (
    BackgroundSessionArtifact,
    BackgroundSessionHealthPolicy,
    BackgroundSessionRecord,
    BackgroundSessionStartRequest,
)
from brain.background_sessions.runtime import run_background_session_once, start_background_session
from brain.background_sessions.store import BackgroundSessionStore
from brain.projects.store import ProjectStore
from brain.work_graph import WorkGraphService
from brain.workforce.artifacts import WorkforceArtifactService
from brain.workforce.models import WorkforceRoleSpec, WorkforceSpec
from brain.workforce.skills import format_workforce_skill_context, resolve_workforce_skills
from brain.workforce.store import WorkforceStore, utc_now

HANDOFF_OUTPUT_CHARS = 32_000


class WorkforceRunner:
    """Compile workforce specs into background sessions and artifacts."""

    def __init__(self, *, services: Any) -> None:
        self.services = services
        self.settings = services.settings
        self.store = WorkforceStore(self.settings.paths.db_path)
        self.artifacts = WorkforceArtifactService(settings=self.settings, store=self.store)

    def run(
        self,
        *,
        spec: WorkforceSpec,
        project_ids: list[str] | None = None,
        dry_run: bool = False,
        detach: bool = True,
    ) -> dict[str, Any]:
        selected_projects = self._selected_projects(spec, project_ids=project_ids)
        selected_project_ids = [str(row["project_id"]) for row in selected_projects]
        work_graph = self._work_graph_snapshot()
        run = self.store.create_run(
            workforce_id=spec.id,
            workforce_version=spec.version,
            title=spec.title,
            selected_project_ids=selected_project_ids,
            status="dry_run" if dry_run else "running",
            metadata={
                "dry_run": dry_run,
                "detach": detach,
                "provider_policy": spec.provider_policy.model_dump(mode="json"),
            },
        )
        for project_id in selected_project_ids:
            self.store.upsert_project_binding(
                workforce_id=spec.id,
                project_id=project_id,
                metadata={"run_id": run["run_id"]},
            )

        artifact_map = self.artifacts.write_initial_artifacts(
            spec=spec,
            run_id=run["run_id"],
            selected_projects=selected_projects,
            work_graph=work_graph,
        )
        role_waves = self._role_waves(spec)
        self.store.update_run(
            run["run_id"],
            dashboard_uri=artifact_map.get("dashboard", ""),
            metadata={
                **dict(run.get("metadata") or {}),
                "artifacts": artifact_map,
                "role_dependency_waves": [[role.id for role in wave] for wave in role_waves],
                "selected_project_count": len(selected_projects),
            },
        )

        if dry_run:
            previews = [
                {
                    "role_id": role.id,
                    "wave": wave_index,
                    "work_package": self._role_work_package(spec=spec, role=role),
                    "session_request": self._build_session_request(
                        spec=spec,
                        role=role,
                        run_id=run["run_id"],
                        selected_projects=selected_projects,
                        work_graph=work_graph,
                        role_handoffs={},
                        detach=detach,
                    ).model_dump(mode="json"),
                }
                for wave_index, wave in enumerate(role_waves, start=1)
                for role in wave
            ]
            final = self.store.update_run(
                run["run_id"],
                status="dry_run",
                metadata={
                    **dict(run.get("metadata") or {}),
                    "artifacts": artifact_map,
                    "role_previews": previews,
                    "role_dependency_waves": [[role.id for role in wave] for wave in role_waves],
                },
            )
            return {**final, "role_previews": previews}

        role_runs: list[dict[str, Any]] = []
        role_handoffs: dict[str, dict[str, Any]] = {}
        try:
            pending_role_ids: list[str] = []
            launch_waves = role_waves
            if detach and self._has_role_dependencies(spec):
                launch_waves = role_waves[:1]
                pending_role_ids = [role.id for wave in role_waves[1:] for role in wave]

            for wave in launch_waves:
                for role in wave:
                    request = self._build_session_request(
                        spec=spec,
                        role=role,
                        run_id=run["run_id"],
                        selected_projects=selected_projects,
                        work_graph=work_graph,
                        role_handoffs=role_handoffs,
                        detach=detach,
                    )
                    if detach and self.services.session_supervisor is not None:
                        session = self.services.session_supervisor.start_session(request)
                    else:
                        session = start_background_session(
                            services=self.services,
                            request=request,
                            schedule=detach,
                        )
                        if not detach:
                            session = run_background_session_once(
                                session.session_id,
                                services=self.services,
                            )
                    work_package = self._role_work_package(spec=spec, role=role)
                    normalized_result = normalize_subagent_output(session.last_output)
                    artifact_uri = self._write_role_output_artifact(
                        spec=spec,
                        run_id=run["run_id"],
                        role=role,
                        session=session,
                        normalized_result=normalized_result,
                    )
                    handoff = self._role_handoff(
                        role=role,
                        session_id=session.session_id,
                        status=session.status,
                        normalized_result=normalized_result,
                        raw_output=session.last_output,
                        last_error=session.last_error,
                        artifact_uri=artifact_uri,
                    )
                    role_handoffs[role.id] = handoff
                    role_run = self.store.create_role_run(
                        run_id=run["run_id"],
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
                                role_handoffs[dep]
                                for dep in role.depends_on
                                if dep in role_handoffs
                            ],
                            "normalized_result": normalized_result,
                            "handoff": handoff,
                            "last_output_preview": self._preview_text(session.last_output),
                            "last_output_artifact_uri": artifact_uri,
                        },
                    )
                    role_runs.append(role_run)

            if pending_role_ids:
                return self.store.update_run(
                    run["run_id"],
                    status="running",
                    metadata={
                        **dict(run.get("metadata") or {}),
                        "artifacts": artifact_map,
                        "role_dependency_waves": [
                            [role.id for role in wave] for wave in role_waves
                        ],
                        "role_run_count": len(role_runs),
                        "pending_role_ids": pending_role_ids,
                        "dependency_mode": "detached_first_wave_launched",
                    },
                )

            lesson = self.store.create_lesson(
                workforce_id=spec.id,
                run_id=run["run_id"],
                title=f"{spec.title} run review",
                body=(
                    "Review generated dashboard, role sessions, and project continuity "
                    "artifacts before promoting any operational lesson."
                ),
                evidence_refs=[artifact_map.get("dashboard", "")],
                metadata={"source": "workforce_runner"},
            )
            proposals = self._create_role_proposals(
                spec=spec,
                run_id=run["run_id"],
                role_runs=role_runs,
                artifact_map=artifact_map,
            )
            lessons_path = self.artifacts.write_lessons(spec.id)
            dashboard_uri = self.artifacts.write_dashboard(
                spec=spec,
                run_id=run["run_id"],
                selected_projects=selected_projects,
                work_graph=work_graph,
                role_runs=role_runs,
                proposals=proposals,
            )
            final = self.store.update_run(
                run["run_id"],
                status="completed",
                dashboard_uri=dashboard_uri,
                metadata={
                    **dict(run.get("metadata") or {}),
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
            return final
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return self.store.update_run(run["run_id"], status="failed", error=str(exc))

    def continue_run(
        self,
        *,
        run_id: str,
        spec: WorkforceSpec | None = None,
        detach: bool = True,
    ) -> dict[str, Any]:
        from brain.workforce.continuation import continue_workforce_run

        return continue_workforce_run(
            self,
            run_id=run_id,
            spec=spec,
            detach=detach,
        )

    def deploy(self, *, spec: WorkforceSpec) -> dict[str, Any]:
        if not spec.schedule:
            raise ValueError("workforce has no schedule")
        automation_store = BackgroundSessionAutomationStore(self.settings.paths.state_dir)
        existing = next(
            (
                row
                for row in automation_store.list(limit=1000)
                if (row.metadata or {}).get("workforce_id") == spec.id
            ),
            None,
        )
        fingerprint = self._spec_fingerprint(spec)
        prompt = (
            f"Run workforce '{spec.id}' through the SecondBrain workforce runner. "
            "Use local-only, review-first behavior and do not perform external side effects."
        )
        metadata = {
            "workforce_id": spec.id,
            "workforce_version": spec.version,
            "workforce_fingerprint": fingerprint,
            "managed_by": "workforce",
        }
        if (
            existing is not None
            and (existing.metadata or {}).get("workforce_fingerprint") == fingerprint
        ):
            return {"automation": existing.to_dict(), "created": False, "updated": False}
        if existing is not None:
            automation_store.delete(existing.automation_id)
        row, _ = automation_store.create(
            name=f"Workforce: {spec.title}",
            prompt=prompt,
            schedule=spec.schedule,
            status="active",
            engine="native",
            runner_kind="chat",
            provider=spec.provider_policy.primary,
            model=None,
            web_mode="off",
            top_k=8,
            permission_mode="ask",
            approval_mode="ask",
            task_title=f"Run workforce {spec.id}",
            task_description=prompt,
            task_priority="medium",
            project_id=None,
            workflow_id=None,
            workflow_inputs={},
            metadata=metadata,
        )
        return {
            "automation": row.to_dict(),
            "created": existing is None,
            "updated": existing is not None,
        }

    def dashboard(self, *, workforce_id: str | None = None) -> dict[str, Any]:
        runs = self.store.list_runs(workforce_id=workforce_id, limit=50)
        lessons = self.store.list_lessons(workforce_id=workforce_id, limit=100)
        proposals = self.store.list_proposals(workforce_id=workforce_id, limit=100)
        artifacts: list[dict[str, Any]] = []
        for run in runs:
            metadata = dict(run.get("metadata") or {})
            for name, uri in dict(metadata.get("artifacts") or {}).items():
                artifacts.append({"name": name, "uri": uri, "run_id": run.get("run_id")})
        proposal_status_counts: dict[str, int] = {}
        proposal_kind_counts: dict[str, int] = {}
        for proposal in proposals:
            status = str(proposal.get("status") or "unknown")
            kind = str(proposal.get("kind") or "task")
            proposal_status_counts[status] = proposal_status_counts.get(status, 0) + 1
            proposal_kind_counts[kind] = proposal_kind_counts.get(kind, 0) + 1
        return {
            "generated_at": utc_now(),
            "workforce_id": workforce_id,
            "runs": runs,
            "lessons": lessons,
            "proposals": proposals,
            "artifacts": artifacts,
            "summary": {
                "run_count": len(runs),
                "lesson_count": len(lessons),
                "pending_lesson_count": len(
                    [row for row in lessons if row.get("status") == "proposed"]
                ),
                "role_run_count": sum(len(row.get("role_runs") or []) for row in runs),
                "artifact_count": len(artifacts),
                "proposal_count": len(proposals),
                "pending_proposal_count": proposal_status_counts.get("proposed", 0),
                "proposal_status_counts": proposal_status_counts,
                "proposal_kind_counts": proposal_kind_counts,
            },
        }

    def promote_lesson(self, lesson_id: str) -> dict[str, Any]:
        lesson = self.store.update_lesson_status(lesson_id, status="promoted", promoted=True)
        if lesson is None:
            raise ValueError(f"Unknown workforce lesson: {lesson_id}")
        self.artifacts.write_lessons(str(lesson["workforce_id"]))
        return lesson

    def review_lesson(self, lesson_id: str) -> dict[str, Any]:
        lesson = self.store.update_lesson_status(lesson_id, status="reviewed")
        if lesson is None:
            raise ValueError(f"Unknown workforce lesson: {lesson_id}")
        self.artifacts.write_lessons(str(lesson["workforce_id"]))
        return lesson

    def review_proposal(self, proposal_id: str) -> dict[str, Any]:
        proposal = self.store.update_proposal_status(proposal_id, status="reviewed")
        if proposal is None:
            raise ValueError(f"Unknown workforce proposal: {proposal_id}")
        return proposal

    def reject_proposal(self, proposal_id: str) -> dict[str, Any]:
        proposal = self.store.update_proposal_status(proposal_id, status="rejected")
        if proposal is None:
            raise ValueError(f"Unknown workforce proposal: {proposal_id}")
        return proposal

    def _selected_projects(
        self,
        spec: WorkforceSpec,
        *,
        project_ids: list[str] | None,
    ) -> list[dict[str, Any]]:
        store = ProjectStore(self.settings.paths.db_path)
        requested = [item for item in (project_ids or []) if item]
        if not requested:
            requested = list(spec.project_selector.project_ids)
        if requested:
            rows = []
            for project_id in requested:
                project = store.get_project(project_id)
                if project is not None:
                    rows.append(project.model_dump(mode="json"))
            return rows[: spec.project_selector.limit]
        status = "active" if spec.project_selector.active else None
        rows = store.list_projects(status=status)
        return rows[: spec.project_selector.limit]

    def _work_graph_snapshot(self) -> dict[str, Any]:
        service = WorkGraphService(
            db_path=self.settings.paths.db_path,
            vault_path=self.settings.paths.vault,
            repo_root=Path.cwd(),
        )
        return service.snapshot(limit=20)

    def _build_session_request(
        self,
        *,
        spec: WorkforceSpec,
        role: WorkforceRoleSpec,
        run_id: str,
        selected_projects: list[dict[str, Any]],
        work_graph: dict[str, Any],
        role_handoffs: dict[str, dict[str, Any]],
        detach: bool,
    ) -> BackgroundSessionStartRequest:
        project_lines = [
            f"- {row.get('name') or row.get('project_id')} ({row.get('project_id')})"
            for row in selected_projects
        ]
        resolved_skills, missing_skills = resolve_workforce_skills(
            role.skills,
            settings=self.settings,
        )
        if missing_skills:
            raise ValueError(
                f"Unknown workforce skill reference(s) for {spec.id}/{role.id}: "
                + ", ".join(missing_skills)
            )
        role_sops = format_workforce_skill_context(resolved_skills)
        work_package = self._role_work_package(spec=spec, role=role)
        prerequisite_handoffs = [
            role_handoffs[dep] for dep in role.depends_on if dep in role_handoffs
        ]
        goal = "\n\n".join(
            [
                f"Workforce: {spec.title} ({spec.id})",
                f"Role: {role.id}",
                role.goal,
                "Work package:\n" + self._render_work_package(work_package),
                "Role SOPs:\n" + role_sops,
                "Selected projects:\n" + ("\n".join(project_lines) if project_lines else "- none"),
                (
                    "Work graph top items:\n"
                    + "\n".join(
                        f"- {item.get('title', 'Work item')} [{item.get('entity_type', 'entity')}]"
                        for item in list(work_graph.get("top_items") or [])[:10]
                    )
                ),
                "Prerequisite handoffs:\n"
                + (
                    self._render_handoffs(prerequisite_handoffs)
                    if prerequisite_handoffs
                    else "- none"
                ),
                "Operate locally and review-first. Do not send, publish, delete, or call external systems.",  # noqa: E501
            ]
        )
        provider = role.provider or spec.provider_policy.primary
        metadata = {
            "workforce_id": spec.id,
            "workforce_version": spec.version,
            "workforce_run_id": run_id,
            "workforce_role_id": role.id,
            "skills": role.skills,
            "resolved_skills": [
                {
                    "ref": skill.ref,
                    "name": skill.name,
                    "path": skill.path,
                }
                for skill in resolved_skills
            ],
            "toolsets": role.toolsets,
            "provider_policy": spec.provider_policy.model_dump(mode="json"),
            "write_capable": role.write_capable,
            "work_package": work_package,
            "prerequisite_handoffs": prerequisite_handoffs,
        }
        return BackgroundSessionStartRequest(
            engine=role.engine,
            runner_kind=role.runner_kind,
            goal=goal,
            title=f"{spec.title}: {role.id}",
            provider=provider,
            model=role.model,
            web_mode="off",
            top_k=role.top_k,
            tool_sets=role.toolsets,
            permission_mode=role.permission_mode,
            approval_mode=role.approval_mode or "ask",
            think_level="low",
            detach=detach,
            max_retries=0,
            health_policy=BackgroundSessionHealthPolicy(
                max_runtime_minutes=role.runtime_budget_minutes,
                action="approval",
            ),
            metadata=metadata,
        )

    def _role_waves(self, spec: WorkforceSpec) -> list[list[WorkforceRoleSpec]]:
        remaining = {role.id: role for role in spec.roles}
        completed: set[str] = set()
        waves: list[list[WorkforceRoleSpec]] = []
        while remaining:
            wave = [
                role
                for role in spec.roles
                if role.id in remaining and set(role.depends_on).issubset(completed)
            ]
            if not wave:
                raise ValueError("workforce role dependency graph could not be resolved")
            waves.append(wave)
            for role in wave:
                completed.add(role.id)
                remaining.pop(role.id, None)
        return waves

    @staticmethod
    def _has_role_dependencies(spec: WorkforceSpec) -> bool:
        return any(role.depends_on for role in spec.roles)

    @staticmethod
    def _role_work_package(*, spec: WorkforceSpec, role: WorkforceRoleSpec) -> dict[str, Any]:
        ownership_scope = role.ownership_scope or [f"workforce:{spec.id}:role:{role.id}"]
        return {
            "schema_version": "workforce.work_package.v1",
            "workforce_id": spec.id,
            "workforce_version": spec.version,
            "role_id": role.id,
            "objective": role.goal,
            "depends_on": list(role.depends_on),
            "ownership_scope": ownership_scope,
            "shared_context": list(role.shared_context),
            "expected_outputs": list(role.expected_outputs),
            "acceptance_criteria": list(role.acceptance_criteria),
            "consumes_artifacts": list(role.consumes_artifacts),
            "produces_artifacts": list(role.produces_artifacts),
            "handoff_notes": list(role.handoff_notes),
            "role_metadata": dict(role.metadata),
        }

    @staticmethod
    def _role_handoff(
        *,
        role: WorkforceRoleSpec,
        session_id: str,
        status: str,
        normalized_result: dict[str, Any],
        raw_output: str = "",
        last_error: str = "",
        artifact_uri: str = "",
    ) -> dict[str, Any]:
        output_text, output_truncated, output_chars = WorkforceRunner._handoff_output_text(
            raw_output
        )
        handoff = {
            "schema_version": "workforce.role_handoff.v1",
            "role_id": role.id,
            "session_id": session_id,
            "status": status,
            "expected_outputs": list(role.expected_outputs),
            "produces_artifacts": list(role.produces_artifacts),
            "normalized_result": normalized_result,
        }
        if artifact_uri:
            handoff["artifact_uri"] = artifact_uri
        if output_text:
            handoff["output_text"] = output_text
            handoff["output_text_truncated"] = output_truncated
            handoff["output_char_count"] = output_chars
        if last_error:
            handoff["last_error"] = last_error
        return handoff

    @staticmethod
    def _render_work_package(work_package: dict[str, Any]) -> str:
        lines = [
            f"- schema_version: {work_package.get('schema_version')}",
            f"- objective: {work_package.get('objective')}",
        ]
        for key in (
            "depends_on",
            "ownership_scope",
            "shared_context",
            "expected_outputs",
            "acceptance_criteria",
            "consumes_artifacts",
            "produces_artifacts",
            "handoff_notes",
        ):
            values = [str(item) for item in work_package.get(key) or [] if str(item).strip()]
            if values:
                lines.append(f"- {key}:")
                lines.extend(f"  - {value}" for value in values)
        role_metadata = work_package.get("role_metadata")
        if isinstance(role_metadata, dict) and role_metadata:
            lines.append("- role_metadata:")
            lines.extend(WorkforceRunner._render_mapping(role_metadata, indent=2))
        lines.extend(
            [
                "- coordination:",
                "  - Stay inside ownership_scope and report blockers instead of broadening the role.",  # noqa: E501
                "  - Do not overwrite user or sibling-agent changes.",
                "  - Return compact findings with sources and verification status for review.",
            ]
        )
        return "\n".join(lines)

    @staticmethod
    def _render_mapping(value: dict[str, Any], *, indent: int) -> list[str]:
        lines: list[str] = []
        prefix = " " * indent
        for key, item in value.items():
            if isinstance(item, dict):
                lines.append(f"{prefix}{key}:")
                lines.extend(WorkforceRunner._render_mapping(item, indent=indent + 2))
            elif isinstance(item, list):
                lines.append(f"{prefix}{key}:")
                for entry in item:
                    if isinstance(entry, dict):
                        lines.append(f"{prefix}  -")
                        lines.extend(WorkforceRunner._render_mapping(entry, indent=indent + 4))
                    else:
                        lines.append(f"{prefix}  - {entry}")
            else:
                lines.append(f"{prefix}{key}: {item}")
        return lines

    @staticmethod
    def _render_handoffs(handoffs: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for handoff in handoffs:
            normalized = dict(handoff.get("normalized_result") or {})
            findings = normalized.get("findings") if isinstance(normalized, dict) else []
            preview = ""
            if isinstance(findings, list) and findings:
                preview = str((findings[0] or {}).get("summary") or "").strip()
            if not preview:
                preview = str(normalized.get("raw_output_preview") or "").strip()
            lines.append(
                f"- {handoff.get('role_id')}: {handoff.get('status')} "
                f"session={handoff.get('session_id')}"
            )
            artifact_uri = str(handoff.get("artifact_uri") or "").strip()
            if artifact_uri:
                lines.append(f"  artifact: {artifact_uri}")
            if preview:
                lines.append(f"  summary: {preview}")
            output_text = str(handoff.get("output_text") or "").strip()
            if output_text and output_text != preview:
                lines.append("  output:")
                lines.append(
                    f"    <<WORKFORCE_ROLE_OUTPUT role={handoff.get('role_id') or 'unknown'}>>"
                )
                lines.extend(f"    {line}" if line else "    " for line in output_text.splitlines())
                if handoff.get("output_text_truncated"):
                    lines.append(
                        "    [truncated: full output is available in the role artifact above]"
                    )
                lines.append("    <<END_WORKFORCE_ROLE_OUTPUT>>")
        return "\n".join(lines) if lines else "- none"

    def _write_role_output_artifact(
        self,
        *,
        spec: WorkforceSpec,
        run_id: str,
        role: WorkforceRoleSpec,
        session: BackgroundSessionRecord,
        normalized_result: dict[str, Any],
    ) -> str:
        output = str(session.last_output or "")
        error = str(session.last_error or "")
        if not output.strip() and not error.strip():
            return ""
        artifact_uri = self.artifacts.write_role_output(
            spec=spec,
            run_id=run_id,
            role_id=role.id,
            session_id=session.session_id,
            output=output,
            normalized_result=normalized_result,
            error=error,
        )
        background_store = BackgroundSessionStore(self.settings.paths.db_path)
        if background_store.get(session.session_id) is not None:
            background_store.add_artifact(
                BackgroundSessionArtifact(
                    session_id=session.session_id,
                    artifact_type="workforce_role_output",
                    title=f"{spec.title}: {role.id} output",
                    uri=artifact_uri,
                    media_type="text/markdown",
                    role=role.id,
                    metadata={
                        "workforce_id": spec.id,
                        "workforce_run_id": run_id,
                        "workforce_role_id": role.id,
                    },
                )
            )
        return artifact_uri

    def _create_role_proposals(
        self,
        *,
        spec: WorkforceSpec,
        run_id: str,
        role_runs: list[dict[str, Any]],
        artifact_map: dict[str, str],
    ) -> list[dict[str, Any]]:
        proposals: list[dict[str, Any]] = []
        dashboard_uri = artifact_map.get("dashboard", "")
        for role_run in role_runs:
            role_id = str(role_run.get("role_id") or "")
            session_id = str(role_run.get("session_id") or "")
            metadata = dict(role_run.get("metadata") or {})
            kind = self._proposal_kind_for_role(role_id)
            body_parts = [
                f"Review the output from role `{role_id}` before taking action.",
                "This proposal is review-only and must not be treated as approval to send, publish, delete, or call external systems.",  # noqa: E501
            ]
            preview = str(metadata.get("last_output_preview") or "").strip()
            if preview:
                body_parts.append(f"Role output preview:\n{preview}")
            normalized_result = dict(metadata.get("normalized_result") or {})
            findings = normalized_result.get("findings")
            if isinstance(findings, list) and findings:
                first_finding = findings[0] if isinstance(findings[0], dict) else {}
                summary = str(first_finding.get("summary") or "").strip()
                if summary:
                    body_parts.append(f"Normalized finding:\n{summary}")
            proposal = self.store.create_proposal(
                workforce_id=spec.id,
                run_id=run_id,
                role_id=role_id or None,
                kind=kind,
                title=f"{spec.title}: review {role_id or 'role output'}",
                body="\n\n".join(body_parts),
                target_type="background_session" if session_id else "workforce_role",
                target_ref=session_id or role_id,
                evidence_refs=[ref for ref in [dashboard_uri, session_id] if ref],
                metadata={
                    "source": "workforce_runner",
                    "role_run_id": role_run.get("role_run_id"),
                    "status": role_run.get("status"),
                    "work_package": metadata.get("work_package") or {},
                    "handoff": metadata.get("handoff") or {},
                    "normalized_result": normalized_result,
                },
            )
            proposals.append(proposal.model_dump(mode="json"))
        return proposals

    @staticmethod
    def _proposal_kind_for_role(role_id: str) -> str:
        value = role_id.lower()
        if "risk" in value or "watch" in value:
            return "risk"
        if "lesson" in value or "knowledge" in value:
            return "knowledge"
        if "memory" in value or "context" in value or "garden" in value:
            return "memory"
        if "quality" in value or "replay" in value:
            return "replay_case"
        if "brief" in value or "follow" in value or "customer" in value or "account" in value:
            return "follow_up"
        if "draft" in value:
            return "draft"
        if "developer" in value or "ship" in value or "runbook" in value:
            return "runbook"
        return "task"

    @staticmethod
    def _preview_text(value: str, *, limit: int = 800) -> str:
        text = str(value or "").strip()
        if len(text) <= limit:
            return text
        return text[: max(1, limit - 3)].rstrip() + "..."

    @staticmethod
    def _handoff_output_text(
        value: str,
        *,
        limit: int = HANDOFF_OUTPUT_CHARS,
    ) -> tuple[str, bool, int]:
        text = str(value or "").strip()
        if not text:
            return "", False, 0
        if len(text) <= limit:
            return text, False, len(text)
        return text[: max(1, limit - 3)].rstrip() + "...", True, len(text)

    @staticmethod
    def _spec_fingerprint(spec: WorkforceSpec) -> str:
        payload = json.dumps(spec.model_dump(mode="json"), ensure_ascii=True, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


__all__ = ["WorkforceRunner"]
