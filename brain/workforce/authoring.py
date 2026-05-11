"""Authoring helpers for review-first local workforce overlays."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from brain.agent.tools import AgentToolRegistry
from brain.config import Settings, get_repo_root, get_settings
from brain.providers.provider_registry import provider_names
from brain.skills.discovery import load_workflow_skills
from brain.workforce.models import WorkforceSpec, parse_workforce_payload
from brain.workforce.registry import WorkforceRegistry
from brain.workforce.skills import resolve_workforce_skills


class WorkforceAuthoringService:
    """Validate and save user-authored review-first workforce specs."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        registry: WorkforceRegistry | None = None,
        overlay_dir: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.registry = registry or WorkforceRegistry(settings=self.settings)
        self.overlay_dir = (overlay_dir or Path("~/.secondbrain/workforces")).expanduser().resolve()
        self.repo_root = get_repo_root().resolve()

    def capabilities(self) -> dict[str, Any]:
        workflow_skills = []
        for record in load_workflow_skills():
            ref = f"workflow/{record.name}"
            workflow_skills.append(
                {
                    "ref": ref,
                    "name": record.name,
                    "description": record.description,
                    "source_dir": str(record.source_dir),
                }
            )
        return {
            "toolsets": sorted(AgentToolRegistry.AVAILABLE_TOOL_SETS),
            "workflow_skills": workflow_skills,
            "providers": provider_names(),
            "overlay_dir": str(self.overlay_dir),
            "review_first_defaults": {
                "provider": "local",
                "permission_mode": "ask",
                "approval_mode": "ask",
                "write_capable": False,
                "engine": "native",
                "runner_kind": "chat",
            },
        }

    def templates(self) -> list[dict[str, Any]]:
        templates = [
            {
                "template_id": "blank_review_team",
                "title": "Blank Review Team",
                "description": "Start from one local review role and add more roles as needed.",
                "source_workforce_id": None,
                "spec": self._blank_template(),
            }
        ]
        template_ids = {
            "portfolio_scouts": "portfolio",
            "customer_success_scouts": "customer_success",
            "daily_operator_briefing": "daily_briefing",
            "context_gardeners": "context",
            "quality_guardians": "quality",
            "integration_watchtower": "integration",
            "developer_shiproom": "developer_shiproom",
        }
        for row in self.registry.list_workforces(include_disabled=True):
            template_id = template_ids.get(row.spec.id)
            if not template_id:
                continue
            templates.append(
                {
                    "template_id": template_id,
                    "title": row.spec.title,
                    "description": row.spec.description,
                    "source_workforce_id": row.spec.id,
                    "spec": self._template_payload(row.spec),
                }
            )
        return templates

    def validate_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        errors: list[str] = []
        normalized: dict[str, Any] | None = None
        yaml_preview = ""
        spec: WorkforceSpec | None = None
        try:
            spec = parse_workforce_payload(payload)
        except ValidationError as exc:
            errors.extend(error["msg"] for error in exc.errors())
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
        if spec is not None:
            errors.extend(self._review_first_errors(spec))
            if not errors:
                spec = self._normalize_review_first(spec)
            errors.extend(self._reference_errors(spec))
            normalized = spec.model_dump(mode="json", exclude_none=True)
            yaml_preview = self.render_yaml(spec)
        return {
            "valid": not errors,
            "errors": errors,
            "spec": normalized,
            "yaml": yaml_preview,
        }

    def create(self, payload: dict[str, Any], *, overwrite: bool = False) -> dict[str, Any]:
        result = self.validate_payload(payload)
        if not result["valid"] or not isinstance(result.get("spec"), dict):
            return result | {"created": False, "path": ""}
        spec = parse_workforce_payload(result["spec"])
        path = self.overlay_path_for_id(spec.id)
        if path.exists() and not overwrite:
            return result | {
                "valid": False,
                "created": False,
                "path": str(path),
                "errors": [f"workforce overlay already exists: {spec.id}"],
            }
        if (
            not overwrite
            and self.registry.get_workforce(spec.id, include_disabled=True) is not None
        ):
            return result | {
                "valid": False,
                "created": False,
                "path": str(path),
                "errors": [f"workforce id already exists: {spec.id}"],
            }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(result["yaml"]), encoding="utf-8")
        self.registry.refresh_cache()
        row = self.registry.get_workforce(spec.id, include_disabled=True)
        payload_out = row.spec.model_dump(mode="json") if row else spec.model_dump(mode="json")
        payload_out["source_path"] = row.source_path if row else str(path)
        payload_out["source_type"] = self.source_type(path)
        return result | {
            "created": True,
            "path": str(path),
            "workforce": payload_out,
        }

    def update(self, workforce_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        existing = self.registry.get_workforce(workforce_id, include_disabled=True)
        if existing is None:
            return {
                "valid": False,
                "updated": False,
                "path": "",
                "errors": [f"unknown workforce: {workforce_id}"],
            }
        existing_path = Path(existing.source_path).expanduser().resolve()
        if self.source_type(existing_path) != "local_overlay":
            return {
                "valid": False,
                "updated": False,
                "path": str(existing_path),
                "errors": ["built-in workforces are read-only; clone to a new id"],
            }
        result = self.validate_payload(payload)
        if not result["valid"] or not isinstance(result.get("spec"), dict):
            return result | {"updated": False, "path": str(existing_path)}
        spec = parse_workforce_payload(result["spec"])
        if spec.id != workforce_id:
            return result | {
                "valid": False,
                "updated": False,
                "path": str(existing_path),
                "errors": [f"payload id {spec.id!r} does not match route id {workforce_id!r}"],
            }
        expected_path = self.overlay_path_for_id(spec.id)
        if existing_path != expected_path:
            return result | {
                "valid": False,
                "updated": False,
                "path": str(existing_path),
                "errors": ["existing workforce path is not the canonical overlay path"],
            }
        existing_path.write_text(str(result["yaml"]), encoding="utf-8")
        self.registry.refresh_cache()
        row = self.registry.get_workforce(spec.id, include_disabled=True)
        payload_out = row.spec.model_dump(mode="json") if row else spec.model_dump(mode="json")
        payload_out["source_path"] = row.source_path if row else str(existing_path)
        payload_out["source_type"] = "local_overlay"
        return result | {
            "updated": True,
            "path": str(existing_path),
            "workforce": payload_out,
        }

    def overlay_path_for_id(self, workforce_id: str) -> Path:
        cleaned = str(workforce_id).strip()
        if not cleaned:
            raise ValueError("workforce id is required")
        path = (self.overlay_dir / f"{cleaned}.yaml").resolve()
        if not _is_within(path, self.overlay_dir):
            raise ValueError("resolved workforce path escaped overlay directory")
        return path

    def source_type(self, path: str | Path) -> str:
        resolved = Path(path).expanduser().resolve()
        if _is_within(resolved, self.overlay_dir):
            return "local_overlay"
        if _is_within(resolved, self.repo_root):
            return "built_in"
        return "external"

    @staticmethod
    def render_yaml(spec: WorkforceSpec) -> str:
        payload = spec.model_dump(mode="json", exclude_none=True)
        return yaml.safe_dump(payload, sort_keys=False, allow_unicode=False)

    def _reference_errors(self, spec: WorkforceSpec) -> list[str]:
        errors: list[str] = []
        skill_refs = sorted({ref for role in spec.roles for ref in role.skills})
        if skill_refs:
            _, missing = resolve_workforce_skills(skill_refs, settings=self.settings)
            errors.extend(f"unknown workforce skill reference: {ref}" for ref in missing)
        toolsets = sorted({toolset for role in spec.roles for toolset in role.toolsets})
        unknown_toolsets = sorted(set(toolsets) - AgentToolRegistry.AVAILABLE_TOOL_SETS)
        errors.extend(f"unknown workforce toolset: {toolset}" for toolset in unknown_toolsets)
        return errors

    @staticmethod
    def _review_first_errors(spec: WorkforceSpec) -> list[str]:
        errors: list[str] = []
        if spec.provider_policy.primary != "local":
            errors.append("provider_policy.primary must be local for UI-authored workforces")
        if any(provider != "local" for provider in spec.provider_policy.fallbacks):
            errors.append("provider_policy.fallbacks must be empty or local-only")
        for role in spec.roles:
            prefix = f"role {role.id}: "
            if role.provider not in {None, "local"}:
                errors.append(prefix + "provider must be local")
            if role.permission_mode != "ask":
                errors.append(prefix + "permission_mode must be ask")
            if role.approval_mode not in {None, "ask"}:
                errors.append(prefix + "approval_mode must be ask")
            if role.write_capable:
                errors.append(prefix + "write_capable must be false")
            if role.engine != "native":
                errors.append(prefix + "engine must be native")
            if role.runner_kind == "bridge":
                errors.append(prefix + "runner_kind must not be bridge")
        return errors

    @staticmethod
    def _normalize_review_first(spec: WorkforceSpec) -> WorkforceSpec:
        roles = [
            role.model_copy(
                update={
                    "provider": "local",
                    "permission_mode": "ask",
                    "approval_mode": "ask",
                    "write_capable": False,
                    "engine": "native",
                    "runner_kind": role.runner_kind if role.runner_kind != "bridge" else "chat",
                }
            )
            for role in spec.roles
        ]
        provider_policy = spec.provider_policy.model_copy(
            update={"primary": "local", "fallbacks": []}
        )
        return spec.model_copy(update={"roles": roles, "provider_policy": provider_policy})

    @staticmethod
    def _blank_template() -> dict[str, Any]:
        return {
            "id": "my_review_workforce",
            "version": "1.0.0",
            "title": "My Review Workforce",
            "description": "Local review-first workforce for recurring project checks.",
            "tags": ["local", "review"],
            "project_selector": {"active": True, "limit": 10},
            "memory": {"evergreen": True, "task_registry": True, "flow": True, "lessons": True},
            "provider_policy": {"primary": "local", "fallbacks": []},
            "roles": [
                {
                    "id": "reviewer",
                    "goal": "Review selected projects and propose safe next actions for human approval.",  # noqa: E501
                    "skills": ["workflow/open-loops"],
                    "toolsets": ["projects", "workflow"],
                    "engine": "native",
                    "runner_kind": "chat",
                    "provider": "local",
                    "permission_mode": "ask",
                    "approval_mode": "ask",
                    "write_capable": False,
                    "runtime_budget_minutes": 20,
                }
            ],
        }

    @staticmethod
    def _template_payload(spec: WorkforceSpec) -> dict[str, Any]:
        payload = spec.model_dump(mode="json", exclude_none=True)
        payload["id"] = f"my_{spec.id}"
        payload["title"] = f"My {spec.title}"
        payload["schedule"] = None
        return payload


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


__all__ = ["WorkforceAuthoringService"]
