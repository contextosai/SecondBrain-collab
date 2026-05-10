"""Skill resolution helpers for workforce role SOPs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from brain.skills.discovery import resolve_skill_roots
from brain.skills.runtime import list_metadata, load_selected


@dataclass(frozen=True)
class ResolvedWorkforceSkill:
    ref: str
    name: str
    description: str
    body: str
    path: str


def resolve_workforce_skills(
    refs: list[str],
    *,
    settings: Any,
) -> tuple[list[ResolvedWorkforceSkill], list[str]]:
    """Resolve exact workforce skill refs into prompt-ready SOP blocks."""

    resolved: list[ResolvedWorkforceSkill] = []
    missing: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        normalized = str(ref).strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        skill = _resolve_workflow_skill(normalized) or _resolve_pack_skill(
            normalized, settings=settings
        )
        if skill is None:
            missing.append(normalized)
            continue
        resolved.append(skill)
    return resolved, missing


def format_workforce_skill_context(skills: list[ResolvedWorkforceSkill]) -> str:
    """Render resolved workforce SOPs for a role prompt."""

    if not skills:
        return "No explicit role SOPs were declared."
    blocks: list[str] = []
    for skill in skills:
        body = skill.body.strip()
        if len(body) > 4000:
            body = body[:4000].rstrip() + "\n[truncated]"
        blocks.extend(
            [
                f"### {skill.ref}",
                f"- name: {skill.name}",
                f"- description: {skill.description or 'No description provided.'}",
                f"- source: {skill.path}",
                "",
                body or "_No instructions provided._",
                "",
            ]
        )
    return "\n".join(blocks).strip()


def _resolve_workflow_skill(ref: str) -> ResolvedWorkforceSkill | None:
    if not ref.startswith("workflow/"):
        return None
    slug = ref.split("/", 1)[1].strip()
    if not slug:
        return None
    path = Path(__file__).resolve().parents[1] / "skills" / "workflow" / f"{slug}.md"
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    name = slug
    description = ""
    body = text
    if text.startswith("---"):
        try:
            end = text.index("---", 3)
            payload = yaml.safe_load(text[3:end].strip()) or {}
            if isinstance(payload, dict):
                name = str(payload.get("name") or slug).strip() or slug
                description = str(payload.get("description") or "").strip()
            body = text[end + 3 :].strip()
        except Exception:  # noqa: BLE001
            body = text
    return ResolvedWorkforceSkill(
        ref=ref,
        name=name,
        description=description,
        body=body,
        path=str(path),
    )


def _resolve_pack_skill(ref: str, *, settings: Any) -> ResolvedWorkforceSkill | None:
    roots = resolve_skill_roots(
        list(getattr(settings.skills, "roots", []) or []),
        include_codex_home=bool(getattr(settings.skills, "include_codex_home", False)),
        cwd=Path.cwd(),
    )
    manifests = list_metadata(roots)
    by_name = {manifest.name: manifest for manifest in manifests}
    manifest = by_name.get(ref)
    if manifest is None:
        return None
    loaded = load_selected(manifests, [ref])
    if not loaded:
        return None
    state = loaded[0]
    return ResolvedWorkforceSkill(
        ref=ref,
        name=manifest.name,
        description=manifest.description,
        body=state.body,
        path=str(manifest.path),
    )


__all__ = [
    "ResolvedWorkforceSkill",
    "format_workforce_skill_context",
    "resolve_workforce_skills",
]
