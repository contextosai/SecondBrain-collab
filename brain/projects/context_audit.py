"""Deterministic audit for project context layering."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brain.profile.model import load_profile
from brain.projects.store import ProjectStore
from brain.superpowers import workspace_context

_PROJECT_FACETS: dict[str, tuple[str, ...]] = {
    "purpose": ("purpose", "goal", "objective", "outcome", "why"),
    "audience": ("audience", "customer", "client", "stakeholder", "user"),
    "voice": ("tone", "voice", "style", "writing", "format"),
    "workflow": ("workflow", "process", "cadence", "steps", "ritual", "routine"),
    "avoid": ("avoid", "never", "do not", "don't", "dont", "constraint"),
}

_NEGATIVE_PREFERENCE_TERMS = (
    "avoid",
    "blocked",
    "constraint",
    "dislike",
    "do_not",
    "dont",
    "don't",
    "excluded",
    "never",
    "no_",
    "prefer_not",
)


@dataclass(frozen=True)
class ContextAuditItem:
    """One deterministic context-layer finding."""

    layer: str
    status: str
    score: float
    message: str
    recommendation: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "status": self.status,
            "score": self.score,
            "message": self.message,
            "recommendation": self.recommendation,
            "evidence": self.evidence,
        }


def audit_project_context(
    settings: Any,
    project_id: str,
    *,
    knowledge_source_limit: int = 12,
) -> dict[str, Any]:
    """Audit whether a project has the context layers needed for reliable chat."""

    store = ProjectStore(settings.paths.db_path)
    project = store.get_project(project_id)
    if project is None:
        raise KeyError(project_id)

    knowledge_sources = store.list_knowledge_sources(project_id, status="active")
    project_tasks = store.list_tasks(project_id=project_id)
    items = [
        _audit_global_profile(settings),
        _audit_workspace_context(),
        _audit_project_instructions(project.instructions),
        _audit_project_knowledge(
            knowledge_sources,
            knowledge_source_limit=knowledge_source_limit,
        ),
        _audit_project_routines(project_tasks),
    ]
    score = round(sum(item.score for item in items) / len(items), 2)
    status = _overall_status(items, score)
    recommendations = [
        item.recommendation
        for item in items
        if item.recommendation and item.status in {"missing", "warn"}
    ]

    return {
        "project": {
            "project_id": project.project_id,
            "name": project.name,
            "status": project.status,
            "visibility": project.visibility,
            "knowledge_mode": project.knowledge_mode,
        },
        "status": status,
        "score": score,
        "layers": [item.to_dict() for item in items],
        "recommendations": recommendations,
    }


def _audit_global_profile(settings: Any) -> ContextAuditItem:
    profile_path = settings.paths.vault / "USER.md"
    profile_exists = profile_path.exists()
    profile = load_profile(settings.paths.vault)
    preference_items = profile.iter_preference_items()
    negative_preferences = [
        key for key, value in preference_items if _looks_like_negative_preference(key, value)
    ]
    identity_fields = {
        "name": bool(profile.name.strip()),
        "email": bool(profile.email.strip()),
        "timezone": profile_exists and bool(profile.timezone.strip()),
        "team": bool(profile.team.strip()),
    }
    identity_count = sum(1 for present in identity_fields.values() if present)

    if identity_count >= 2 and preference_items and negative_preferences:
        return ContextAuditItem(
            layer="global_profile",
            status="ok",
            score=1.0,
            message="Profile has identity, preferences, and explicit negative preferences.",
            evidence={
                "profile_exists": profile_exists,
                "identity_fields": identity_fields,
                "preference_count": len(preference_items),
                "negative_preference_count": len(negative_preferences),
            },
        )
    if identity_count or preference_items:
        return ContextAuditItem(
            layer="global_profile",
            status="warn",
            score=0.6,
            message="Profile exists but is missing either clear identity or negative preferences.",
            recommendation=(
                "Update vault/USER.md with identity plus explicit avoid/never/do-not preferences."
            ),
            evidence={
                "profile_exists": profile_exists,
                "identity_fields": identity_fields,
                "preference_count": len(preference_items),
                "negative_preference_count": len(negative_preferences),
            },
        )
    return ContextAuditItem(
        layer="global_profile",
        status="missing",
        score=0.0,
        message="No durable user profile context was found.",
        recommendation="Create vault/USER.md with identity, stable preferences, and constraints.",
        evidence={
            "profile_exists": profile_exists,
            "identity_fields": identity_fields,
            "preference_count": 0,
            "negative_preference_count": 0,
        },
    )


def _audit_workspace_context() -> ContextAuditItem:
    enabled = workspace_context.is_enabled()
    text = workspace_context.load_workspace_context()
    path = workspace_context.workspace_context_path()
    if text:
        return ContextAuditItem(
            layer="workspace_context",
            status="ok",
            score=1.0,
            message="Standing workspace context is configured.",
            evidence={"path": str(path), "characters": len(text), "enabled": enabled},
        )
    if not enabled:
        return ContextAuditItem(
            layer="workspace_context",
            status="warn",
            score=0.4,
            message="Standing workspace context is disabled.",
            recommendation="Enable workspace context when shared operating defaults should apply.",
            evidence={"path": str(path), "enabled": enabled},
        )
    return ContextAuditItem(
        layer="workspace_context",
        status="warn",
        score=0.5,
        message="No standing workspace context file is configured.",
        recommendation="Use `sb workspace-context set` for stable team or operator defaults.",
        evidence={"path": str(path), "enabled": enabled},
    )


def _audit_project_instructions(instructions: str) -> ContextAuditItem:
    text = instructions.strip()
    if not text:
        return ContextAuditItem(
            layer="project_instructions",
            status="missing",
            score=0.0,
            message="Project instructions are empty.",
            recommendation=(
                "Add project instructions covering purpose, audience, tone, workflow, and avoid rules."
            ),
            evidence={"characters": 0, "matched_facets": []},
        )

    matched_facets = _matched_instruction_facets(text)
    score = round(len(matched_facets) / len(_PROJECT_FACETS), 2)
    if score >= 0.8:
        return ContextAuditItem(
            layer="project_instructions",
            status="ok",
            score=1.0,
            message="Project instructions cover the major operating facets.",
            evidence={"characters": len(text), "matched_facets": matched_facets},
        )
    return ContextAuditItem(
        layer="project_instructions",
        status="warn",
        score=max(0.4, score),
        message="Project instructions exist but do not cover enough operating facets.",
        recommendation=(
            "Expand instructions with purpose, audience, voice/style, workflow cadence, and avoid rules."
        ),
        evidence={"characters": len(text), "matched_facets": matched_facets},
    )


def _audit_project_knowledge(
    knowledge_sources: list[dict[str, Any]],
    *,
    knowledge_source_limit: int,
) -> ContextAuditItem:
    source_count = len(knowledge_sources)
    summarized_count = sum(1 for source in knowledge_sources if str(source.get("summary") or ""))
    titled_count = sum(1 for source in knowledge_sources if str(source.get("title") or ""))
    evidence = {
        "active_source_count": source_count,
        "summarized_source_count": summarized_count,
        "titled_source_count": titled_count,
        "knowledge_source_limit": knowledge_source_limit,
    }
    if source_count == 0:
        return ContextAuditItem(
            layer="project_knowledge",
            status="missing",
            score=0.0,
            message="No active curated knowledge sources are linked to the project.",
            recommendation=(
                "Link a small set of current briefs, examples, decisions, or source files with summaries."
            ),
            evidence=evidence,
        )
    if source_count > knowledge_source_limit:
        return ContextAuditItem(
            layer="project_knowledge",
            status="warn",
            score=0.6,
            message="The project has many active knowledge sources; context may need curation.",
            recommendation=(
                "Archive stale sources or switch noisy projects to retrieval mode with concise summaries."
            ),
            evidence=evidence,
        )
    minimum_summaries = min(3, source_count)
    if summarized_count < minimum_summaries:
        return ContextAuditItem(
            layer="project_knowledge",
            status="warn",
            score=0.7,
            message="Project knowledge is linked but under-summarized.",
            recommendation="Add one-line summaries to the most important project knowledge sources.",
            evidence=evidence,
        )
    return ContextAuditItem(
        layer="project_knowledge",
        status="ok",
        score=1.0,
        message="Project has a curated, summarized knowledge set.",
        evidence=evidence,
    )


def _audit_project_routines(project_tasks: list[dict[str, Any]]) -> ContextAuditItem:
    recurring_tasks = [task for task in project_tasks if str(task.get("recurrence") or "").strip()]
    if recurring_tasks:
        return ContextAuditItem(
            layer="project_routines",
            status="ok",
            score=1.0,
            message="Project has at least one recurring routine.",
            evidence={
                "task_count": len(project_tasks),
                "recurring_task_count": len(recurring_tasks),
            },
        )
    if project_tasks:
        return ContextAuditItem(
            layer="project_routines",
            status="warn",
            score=0.5,
            message="Project has tasks but no recurring review or upkeep routine.",
            recommendation="Add a recurring project review task for status, stale context, and next actions.",
            evidence={"task_count": len(project_tasks), "recurring_task_count": 0},
        )
    return ContextAuditItem(
        layer="project_routines",
        status="warn",
        score=0.3,
        message="No project tasks or recurring routines are linked.",
        recommendation="Create a recurring review task so project context stays current.",
        evidence={"task_count": 0, "recurring_task_count": 0},
    )


def _matched_instruction_facets(instructions: str) -> list[str]:
    normalized = instructions.lower()
    return [
        facet
        for facet, terms in _PROJECT_FACETS.items()
        if any(term in normalized for term in terms)
    ]


def _looks_like_negative_preference(key: str, value: str) -> bool:
    normalized = f"{key} {value}".lower().replace("-", "_").replace(" ", "_")
    return any(term in normalized for term in _NEGATIVE_PREFERENCE_TERMS)


def _overall_status(items: list[ContextAuditItem], score: float) -> str:
    if any(item.status == "missing" for item in items):
        return "missing"
    if any(item.status == "warn" for item in items) or score < 0.8:
        return "warn"
    return "ok"
