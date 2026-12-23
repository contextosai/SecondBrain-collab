"""Typed prompt store with safe rendering and compatibility helpers."""

from __future__ import annotations

import difflib
import logging
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from brain.utils.hidden_paths import is_hidden_path

from .backends.minimal import variables_used_in_text
from .compatibility import legacy_prompt_template
from .defaults import DEFAULT_PROMPTS, PromptDefinition
from .hashing import canonicalize_text
from .judge_policy import effective_judges
from .loader import load_prompt_spec_payload, load_prompt_specs
from .models import PromptSpec, PromptTemplate, RenderedPrompt
from .renderer import render_prompt_template, warn_if_deprecated

logger = logging.getLogger(__name__)


class PromptStore:
    """Resolve and render prompts from bundled specs with optional local overrides."""

    def __init__(
        self,
        *,
        defaults: dict[str, PromptDefinition] | None = None,
        overrides_dir: Path | None = None,
        allow_overrides: bool = True,
        specs_dir: Path | Traversable | None = None,
    ) -> None:
        self._defaults = defaults or DEFAULT_PROMPTS
        self._overrides_dir = overrides_dir.expanduser() if overrides_dir is not None else None
        self._allow_overrides = allow_overrides
        self._specs_dir = specs_dir or (resources.files("brain.prompts") / "specs")
        self._loaded = False
        self._specs_by_key: dict[tuple[str, str], PromptSpec] = {}
        self._sources_by_key: dict[tuple[str, str], str] = {}
        self._aliases: dict[str, tuple[str, str]] = {}
        self._active_versions: dict[str, str] = {}

    @classmethod
    def from_settings(cls, settings: Any, *, allow_overrides: bool = True) -> "PromptStore":
        prompts_dir = getattr(getattr(settings, "paths", None), "prompts_dir", None)
        return cls(overrides_dir=prompts_dir, allow_overrides=allow_overrides)

    @property
    def overrides_dir(self) -> Path | None:
        return self._overrides_dir

    def load_all(self) -> list[PromptTemplate]:
        self._ensure_loaded()
        return [self.resolve(prompt_id) for prompt_id in sorted(self._active_versions)]

    def get(self, prompt_id: str, version: str | int | None = None) -> PromptTemplate:
        self._ensure_loaded()
        resolved_id, resolved_version = self._resolve_key(prompt_id, version)
        spec = self._specs_by_key[(resolved_id, resolved_version)]
        source = self._sources_by_key[(resolved_id, resolved_version)]
        template = _template_from_spec(spec, source)
        warn_if_deprecated(template)
        return template

    def resolve(self, alias_or_id: str) -> PromptTemplate:
        return self.get(alias_or_id)

    def get_spec(self, prompt_id: str, version: str | int | None = None) -> PromptSpec:
        self._ensure_loaded()
        resolved_id, resolved_version = self._resolve_key(prompt_id, version)
        return self._specs_by_key[(resolved_id, resolved_version)]

    def render(
        self,
        prompt_id: str,
        variables: dict[str, Any] | None = None,
        version: str | int | None = None,
    ) -> RenderedPrompt:
        self._ensure_loaded()
        resolved_id, resolved_version = self._resolve_key(prompt_id, version)
        spec = self._specs_by_key[(resolved_id, resolved_version)]
        template = _template_from_spec(spec, self._sources_by_key[(resolved_id, resolved_version)])
        include_specs = [
            self._specs_by_key[key]
            for key in self._specs_by_key
            if self._specs_by_key[key].id in {include.prompt for include in spec.includes}
        ]
        rendered = render_prompt_template(
            template,
            spec,
            include_specs=include_specs,
            variables=variables,
        )
        warn_if_deprecated(template)
        return rendered

    def render_legacy(
        self,
        text: str,
        *,
        source: str,
        suggested_prompt_id: str | None = None,
    ) -> PromptTemplate:
        return legacy_prompt_template(text, source=source, suggested_prompt_id=suggested_prompt_id)

    def resolve_many(self, prompt_ids: list[str]) -> dict[str, PromptTemplate]:
        return {prompt_id: self.resolve(prompt_id) for prompt_id in prompt_ids}

    def prompt_manifest(self, prompt_ids: list[str]) -> dict[str, dict[str, str]]:
        manifest: dict[str, dict[str, str]] = {}
        for prompt_id in prompt_ids:
            template = self.resolve(prompt_id)
            manifest[prompt_id] = {
                "version": template.version,
                "source": template.source,
                "engine": template.engine,
            }
        return manifest

    def list(
        self,
        *,
        kind: str | None = None,
        tag: str | None = None,
        status: str | None = None,
        engine: str | None = None,
    ) -> list[PromptTemplate]:
        self._ensure_loaded()
        rows: list[PromptTemplate] = []
        for prompt_id in sorted(self._active_versions):
            template = self.resolve(prompt_id)
            if kind and template.kind != kind:
                continue
            if tag and tag not in template.tags:
                continue
            if status and template.status != status:
                continue
            if engine and template.engine != engine:
                continue
            rows.append(template)
        return rows

    def list_prompts(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        visible_ids = list(self._defaults.keys())
        for prompt_id in visible_ids:
            template = self.resolve(prompt_id)
            preview = template.text or "\n".join(
                f"[{msg.role}] {msg.content}" for msg in template.messages
            )
            rows.append(
                {
                    "prompt_id": template.prompt_id,
                    "version": template.version,
                    "source": template.source,
                    "engine": template.engine,
                    "kind": template.kind,
                    "status": template.status,
                    "tags": sorted(template.tags),
                    "text_preview": canonicalize_text(preview)[:120].replace("\n", " "),
                }
            )
        return rows

    def resolve_by_tag(self, prompt_id: str, tag: str) -> PromptTemplate:
        template = self.resolve(prompt_id)
        if tag not in template.tags:
            raise LookupError(
                f"Prompt {prompt_id!r} (v{template.version}) does not carry tag {tag!r}. "
                f"Available tags: {sorted(template.tags)}"
            )
        return template

    def validate(self, prompt_id: str | None = None) -> list[str]:
        self._ensure_loaded()
        issues: list[str] = []
        keys = []
        if prompt_id is None:
            keys = sorted(self._specs_by_key)
        else:
            resolved_id, resolved_version = self._resolve_key(prompt_id, None)
            keys = [(resolved_id, resolved_version)]
        for key in keys:
            spec = self._specs_by_key[key]
            issues.extend(self._validate_judge_references(spec))
            if spec.engine == "jinja2":
                try:
                    from .backends.jinja2_backend import Jinja2PromptBackend

                    _ = Jinja2PromptBackend()
                except Exception as exc:  # noqa: BLE001
                    issues.append(f"{spec.id}@{spec.version}: jinja2 backend unavailable ({exc})")
            if spec.status == "deprecated" and not spec.deprecation_message:
                issues.append(
                    f"{spec.id}@{spec.version}: deprecated prompt missing deprecation_message"
                )
            issues.extend(self._validate_variable_references(spec))
        return issues

    def grep(self, needle: str) -> list[dict[str, str]]:
        self._ensure_loaded()
        hits: list[dict[str, str]] = []
        lowered = needle.lower()
        for (prompt_id, version), spec in sorted(self._specs_by_key.items()):
            haystack = spec.text or "\n".join(msg.content for msg in spec.messages)
            if lowered in haystack.lower():
                hits.append(
                    {
                        "prompt_id": prompt_id,
                        "version": version,
                        "source": self._sources_by_key[(prompt_id, version)],
                    }
                )
        return hits

    def versions(self, prompt_id: str) -> list[str]:
        self._ensure_loaded()
        versions = sorted(
            {
                version
                for (candidate_id, version) in self._specs_by_key
                if candidate_id == prompt_id
            },
            key=_version_key,
        )
        if not versions and prompt_id in self._defaults:
            return [self._defaults[prompt_id].version]
        return versions

    def find_legacy(self, root: Path | None = None) -> list[dict[str, Any]]:
        root = root or Path.cwd()
        findings: list[dict[str, Any]] = []
        suspicious_tokens = (
            "provider.generate(",
            "messages=[",
            '"role": "system"',
            "'role': 'system'",
        )
        for path in sorted(root.rglob("*.py")):
            if is_hidden_path(path, root):
                continue
            if "brain/prompts" in str(path):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except Exception:
                continue
            if '"""' not in text and "'''" not in text:
                continue
            if not any(token in text for token in suspicious_tokens):
                continue
            findings.append(
                {"path": str(path), "reason": "inline prompt-like literal near LLM call"}
            )
        return findings

    def diff(self, prompt_id: str, a: str, b: str) -> str:
        self._ensure_loaded()
        ta = self.get(prompt_id, version=a)
        tb = self.get(prompt_id, version=b)
        left = _template_debug_text(ta).splitlines(keepends=True)
        right = _template_debug_text(tb).splitlines(keepends=True)
        return "".join(
            difflib.unified_diff(
                left, right, fromfile=f"{prompt_id}@{a}", tofile=f"{prompt_id}@{b}"
            )
        )

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        for spec, source in load_prompt_specs(self._specs_dir):
            public_source = "default"
            if spec.id not in self._defaults or self._defaults[spec.id].version != spec.version:
                public_source = f"builtin:{source}"
            self._register_spec(spec, public_source)
        if (
            self._allow_overrides
            and self._overrides_dir is not None
            and self._overrides_dir.exists()
        ):
            for spec, source in self._load_overrides():
                self._register_spec(spec, f"override:{source}")

    def _load_overrides(self) -> list[tuple[PromptSpec, str]]:
        loaded: list[tuple[PromptSpec, str]] = []
        if self._overrides_dir is None:
            return loaded

        for filename in ("prompts.yaml", "prompts.yml"):
            bundle_path = self._overrides_dir / filename
            if not bundle_path.exists():
                continue
            payload = load_prompt_spec_payload(bundle_path)
            if not isinstance(payload, dict):
                continue
            raw_prompts = payload.get("prompts", payload)
            if not isinstance(raw_prompts, dict):
                continue
            for prompt_id, node in raw_prompts.items():
                try:
                    spec = _coerce_override_spec(prompt_id, node)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Invalid prompt override in %s for %s: %s", bundle_path, prompt_id, exc
                    )
                    continue
                loaded.append((spec, str(bundle_path)))
        for path in _iter_override_spec_paths(self._overrides_dir):
            payload = load_prompt_spec_payload(path)
            if payload is None:
                continue
            try:
                spec = _coerce_override_spec(_override_prompt_id_hint(path), payload)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Invalid prompt spec at %s: %s", path, exc)
                continue
            loaded.append((spec, str(path)))
        return loaded

    def _register_spec(self, spec: PromptSpec, source: str) -> None:
        key = (spec.id, spec.version)
        self._specs_by_key[key] = spec
        self._sources_by_key[key] = source
        for alias in spec.aliases:
            self._aliases[alias] = key
        self._aliases[f"{spec.id}@{spec.version}"] = key

        current_version = self._active_versions.get(spec.id)
        if current_version is None or _should_replace_active(
            self._specs_by_key[(spec.id, current_version)],
            spec,
        ):
            self._active_versions[spec.id] = spec.version

    def _resolve_key(self, prompt_id: str, version: str | int | None) -> tuple[str, str]:
        explicit_version = str(version) if version is not None else None
        if "@" in prompt_id and explicit_version is None:
            prompt_id, explicit_version = prompt_id.split("@", 1)
        alias_key = f"{prompt_id}@{explicit_version}" if explicit_version else prompt_id
        if alias_key in self._aliases:
            return self._aliases[alias_key]
        if prompt_id in self._active_versions:
            resolved_version = explicit_version or self._active_versions[prompt_id]
            key = (prompt_id, resolved_version)
            if key in self._specs_by_key:
                return key
        default = self._defaults.get(prompt_id)
        if default is not None and explicit_version in {None, default.version}:
            spec = PromptSpec(
                id=default.prompt_id,
                version=default.version,
                text=default.text,
                tags=list(default.tags),
                status="active",
                kind="text",
                engine="minimal",
            )
            key = (spec.id, spec.version)
            self._specs_by_key.setdefault(key, spec)
            self._sources_by_key.setdefault(key, "default")
            self._active_versions.setdefault(spec.id, spec.version)
            return key
        raise KeyError(f"Unknown prompt id: {prompt_id}")

    def _validate_judge_references(self, spec: PromptSpec) -> list[str]:
        issues: list[str] = []
        for judge in spec.judges:
            try:
                judge_spec = self.get_spec(judge.prompt, version=judge.version)
            except KeyError:
                issues.append(
                    f"{spec.id}@{spec.version}: judge prompt {judge.prompt!r} could not be resolved"
                )
                continue
            if judge_spec.kind != "grader":
                issues.append(
                    f"{spec.id}@{spec.version}: judge prompt {judge.prompt!r} must have kind=grader"
                )
        return issues

    def _validate_variable_references(self, spec: PromptSpec) -> list[str]:
        declared = {variable.name for variable in spec.variables}
        blocks: list[str] = []
        if spec.text is not None:
            blocks.append(spec.text)
        blocks.extend(message.content for message in spec.messages)

        used: set[str] = set()
        for block in blocks:
            used.update(_variables_used_in_block(block, spec.engine))

        issues: list[str] = []
        undeclared = sorted(used - declared)
        if undeclared:
            issues.append(
                f"{spec.id}@{spec.version}: prompt uses undeclared variable(s): "
                + ", ".join(undeclared)
            )
        unused = sorted(declared - used)
        if unused:
            issues.append(
                f"{spec.id}@{spec.version}: prompt declares unused variable(s): "
                + ", ".join(unused)
            )
        return issues


def _variables_used_in_block(block: str, engine: str) -> set[str]:
    if engine == "jinja2":
        try:
            from jinja2 import Environment, meta

            parsed = Environment().parse(block)
            return set(meta.find_undeclared_variables(parsed))
        except Exception:  # noqa: BLE001
            return set(variables_used_in_text(block))
    return set(variables_used_in_text(block))


def get_prompt(
    prompt_id: str, *, version: str | None = None, store: PromptStore | None = None
) -> PromptTemplate:
    return (store or PromptStore()).get(prompt_id, version=version)


def render_prompt(
    prompt_id: str,
    *,
    variables: dict[str, Any] | None = None,
    version: str | None = None,
    store: PromptStore | None = None,
) -> RenderedPrompt:
    return (store or PromptStore()).render(prompt_id, variables=variables, version=version)


def _template_from_spec(spec: PromptSpec, source: str) -> PromptTemplate:
    return PromptTemplate(
        prompt_id=spec.id,
        version=spec.version,
        text=spec.text or "",
        source=source,
        tags=frozenset(spec.tags),
        engine=spec.engine,
        kind=spec.kind,
        status=spec.status,
        description=spec.description,
        messages=tuple(spec.messages),
        metadata=dict(spec.metadata),
        output_schema_ref=spec.output_schema_ref,
        aliases=tuple(spec.aliases),
        deprecation_message=spec.deprecation_message,
        variables=tuple(spec.variables),
        defaults=dict(spec.defaults),
        judges=effective_judges(spec),
    )


def _template_debug_text(template: PromptTemplate) -> str:
    if template.text:
        return template.text
    return "\n\n".join(f"[{msg.role}]\n{msg.content}" for msg in template.messages)


def _version_key(version: str) -> tuple[int, ...]:
    cleaned = version.lower().lstrip("v")
    parts: list[int] = []
    for token in cleaned.replace("-", ".").split("."):
        if token.isdigit():
            parts.append(int(token))
    return tuple(parts or [0])


def _should_replace_active(current: PromptSpec, candidate: PromptSpec) -> bool:
    status_rank = {"active": 2, "experimental": 1, "deprecated": 0}
    current_rank = status_rank.get(current.status, 0)
    candidate_rank = status_rank.get(candidate.status, 0)
    if candidate_rank != current_rank:
        return candidate_rank > current_rank
    return _version_key(candidate.version) >= _version_key(current.version)


def _coerce_override_spec(prompt_id: str, node: Any) -> PromptSpec:
    if isinstance(node, str):
        node = {"prompt_id": prompt_id, "text": node}
    if not isinstance(node, dict):
        raise ValueError(f"expected mapping or string, got {type(node).__name__}")
    payload = dict(node)
    if "id" not in payload:
        payload["id"] = str(payload.get("prompt_id") or prompt_id)
    payload.setdefault("version", "override")
    payload.setdefault("status", "active")
    payload.setdefault("kind", "text")
    payload.setdefault("engine", "minimal")
    payload.pop("prompt_id", None)
    return PromptSpec.model_validate(payload)


def _iter_override_spec_paths(root: Path) -> list[Path]:
    paths: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if is_hidden_path(path, root):
            continue
        if path.name.lower() in {"readme.md", "prompts.yaml", "prompts.yml"}:
            continue
        suffix_pair = "".join(path.suffixes[-2:]) if len(path.suffixes) >= 2 else path.suffix
        if path.suffix == ".md" or suffix_pair in {".prompt.yaml", ".prompt.yml"}:
            paths.append(path)
    return paths


def _override_prompt_id_hint(path: Path) -> str:
    suffix_pair = "".join(path.suffixes[-2:]) if len(path.suffixes) >= 2 else path.suffix
    if suffix_pair in {".prompt.yaml", ".prompt.yml"}:
        return path.name[: -len(suffix_pair)]
    return path.stem
