"""Versioned source-content editor routes for the serve daemon."""

from __future__ import annotations

import base64
import hashlib
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from brain.config import get_repo_root
from brain.prompts.backends.minimal import variables_used_in_text
from brain.prompts.models import PromptSpec
from brain.prompts.store import PromptStore
from brain.skills.validator import SkillValidationSeverity, validate_skill_folder
from brain.utils.atomic_write import atomic_write_text

from ..auth import require_auth
from ..services import ServeServices

ContentKind = Literal[
    "skill",
    "workflow_skill",
    "prompt_spec",
    "marketing_prompt",
    "template_markdown",
]


@dataclass(frozen=True)
class ContentArtifact:
    kind: ContentKind
    path: Path
    rel_path: str
    title: str
    language: Literal["markdown", "yaml"]

    @property
    def artifact_id(self) -> str:
        return _encode_artifact_id(self.rel_path)


class ContentDiagnostic(BaseModel):
    severity: Literal["error", "warning"]
    rule: str
    message: str
    path: str | None = None
    line: int | None = None


class ContentValidationResult(BaseModel):
    artifact_id: str
    status: Literal["valid", "warning", "error"]
    diagnostics: list[ContentDiagnostic] = Field(default_factory=list)
    preview: str = ""


class ContentValidateBody(BaseModel):
    content: str


class ContentSaveBody(BaseModel):
    content: str
    base_hash: str = Field(min_length=64, max_length=64)


class ContentVersionBody(BaseModel):
    message: str = Field(min_length=1, max_length=240)


_MARKDOWN_SUFFIXES = {".md", ".markdown"}
_YAML_SUFFIXES = {".yaml", ".yml"}
_SUPPORTED_SUFFIXES = _MARKDOWN_SUFFIXES | _YAML_SUFFIXES


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/content/artifacts")
    def list_artifacts(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        artifacts = _discover_artifacts(services)
        git_statuses = _git_status_map(artifacts)
        prompt_store = PromptStore()
        return {
            "artifacts": [
                _artifact_summary(
                    artifact,
                    services,
                    git_status=git_statuses.get(artifact.path, ""),
                    prompt_store=prompt_store,
                )
                for artifact in artifacts
            ],
            "total": len(artifacts),
        }

    @router.get("/content/artifacts/{artifact_id}")
    def get_artifact(request: Request, artifact_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        artifact = _artifact_for_id(services, artifact_id)
        return _artifact_detail(artifact, services)

    @router.post("/content/artifacts/{artifact_id}/validate")
    def validate_artifact(
        request: Request,
        artifact_id: str,
        body: ContentValidateBody,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        artifact = _artifact_for_id(services, artifact_id)
        return _validate_content(artifact, body.content).model_dump()

    @router.put("/content/artifacts/{artifact_id}")
    def save_artifact(
        request: Request,
        artifact_id: str,
        body: ContentSaveBody,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        artifact = _artifact_for_id(services, artifact_id)
        current = _read_text(artifact.path)
        current_hash = _content_hash(current)
        if body.base_hash != current_hash:
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "conflict",
                    "message": "Artifact changed on disk. Reload before saving.",
                    "current_hash": current_hash,
                    "current_content": current,
                },
            )

        validation = _validate_content(artifact, body.content)
        if any(item.severity == "error" for item in validation.diagnostics):
            raise HTTPException(
                status_code=422,
                detail={
                    "status": "invalid",
                    "diagnostics": [item.model_dump() for item in validation.diagnostics],
                },
            )

        atomic_write_text(artifact.path, body.content, mode=0o644)
        return _artifact_detail(artifact, services)

    @router.get("/content/artifacts/{artifact_id}/history")
    def artifact_history(request: Request, artifact_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        artifact = _artifact_for_id(services, artifact_id)
        return {
            "artifact_id": artifact.artifact_id,
            "history": _git_history(artifact),
        }

    @router.get("/content/artifacts/{artifact_id}/diff")
    def artifact_diff(request: Request, artifact_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        artifact = _artifact_for_id(services, artifact_id)
        return {
            "artifact_id": artifact.artifact_id,
            "diff": _git_diff(artifact),
        }

    @router.post("/content/artifacts/{artifact_id}/version")
    def create_artifact_version(
        request: Request,
        artifact_id: str,
        body: ContentVersionBody,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        artifact = _artifact_for_id(services, artifact_id)
        current = _read_text(artifact.path)
        validation = _validate_content(artifact, current)
        if any(item.severity == "error" for item in validation.diagnostics):
            raise HTTPException(
                status_code=422,
                detail={
                    "status": "invalid",
                    "diagnostics": [item.model_dump() for item in validation.diagnostics],
                },
            )
        result = _git_commit_artifact(artifact, body.message.strip())
        return {
            "artifact_id": artifact.artifact_id,
            "committed": result.get("committed", False),
            "commit": result.get("commit"),
            "message": result.get("message", ""),
            "history": _git_history(artifact),
        }

    return router


def _artifact_summary(
    artifact: ContentArtifact,
    services: ServeServices,
    *,
    git_status: str | None = None,
    prompt_store: PromptStore | None = None,
    validation: ContentValidationResult | None = None,
    include_last_commit: bool = False,
    include_preview: bool = False,
) -> dict[str, Any]:
    content = _read_text(artifact.path)
    if validation is None:
        validation = _validate_content(artifact, content, prompt_store=prompt_store)
    validation_payload = validation.model_dump()
    if not include_preview:
        validation_payload["preview"] = ""
    last_commit = _last_commit(artifact) if include_last_commit else None
    return {
        "artifact_id": artifact.artifact_id,
        "kind": artifact.kind,
        "title": artifact.title,
        "path": artifact.rel_path,
        "language": artifact.language,
        "base_hash": _content_hash(content),
        "git_status": _git_status(artifact) if git_status is None else git_status,
        "validation": validation_payload,
        "last_commit": last_commit,
        "metadata": _artifact_metadata(artifact, content, services),
    }


def _artifact_detail(artifact: ContentArtifact, services: ServeServices) -> dict[str, Any]:
    content = _read_text(artifact.path)
    validation = _validate_content(artifact, content)
    return {
        **_artifact_summary(
            artifact,
            services,
            validation=validation,
            include_last_commit=True,
            include_preview=True,
        ),
        "content": content,
        "preview": validation.preview,
    }


def _discover_artifacts(services: ServeServices) -> list[ContentArtifact]:
    content_root = _content_root()
    git_root = _git_root(content_root)
    if not _is_within(content_root, git_root):
        raise HTTPException(status_code=503, detail="Content root is outside the Git worktree.")

    artifacts: dict[Path, ContentArtifact] = {}

    def add(path: Path, kind: ContentKind) -> None:
        if not path.exists() or not path.is_file():
            return
        if path.suffix.lower() not in _SUPPORTED_SUFFIXES:
            return
        resolved = _safe_resolve(path)
        root = _allowed_root_for(resolved, services)
        if root is None or not _is_within(resolved, root):
            return
        if not _is_within(resolved, git_root):
            return
        rel_path = resolved.relative_to(content_root).as_posix()
        if resolved in artifacts:
            return
        artifacts[resolved] = ContentArtifact(
            kind=kind,
            path=resolved,
            rel_path=rel_path,
            title=_title_for(kind, resolved),
            language="yaml" if resolved.suffix.lower() in _YAML_SUFFIXES else "markdown",
        )

    skill_roots = _skill_roots(services)
    for root in skill_roots:
        if not root.exists() or not _is_within(root, content_root):
            continue
        for path in sorted(root.glob("*/SKILL.md")):
            add(path, "skill")

    workflow_root = content_root / "brain" / "skills" / "workflow"
    for path in sorted(workflow_root.glob("*.md")):
        add(path, "workflow_skill")

    prompt_root = content_root / "brain" / "prompts" / "specs"
    for path in sorted(prompt_root.rglob("*")):
        if path.is_file():
            add(path, "prompt_spec")

    marketing_prompt_root = content_root / "brain" / "marketing" / "prompts"
    for path in sorted(marketing_prompt_root.glob("*.md")):
        add(path, "marketing_prompt")

    template_root = content_root / "templates"
    for path in sorted(template_root.rglob("*.md")):
        add(path, "template_markdown")

    return sorted(artifacts.values(), key=lambda item: (item.kind, item.rel_path))


def _skill_roots(services: ServeServices) -> list[Path]:
    content_root = _content_root()
    roots = [content_root / "skills", content_root / ".claude" / "skills"]
    for raw in getattr(services.settings.skills, "roots", []):
        root = Path(raw)
        if not root.is_absolute():
            root = content_root / root
        roots.append(root)
    deduped: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        resolved = _safe_resolve(root)
        if resolved in seen:
            continue
        seen.add(resolved)
        deduped.append(resolved)
    return deduped


def _allowed_root_for(path: Path, services: ServeServices) -> Path | None:
    content_root = _content_root()
    roots = [
        *(root for root in _skill_roots(services) if root.exists()),
        content_root / "brain" / "skills" / "workflow",
        content_root / "brain" / "prompts" / "specs",
        content_root / "brain" / "marketing" / "prompts",
        content_root / "templates",
    ]
    for root in roots:
        resolved = _safe_resolve(root)
        if _is_within(path, resolved):
            return resolved
    return None


def _artifact_for_id(services: ServeServices, artifact_id: str) -> ContentArtifact:
    rel_path = _decode_artifact_id(artifact_id)
    expected = (_content_root() / rel_path).resolve()
    for artifact in _discover_artifacts(services):
        if artifact.path == expected:
            return artifact
    raise HTTPException(status_code=404, detail="Content artifact is not editable.")


def _encode_artifact_id(rel_path: str) -> str:
    raw = base64.urlsafe_b64encode(rel_path.encode("utf-8")).decode("ascii")
    return raw.rstrip("=")


def _decode_artifact_id(artifact_id: str) -> str:
    try:
        padded = artifact_id + ("=" * (-len(artifact_id) % 4))
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="Invalid content artifact id.") from exc
    rel = PurePosixPath(decoded)
    if rel.is_absolute() or any(part in {"", ".", ".."} for part in rel.parts):
        raise HTTPException(status_code=400, detail="Invalid content artifact path.")
    return rel.as_posix()


def _content_root() -> Path:
    return get_repo_root().expanduser().resolve()


def _safe_resolve(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _title_for(kind: ContentKind, path: Path) -> str:
    if kind == "skill":
        return path.parent.name
    if kind == "prompt_spec":
        name = path.name
        for suffix in (".prompt.yaml", ".prompt.yml", ".yaml", ".yml", ".md"):
            if name.endswith(suffix):
                return name[: -len(suffix)]
        return path.stem
    return path.stem


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=415, detail="Artifact is not UTF-8 text.") from exc


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _validation_status(
    diagnostics: list[ContentDiagnostic],
) -> Literal["valid", "warning", "error"]:
    if any(item.severity == "error" for item in diagnostics):
        return "error"
    if diagnostics:
        return "warning"
    return "valid"


def _validate_content(
    artifact: ContentArtifact,
    content: str,
    *,
    prompt_store: PromptStore | None = None,
) -> ContentValidationResult:
    diagnostics: list[ContentDiagnostic]
    preview = ""
    if artifact.kind == "skill":
        diagnostics = _validate_skill_content(artifact, content)
        preview = _markdown_body(content)
    elif artifact.kind == "workflow_skill":
        diagnostics = _validate_workflow_skill_content(artifact, content)
        preview = _markdown_body(content)
    elif artifact.kind == "prompt_spec":
        diagnostics, preview = _validate_prompt_content(
            artifact,
            content,
            prompt_store=prompt_store,
        )
    else:
        diagnostics = []
        preview = content if artifact.language == "markdown" else ""
    return ContentValidationResult(
        artifact_id=artifact.artifact_id,
        status=_validation_status(diagnostics),
        diagnostics=diagnostics,
        preview=preview,
    )


def _validate_skill_content(
    artifact: ContentArtifact,
    content: str,
) -> list[ContentDiagnostic]:
    with tempfile.TemporaryDirectory(prefix="sb-content-skill-") as tmp:
        skill_dir = Path(tmp) / artifact.path.parent.name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")
        rules_dir = artifact.path.parent / "rules"
        if rules_dir.is_dir():
            shutil.copytree(rules_dir, skill_dir / "rules", symlinks=True)
        errors = validate_skill_folder(skill_dir, strict=True)
    return [_diagnostic_from_skill_error(item, artifact) for item in errors]


def _validate_skill_frontmatter_candidate(
    artifact: ContentArtifact,
    content: str,
    *,
    strict: bool,
) -> list[ContentDiagnostic]:
    diagnostics: list[ContentDiagnostic] = []
    payload, parse_error = _frontmatter_payload(content)
    if parse_error:
        return [
            ContentDiagnostic(
                severity="error",
                rule="frontmatter",
                message=parse_error,
                path=artifact.rel_path,
            )
        ]
    name = str(payload.get("name", "")).strip()
    description = str(payload.get("description", "")).strip()
    if not name:
        diagnostics.append(
            ContentDiagnostic(
                severity="error",
                rule="required-field",
                message="Frontmatter must include non-empty 'name'",
                path=artifact.rel_path,
            )
        )
    if not description:
        diagnostics.append(
            ContentDiagnostic(
                severity="error",
                rule="required-field",
                message="Frontmatter must include non-empty 'description'",
                path=artifact.rel_path,
            )
        )
    if artifact.kind == "skill" and name and name != artifact.path.parent.name:
        diagnostics.append(
            ContentDiagnostic(
                severity="error",
                rule="name-matches-folder",
                message=(
                    f"Frontmatter name '{name}' must match folder name "
                    f"'{artifact.path.parent.name}'"
                ),
                path=artifact.rel_path,
            )
        )
    if strict:
        triggers = payload.get("triggers", [])
        trigger_values = triggers if isinstance(triggers, list) else []
        if len([item for item in trigger_values if str(item).strip()]) < 2:
            diagnostics.append(
                ContentDiagnostic(
                    severity="warning",
                    rule="strict-trigger-guidance",
                    message="Strict skills should declare at least two trigger phrases.",
                    path=artifact.rel_path,
                )
            )
    return diagnostics


def _validate_workflow_skill_content(
    artifact: ContentArtifact,
    content: str,
) -> list[ContentDiagnostic]:
    return _validate_skill_frontmatter_candidate(artifact, content, strict=False)


def _diagnostic_from_skill_error(error: Any, artifact: ContentArtifact) -> ContentDiagnostic:
    severity = "error" if error.severity == SkillValidationSeverity.ERROR else "warning"
    return ContentDiagnostic(
        severity=severity,
        rule=str(error.rule),
        message=str(error.message),
        path=artifact.rel_path,
    )


def _frontmatter_payload(content: str) -> tuple[dict[str, Any], str | None]:
    if not content.startswith("---"):
        return {}, "Markdown artifact must start with YAML frontmatter delimited by '---'."
    try:
        end = content.index("---", 3)
    except ValueError:
        return {}, "Missing closing '---' for YAML frontmatter."
    raw = content[3:end].strip()
    try:
        parsed = yaml.safe_load(raw) or {}
    except yaml.YAMLError as exc:
        return {}, f"Invalid YAML frontmatter: {exc}"
    if not isinstance(parsed, dict):
        return {}, "Frontmatter must be a YAML mapping."
    return parsed, None


def _markdown_body(content: str) -> str:
    if not content.startswith("---"):
        return content
    try:
        end = content.index("---", 3)
    except ValueError:
        return content
    return content[end + 3 :].lstrip()


def _validate_prompt_content(
    artifact: ContentArtifact,
    content: str,
    *,
    prompt_store: PromptStore | None = None,
) -> tuple[list[ContentDiagnostic], str]:
    payload, parse_diagnostics = _prompt_payload(artifact, content)
    if parse_diagnostics:
        return parse_diagnostics, ""
    diagnostics: list[ContentDiagnostic] = []
    try:
        spec = PromptSpec.model_validate(payload)
    except Exception as exc:  # noqa: BLE001
        return [
            ContentDiagnostic(
                severity="error",
                rule="prompt-spec",
                message=str(exc),
                path=artifact.rel_path,
            )
        ], ""

    diagnostics.extend(_prompt_variable_diagnostics(artifact, spec))
    diagnostics.extend(_prompt_judge_diagnostics(artifact, spec, prompt_store=prompt_store))
    return diagnostics, _prompt_preview(spec)


def _prompt_payload(
    artifact: ContentArtifact,
    content: str,
) -> tuple[dict[str, Any], list[ContentDiagnostic]]:
    if artifact.language == "markdown":
        if not content.startswith("---"):
            return {}, [
                ContentDiagnostic(
                    severity="error",
                    rule="prompt-frontmatter",
                    message="Markdown prompt specs must start with YAML frontmatter.",
                    path=artifact.rel_path,
                )
            ]
        try:
            end = content.index("---", 3)
        except ValueError:
            return {}, [
                ContentDiagnostic(
                    severity="error",
                    rule="prompt-frontmatter",
                    message="Missing closing frontmatter delimiter.",
                    path=artifact.rel_path,
                )
            ]
        header = content[3:end].strip()
        body = content[end + 3 :].strip()
        try:
            payload = yaml.safe_load(header) or {}
        except yaml.YAMLError as exc:
            return {}, [
                ContentDiagnostic(
                    severity="error",
                    rule="yaml-parse",
                    message=str(exc),
                    path=artifact.rel_path,
                )
            ]
        if not isinstance(payload, dict):
            return {}, [
                ContentDiagnostic(
                    severity="error",
                    rule="prompt-frontmatter",
                    message="Prompt frontmatter must be a YAML mapping.",
                    path=artifact.rel_path,
                )
            ]
        payload.setdefault("id", artifact.title)
        payload.setdefault("text", body)
        return payload, []

    try:
        payload = yaml.safe_load(content) or {}
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        return {}, [
            ContentDiagnostic(
                severity="error",
                rule="yaml-parse",
                message=str(exc),
                path=artifact.rel_path,
                line=(int(mark.line) + 1) if mark is not None else None,
            )
        ]
    if not isinstance(payload, dict):
        return {}, [
            ContentDiagnostic(
                severity="error",
                rule="prompt-spec",
                message="Prompt YAML must be a mapping.",
                path=artifact.rel_path,
            )
        ]
    if "id" not in payload and "prompt_id" in payload and "text" in payload:
        payload = {
            "id": str(payload.get("prompt_id")),
            "version": str(payload.get("version", "override")),
            "text": str(payload.get("text")),
            "tags": list(payload.get("tags", [])) if isinstance(payload.get("tags"), list) else [],
            "status": "active",
            "kind": "text",
            "engine": "minimal",
            "description": str(payload.get("description", "")),
        }
    return payload, []


def _prompt_variable_diagnostics(
    artifact: ContentArtifact,
    spec: PromptSpec,
) -> list[ContentDiagnostic]:
    declared = {variable.name for variable in spec.variables}
    blocks: list[str] = []
    if spec.text is not None:
        blocks.append(spec.text)
    blocks.extend(message.content for message in spec.messages)

    used: set[str] = set()
    for block in blocks:
        used.update(_variables_used(block, spec.engine))

    diagnostics: list[ContentDiagnostic] = []
    undeclared = sorted(used - declared)
    if undeclared:
        diagnostics.append(
            ContentDiagnostic(
                severity="error",
                rule="prompt-variables",
                message="Prompt uses undeclared variable(s): " + ", ".join(undeclared),
                path=artifact.rel_path,
            )
        )
    unused = sorted(declared - used)
    if unused:
        diagnostics.append(
            ContentDiagnostic(
                severity="error",
                rule="prompt-variables",
                message="Prompt declares unused variable(s): " + ", ".join(unused),
                path=artifact.rel_path,
            )
        )
    return diagnostics


def _variables_used(block: str, engine: str) -> set[str]:
    if engine == "jinja2":
        try:
            from jinja2 import Environment, meta

            parsed = Environment().parse(block)
            return set(meta.find_undeclared_variables(parsed))
        except Exception:  # noqa: BLE001
            return set(variables_used_in_text(block))
    return set(variables_used_in_text(block))


def _prompt_judge_diagnostics(
    artifact: ContentArtifact,
    spec: PromptSpec,
    *,
    prompt_store: PromptStore | None = None,
) -> list[ContentDiagnostic]:
    diagnostics: list[ContentDiagnostic] = []
    store = prompt_store or PromptStore()
    for judge in spec.judges:
        try:
            judge_spec = store.get_spec(judge.prompt, version=judge.version)
        except KeyError:
            diagnostics.append(
                ContentDiagnostic(
                    severity="error",
                    rule="prompt-judge",
                    message=f"Judge prompt {judge.prompt!r} could not be resolved.",
                    path=artifact.rel_path,
                )
            )
            continue
        if judge_spec.kind != "grader":
            diagnostics.append(
                ContentDiagnostic(
                    severity="error",
                    rule="prompt-judge",
                    message=f"Judge prompt {judge.prompt!r} must have kind=grader.",
                    path=artifact.rel_path,
                )
            )
    return diagnostics


def _prompt_preview(spec: PromptSpec) -> str:
    if spec.text is not None:
        return spec.text
    return "\n\n".join(f"[{message.role}]\n{message.content}" for message in spec.messages)


def _artifact_metadata(
    artifact: ContentArtifact,
    content: str,
    services: ServeServices,
) -> dict[str, Any]:
    _ = services
    metadata: dict[str, Any] = {}
    if artifact.kind == "prompt_spec":
        payload, diagnostics = _prompt_payload(artifact, content)
        if not diagnostics:
            try:
                spec = PromptSpec.model_validate(payload)
                metadata.update(
                    {
                        "prompt_id": spec.id,
                        "version": spec.version,
                        "status": spec.status,
                        "kind": spec.kind,
                        "engine": spec.engine,
                        "tags": list(spec.tags),
                    }
                )
            except Exception:  # noqa: BLE001
                pass
    return metadata


def _git_root(path: Path) -> Path:
    result = _run_git(["rev-parse", "--show-toplevel"], cwd=path, check=False)
    if result.returncode != 0:
        raise HTTPException(status_code=503, detail="Content editor requires a Git worktree.")
    return Path(result.stdout.strip()).resolve()


def _git_rel(artifact: ContentArtifact) -> str:
    git_root = _git_root(artifact.path.parent)
    if not _is_within(artifact.path, git_root):
        raise HTTPException(status_code=400, detail="Artifact is outside the Git worktree.")
    return artifact.path.relative_to(git_root).as_posix()


def _git_status(artifact: ContentArtifact) -> str:
    rel = _git_rel(artifact)
    result = _run_git(["status", "--short", "--", rel], cwd=_git_root(artifact.path.parent))
    return result.stdout.strip()


def _git_status_map(artifacts: list[ContentArtifact]) -> dict[Path, str]:
    if not artifacts:
        return {}
    git_root = _git_root(_content_root())
    result = _run_git(["status", "--short"], cwd=git_root)
    statuses_by_rel: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if len(line) < 4:
            continue
        status = line[:2].strip()
        rel = line[3:].strip()
        if " -> " in rel:
            rel = rel.rsplit(" -> ", 1)[-1]
        statuses_by_rel[rel] = status
    statuses: dict[Path, str] = {}
    for artifact in artifacts:
        try:
            rel = artifact.path.relative_to(git_root).as_posix()
        except ValueError:
            continue
        statuses[artifact.path] = statuses_by_rel.get(rel, "")
    return statuses


def _last_commit(artifact: ContentArtifact) -> dict[str, Any] | None:
    history = _git_history(artifact, limit=1)
    return history[0] if history else None


def _git_history(artifact: ContentArtifact, *, limit: int = 20) -> list[dict[str, Any]]:
    git_root = _git_root(artifact.path.parent)
    rel = _git_rel(artifact)
    result = _run_git(
        [
            "log",
            f"-{limit}",
            "--format=%H%x00%h%x00%an%x00%ad%x00%s",
            "--date=iso-strict",
            "--",
            rel,
        ],
        cwd=git_root,
        check=False,
    )
    if result.returncode != 0:
        return []
    rows: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        parts = line.split("\x00")
        if len(parts) != 5:
            continue
        commit_hash, short_hash, author, authored_at, subject = parts
        rows.append(
            {
                "hash": commit_hash,
                "short_hash": short_hash,
                "author": author,
                "authored_at": authored_at,
                "subject": subject,
            }
        )
    return rows


def _git_diff(artifact: ContentArtifact) -> str:
    git_root = _git_root(artifact.path.parent)
    rel = _git_rel(artifact)
    result = _run_git(["diff", "HEAD", "--", rel], cwd=git_root, check=False)
    return result.stdout if result.returncode in {0, 1} else result.stderr


def _git_commit_artifact(artifact: ContentArtifact, message: str) -> dict[str, Any]:
    git_root = _git_root(artifact.path.parent)
    rel = _git_rel(artifact)
    _run_git(["add", "--", rel], cwd=git_root)
    result = _run_git(
        [
            "-c",
            "user.name=SecondBrain",
            "-c",
            "user.email=secondbrain@example.local",
            "commit",
            "-m",
            message,
            "--",
            rel,
        ],
        cwd=git_root,
        check=False,
    )
    if result.returncode != 0:
        text = f"{result.stdout}\n{result.stderr}".lower()
        if "nothing to commit" in text or "no changes added" in text:
            return {"committed": False, "message": "No changes to version."}
        raise HTTPException(status_code=500, detail=result.stderr.strip() or result.stdout.strip())
    commit = _last_commit(artifact)
    return {"committed": True, "commit": commit, "message": result.stdout.strip()}


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    if check and result.returncode != 0:
        raise HTTPException(status_code=500, detail=result.stderr.strip() or result.stdout.strip())
    return result
