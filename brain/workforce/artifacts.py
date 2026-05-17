"""Markdown artifact writer for workforce continuity files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from brain.projects.store import ProjectStore
from brain.workforce.models import WorkforceSpec
from brain.workforce.store import WorkforceStore, utc_now


class WorkforceArtifactService:
    """Create reviewable Markdown artifacts backed by workforce DB state."""

    def __init__(self, *, settings: Any, store: WorkforceStore | None = None) -> None:
        self.settings = settings
        self.store = store or WorkforceStore(settings.paths.db_path)
        self.root = Path(settings.paths.state_dir) / "workforce"

    def workforce_root(self, workforce_id: str) -> Path:
        return self.root / workforce_id

    def write_initial_artifacts(
        self,
        *,
        spec: WorkforceSpec,
        run_id: str,
        selected_projects: list[dict[str, Any]],
        work_graph: dict[str, Any],
    ) -> dict[str, str]:
        base = self.workforce_root(spec.id)
        base.mkdir(parents=True, exist_ok=True)
        project_store = ProjectStore(self.settings.paths.db_path)
        artifacts: dict[str, str] = {}

        if spec.memory.evergreen or spec.memory.task_registry or spec.memory.flow:
            for project in selected_projects:
                project_id = str(project.get("project_id") or "").strip()
                if not project_id:
                    continue
                project_root = base / "projects" / project_id
                project_root.mkdir(parents=True, exist_ok=True)
                if spec.memory.evergreen:
                    path = project_root / "evergreen.md"
                    path.write_text(
                        self._project_evergreen(spec, run_id, project, work_graph),
                        encoding="utf-8",
                    )
                    artifacts[f"{project_id}:evergreen"] = str(path)
                    project_store.add_knowledge_source(
                        project_id,
                        str(path),
                        title=f"{spec.title} evergreen",
                        summary="Generated workforce continuity document.",
                        tags=["workforce", spec.id, "evergreen"],
                        metadata={"workforce_id": spec.id, "artifact": "evergreen"},
                    )
                if spec.memory.task_registry:
                    path = project_root / "task-registry.md"
                    path.write_text(
                        self._project_task_registry(spec, run_id, project, work_graph),
                        encoding="utf-8",
                    )
                    artifacts[f"{project_id}:task_registry"] = str(path)
                    project_store.add_knowledge_source(
                        project_id,
                        str(path),
                        title=f"{spec.title} task registry",
                        summary="Generated workforce task registry.",
                        tags=["workforce", spec.id, "task-registry"],
                        metadata={"workforce_id": spec.id, "artifact": "task_registry"},
                    )
                if spec.memory.flow:
                    path = project_root / "flow.md"
                    path.write_text(
                        self._project_flow(spec, run_id, project),
                        encoding="utf-8",
                    )
                    artifacts[f"{project_id}:flow"] = str(path)
                    project_store.add_knowledge_source(
                        project_id,
                        str(path),
                        title=f"{spec.title} flow",
                        summary="Generated workforce flow map.",
                        tags=["workforce", spec.id, "flow"],
                        metadata={"workforce_id": spec.id, "artifact": "flow"},
                    )

        dashboard = base / "portfolio-dashboard.md"
        dashboard.write_text(
            self.render_dashboard(
                spec=spec,
                run_id=run_id,
                selected_projects=selected_projects,
                work_graph=work_graph,
                role_runs=[],
                proposals=[],
            ),
            encoding="utf-8",
        )
        artifacts["dashboard"] = str(dashboard)

        if spec.memory.lessons:
            lessons = base / "lessons-learned.md"
            lessons.write_text(self.render_lessons(spec.id), encoding="utf-8")
            artifacts["lessons"] = str(lessons)
        return artifacts

    def write_dashboard(
        self,
        *,
        spec: WorkforceSpec,
        run_id: str,
        selected_projects: list[dict[str, Any]],
        work_graph: dict[str, Any],
        role_runs: list[dict[str, Any]],
        proposals: list[dict[str, Any]] | None = None,
    ) -> str:
        path = self.workforce_root(spec.id) / "portfolio-dashboard.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            self.render_dashboard(
                spec=spec,
                run_id=run_id,
                selected_projects=selected_projects,
                work_graph=work_graph,
                role_runs=role_runs,
                proposals=proposals or [],
            ),
            encoding="utf-8",
        )
        return str(path)

    def write_lessons(self, workforce_id: str) -> str:
        path = self.workforce_root(workforce_id) / "lessons-learned.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render_lessons(workforce_id), encoding="utf-8")
        return str(path)

    def write_role_output(
        self,
        *,
        spec: WorkforceSpec,
        run_id: str,
        role_id: str,
        session_id: str,
        output: str,
        normalized_result: dict[str, Any],
        error: str = "",
    ) -> str:
        path = (
            self.workforce_root(spec.id)
            / "runs"
            / run_id
            / "roles"
            / f"{self._safe_filename(role_id)}-output.md"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            f"# {spec.title}: {role_id} Output",
            "",
            f"- workforce_id: {spec.id}",
            f"- run_id: {run_id}",
            f"- role_id: {role_id}",
            f"- session_id: {session_id}",
            f"- generated_at: {utc_now()}",
            "",
            "## Normalized Result",
            "",
            "```json",
            json.dumps(normalized_result, ensure_ascii=False, indent=2, sort_keys=True),
            "```",
            "",
        ]
        if error:
            lines.extend(["## Error", "", error.strip(), ""])
        lines.extend(["## Raw Output", "", output.strip() or "_No output captured._", ""])
        path.write_text("\n".join(lines), encoding="utf-8")
        return str(path)

    def render_dashboard(
        self,
        *,
        spec: WorkforceSpec,
        run_id: str,
        selected_projects: list[dict[str, Any]],
        work_graph: dict[str, Any],
        role_runs: list[dict[str, Any]],
        proposals: list[dict[str, Any]] | None = None,
    ) -> str:
        proposals = proposals or []
        lines = [
            f"# {spec.title} Dashboard",
            "",
            f"- workforce_id: {spec.id}",
            f"- run_id: {run_id}",
            f"- generated_at: {utc_now()}",
            f"- selected_projects: {len(selected_projects)}",
            "",
            "## Selected Projects",
        ]
        if selected_projects:
            for project in selected_projects:
                lines.append(
                    f"- {project.get('name') or project.get('project_id')} "
                    f"({project.get('project_id')}) status={project.get('status', 'active')}"
                )
        else:
            lines.append("- No projects selected.")

        top_items = list(work_graph.get("top_items") or [])[:10]
        lines.extend(["", "## Top Work Graph Items"])
        if top_items:
            for item in top_items:
                lines.append(
                    f"- {item.get('title', 'Work item')} "
                    f"[{item.get('entity_type', 'entity')}] score={item.get('score', '-')}"
                )
        else:
            lines.append("- No ranked work graph items.")

        lines.extend(["", "## Role Runs"])
        if role_runs:
            for role in role_runs:
                lines.append(
                    f"- {role.get('role_id')} status={role.get('status')} "
                    f"session={role.get('session_id') or '-'}"
                )
                if role.get("artifact_uri"):
                    lines.append(f"  - artifact: {role.get('artifact_uri')}")
        else:
            lines.append("- Role runs not launched yet.")

        lines.extend(["", "## Review Proposals"])
        if proposals:
            for proposal in proposals[:20]:
                lines.append(
                    f"- {proposal.get('title', 'Proposal')} "
                    f"[{proposal.get('kind', 'task')}] status={proposal.get('status', 'proposed')}"
                )
        else:
            lines.append("- No review proposals recorded for this run.")

        lines.extend(
            [
                "",
                "## Operating Notes",
                "- This artifact is generated from SQLite workforce state.",
                "- Manual edits are not imported in v1; add durable context through project instructions or project knowledge.",  # noqa: E501
            ]
        )
        return "\n".join(lines) + "\n"

    def render_lessons(self, workforce_id: str) -> str:
        lessons = self.store.list_lessons(workforce_id=workforce_id, limit=200)
        lines = [
            f"# {workforce_id} Lessons Learned",
            "",
            f"- generated_at: {utc_now()}",
            "",
        ]
        if not lessons:
            lines.append("No lessons recorded yet.")
            return "\n".join(lines) + "\n"
        for lesson in lessons:
            lines.extend(
                [
                    f"## {lesson['title']}",
                    "",
                    f"- lesson_id: {lesson['lesson_id']}",
                    f"- status: {lesson['status']}",
                    f"- project_id: {lesson.get('project_id') or '-'}",
                    "",
                    str(lesson.get("body") or "").strip() or "_No detail captured._",
                    "",
                ]
            )
        return "\n".join(lines).rstrip() + "\n"

    @staticmethod
    def _safe_filename(value: str) -> str:
        cleaned = "".join(char if char.isalnum() or char in {"-", "_"} else "-" for char in value)
        return cleaned.strip("-_") or "role"

    def _project_evergreen(
        self,
        spec: WorkforceSpec,
        run_id: str,
        project: dict[str, Any],
        work_graph: dict[str, Any],
    ) -> str:
        project_id = str(project.get("project_id") or "")
        top_items = [
            item
            for item in list(work_graph.get("top_items") or [])
            if str(item.get("project_id") or "") == project_id
        ][:8]
        lines = [
            f"# {project.get('name') or project_id} Evergreen",
            "",
            f"- workforce_id: {spec.id}",
            f"- run_id: {run_id}",
            f"- generated_at: {utc_now()}",
            f"- project_id: {project_id}",
            f"- status: {project.get('status', 'active')}",
            f"- priority: {project.get('priority', 'medium')}",
            "",
            "## Current Understanding",
            str(project.get("description") or "No project description is configured.").strip(),
            "",
            "## Current Focus",
        ]
        if top_items:
            for item in top_items:
                lines.append(f"- {item.get('title', 'Work item')} ({item.get('why', '')})")
        else:
            lines.append("- No project-specific focus item was ranked in this run.")
        return "\n".join(lines) + "\n"

    def _project_task_registry(
        self,
        spec: WorkforceSpec,
        run_id: str,
        project: dict[str, Any],
        work_graph: dict[str, Any],
    ) -> str:
        project_id = str(project.get("project_id") or "")
        items = [
            item
            for item in list(work_graph.get("top_items") or [])
            if str(item.get("project_id") or "") == project_id
        ][:12]
        lines = [
            f"# {project.get('name') or project_id} Task Registry",
            "",
            f"- workforce_id: {spec.id}",
            f"- run_id: {run_id}",
            f"- generated_at: {utc_now()}",
            "",
            "| Status | Item | Source |",
            "| --- | --- | --- |",
        ]
        if items:
            for item in items:
                lines.append(
                    f"| review | {str(item.get('title') or 'Work item').replace('|', '/')} "
                    f"| {item.get('entity_type', 'work_graph')} |"
                )
        else:
            lines.append("| review | No ranked project items | workforce |")
        return "\n".join(lines) + "\n"

    def _project_flow(
        self,
        spec: WorkforceSpec,
        run_id: str,
        project: dict[str, Any],
    ) -> str:
        role_names = " --> ".join(role.id for role in spec.roles)
        final_role = spec.roles[-1].id
        return (
            "\n".join(
                [
                    f"# {project.get('name') or project.get('project_id')} Workforce Flow",
                    "",
                    f"- workforce_id: {spec.id}",
                    f"- run_id: {run_id}",
                    f"- generated_at: {utc_now()}",
                    "",
                    "```mermaid",
                    "flowchart LR",
                    f"  work_graph[Work Graph] --> {spec.roles[0].id}",
                    f"  {role_names}",
                    f"  {final_role} --> review[Human Review]",
                    "```",
                    "",
                    "External writes are disabled in v1 unless a future role explicitly opts into governed adapters.",  # noqa: E501
                ]
            )
            + "\n"
        )


__all__ = ["WorkforceArtifactService"]
