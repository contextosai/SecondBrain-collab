"""Project workspace access decisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from brain.projects.models import Project
from brain.projects.store import ProjectStore


LOCAL_OWNER_IDS = {"", "local_ui", "local_cli", "cli", "serve"}
VIEW_ROLES = {"can_use", "can_edit", "owner"}
EDIT_ROLES = {"can_edit", "owner"}


@dataclass(frozen=True)
class ProjectAccessDecision:
    allowed: bool
    actor_id: str
    project_id: str
    action: str
    role: str = ""
    reason: str = ""


def normalize_actor_id(value: str | None) -> str:
    return str(value or "").strip().lower()


def project_access_decision(
    store: ProjectStore,
    project_id: str,
    actor_id: str | None,
    *,
    action: str = "use",
) -> ProjectAccessDecision:
    project = store.get_project(project_id)
    if project is None:
        raise KeyError(project_id)
    return project_access_decision_from_payload(
        project=project,
        members=store.list_members(project_id, status="active"),
        actor_id=actor_id,
        action=action,
    )


def project_access_decision_from_payload(
    *,
    project: Project,
    members: list[dict[str, Any]],
    actor_id: str | None,
    action: str = "use",
) -> ProjectAccessDecision:
    actor = normalize_actor_id(actor_id)
    action = "edit" if action == "edit" else "use"
    project_id = project.project_id
    role = _member_role(members, actor)

    if actor in LOCAL_OWNER_IDS:
        return ProjectAccessDecision(
            True,
            actor,
            project_id,
            action,
            role="owner",
            reason="local operator access",
        )

    if role:
        allowed_roles = EDIT_ROLES if action == "edit" else VIEW_ROLES
        if role in allowed_roles:
            return ProjectAccessDecision(
                True,
                actor,
                project_id,
                action,
                role=role,
                reason=f"member role {role}",
            )
        return ProjectAccessDecision(
            False,
            actor,
            project_id,
            action,
            role=role,
            reason=f"member role {role} cannot {action}",
        )

    if action != "edit" and project.visibility == "organization":
        return ProjectAccessDecision(
            True,
            actor,
            project_id,
            action,
            role="can_use",
            reason="organization-visible project",
        )

    reason = (
        "project requires can_edit membership"
        if action == "edit"
        else "project is private or member-shared"
    )
    return ProjectAccessDecision(False, actor, project_id, action, reason=reason)


def _member_role(members: list[dict[str, Any]], actor: str) -> str:
    if not actor:
        return ""
    for member in members:
        member_id = normalize_actor_id(str(member.get("member_id") or ""))
        if member_id == actor:
            return str(member.get("role") or "can_use").strip()
    return ""
