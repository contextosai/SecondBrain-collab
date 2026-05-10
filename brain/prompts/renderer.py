"""Prompt rendering orchestration."""

from __future__ import annotations

import warnings
from typing import Any

from .backends import Jinja2PromptBackend, MinimalPromptBackend
from .backends.minimal import variables_used_in_text
from .hashing import canonicalize_text, stable_render_hash
from .includes import include_is_enabled, make_message_from_text
from .models import PromptSpec, PromptTemplate, RenderedPrompt
from .validators import apply_defaults, validate_variables


def render_prompt_template(
    template: PromptTemplate,
    spec: PromptSpec,
    *,
    include_specs: list[PromptSpec],
    variables: dict[str, Any] | None,
) -> RenderedPrompt:
    merged_variables = apply_defaults(variables, list(spec.variables), spec.defaults)
    validated_variables, missing = validate_variables(merged_variables, list(spec.variables))
    if missing:
        raise ValueError(
            f"Missing required prompt variables for {spec.id}@{spec.version}: {', '.join(missing)}"
        )

    backend = _make_backend(spec.engine)
    expanded_messages: list[dict[str, str]] = []
    variables_used: list[str] = []

    for include in spec.includes:
        if not include_is_enabled(include, validated_variables):
            continue
        include_spec = _find_include_spec(include.prompt, include.version, include_specs)
        if include_spec.text is not None:
            include_text = _render_text(include_spec, backend, validated_variables, variables_used)
            if spec.messages:
                expanded_messages.append(
                    {
                        "role": include.role or "system",
                        "content": canonicalize_text(include_text),
                    }
                )
            else:
                expanded_messages.append(
                    make_message_from_text(include.role or "system", include_text).model_dump()
                )
        else:
            for message in include_spec.messages:
                content = _render_text_block(
                    message.content, backend, validated_variables, variables_used
                )
                expanded_messages.append(
                    {
                        "role": include.role or message.role,
                        "content": canonicalize_text(content),
                    }
                )

    if spec.messages:
        for message in spec.messages:
            content = _render_text_block(
                message.content, backend, validated_variables, variables_used
            )
            expanded_messages.append(
                {
                    "role": message.role,
                    "content": canonicalize_text(content),
                }
            )
        payload = {"messages": expanded_messages}
        return RenderedPrompt(
            prompt_id=spec.id,
            version=spec.version,
            engine=spec.engine,
            rendered_messages=tuple(expanded_messages),
            variables_used=tuple(variables_used),
            render_hash=stable_render_hash(payload),
            metadata=dict(spec.metadata),
            output_schema_ref=spec.output_schema_ref,
            judges=tuple(spec.judges),
        )

    text_parts: list[str] = []
    for message in expanded_messages:
        text_parts.append(message["content"])
    rendered_text = _render_text(spec, backend, validated_variables, variables_used)
    text_parts.append(rendered_text)
    normalized = canonicalize_text("\n\n".join(part for part in text_parts if part.strip()))
    payload = {"text": normalized}
    return RenderedPrompt(
        prompt_id=spec.id,
        version=spec.version,
        engine=spec.engine,
        rendered_text=normalized,
        variables_used=tuple(variables_used),
        render_hash=stable_render_hash(payload),
        metadata=dict(spec.metadata),
        output_schema_ref=spec.output_schema_ref,
        judges=tuple(spec.judges),
    )


def warn_if_deprecated(template: PromptTemplate) -> None:
    if template.status == "deprecated":
        message = template.deprecation_message or (
            f"Prompt {template.prompt_id}@{template.version} is deprecated."
        )
        warnings.warn(message, DeprecationWarning, stacklevel=3)


def _make_backend(engine: str):
    if engine == "minimal":
        return MinimalPromptBackend()
    if engine == "jinja2":
        return Jinja2PromptBackend()
    raise ValueError(f"Unsupported prompt engine: {engine}")


def _render_text(
    spec: PromptSpec,
    backend: MinimalPromptBackend | Jinja2PromptBackend,
    variables: dict[str, Any],
    variables_used: list[str],
) -> str:
    return _render_text_block(spec.text or "", backend, variables, variables_used)


def _render_text_block(
    text: str,
    backend: MinimalPromptBackend | Jinja2PromptBackend,
    variables: dict[str, Any],
    variables_used: list[str],
) -> str:
    for name in variables_used_in_text(text):
        if name not in variables_used:
            variables_used.append(name)
    return backend.render_text(text, variables)


def _find_include_spec(
    prompt_id: str, version: str | None, include_specs: list[PromptSpec]
) -> PromptSpec:
    for spec in include_specs:
        if spec.id != prompt_id:
            continue
        if version is None or spec.version == version:
            return spec
    raise KeyError(f"Included prompt {prompt_id!r} version {version!r} not found")
