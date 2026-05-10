"""Helpers for Antahkarana prompt rendering and optional JSON completion."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from brain.eval.prompt_runtime import generate_with_prompt
from brain.prompts import PromptStore, RenderedPrompt

_STORE = PromptStore(allow_overrides=False)


@dataclass(frozen=True)
class PromptInvocation:
    """Prompt render metadata plus an optional parsed JSON response."""

    prompt_id: str
    render_hash: str
    response: dict[str, Any] | None = None
    raw_text: str = ""


def render_antahkarana_prompt(prompt_id: str, variables: dict[str, Any]) -> RenderedPrompt:
    """Render one of the bundled Antahkarana prompts."""
    return _STORE.render(prompt_id, variables=variables)


def complete_json_prompt(
    prompt_id: str,
    variables: dict[str, Any],
    ctx: Any = None,
) -> PromptInvocation:
    """Render a prompt and, if a provider exists in ctx, parse its JSON response."""
    rendered = render_antahkarana_prompt(prompt_id, variables)
    provider = _resolve_provider(ctx)
    if provider is None:
        return PromptInvocation(prompt_id=prompt_id, render_hash=rendered.render_hash)

    try:
        runtime = generate_with_prompt(
            provider,
            prompt_store=_STORE,
            prompt_id=prompt_id,
            variables=variables,
            tools=[],
            tool_choice="none",
            request_text=_request_text(prompt_id, rendered, variables),
            callsite=_resolve_callsite(ctx, prompt_id),
            session_id=_resolve_session_id(ctx),
            trace_id=_resolve_trace_id(ctx),
            event_log=_resolve_event_log(ctx),
        )
    except Exception:
        return PromptInvocation(prompt_id=prompt_id, render_hash=rendered.render_hash)

    raw_text = getattr(runtime.result, "text", "") or ""
    return PromptInvocation(
        prompt_id=prompt_id,
        render_hash=runtime.prompt.render_hash,
        response=_parse_json_object(raw_text),
        raw_text=raw_text,
    )


def _resolve_provider(ctx: Any) -> Any | None:
    if ctx is None:
        return None
    if isinstance(ctx, dict):
        return ctx.get("llm_provider") or ctx.get("provider")
    return getattr(ctx, "llm_provider", None) or getattr(ctx, "provider", None)


def _resolve_event_log(ctx: Any) -> Any | None:
    if ctx is None:
        return None
    if isinstance(ctx, dict):
        return ctx.get("event_log")
    return getattr(ctx, "event_log", None)


def _resolve_session_id(ctx: Any) -> str | None:
    return _resolve_ctx_value(ctx, "session_id")


def _resolve_trace_id(ctx: Any) -> str | None:
    return _resolve_ctx_value(ctx, "trace_id")


def _resolve_callsite(ctx: Any, prompt_id: str) -> str:
    return _resolve_ctx_value(ctx, "callsite") or f"antahkarana.complete_json_prompt.{prompt_id}"


def _resolve_ctx_value(ctx: Any, name: str) -> str | None:
    if ctx is None:
        return None
    if isinstance(ctx, dict):
        value = ctx.get(name)
    else:
        value = getattr(ctx, name, None)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _request_text(prompt_id: str, rendered: RenderedPrompt, variables: dict[str, Any]) -> str:
    for key in ("query", "question", "request_text", "action_text", "user_message"):
        value = variables.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    messages = list(rendered.rendered_messages)
    if messages:
        return "\n".join(str(message.get("content", "")).strip() for message in messages).strip()
    if rendered.rendered_text and rendered.rendered_text.strip():
        return rendered.rendered_text.strip()
    return prompt_id


def _parse_json_object(text: str) -> dict[str, Any] | None:
    candidate = text.strip()
    if not candidate:
        return None
    if candidate.startswith("```"):
        lines = candidate.splitlines()
        if len(lines) >= 3:
            candidate = "\n".join(lines[1:-1]).strip()
    parsed = _try_parse_json_dict(candidate)
    if parsed is not None:
        return parsed

    extracted = _extract_first_json_object(candidate)
    if extracted:
        return _try_parse_json_dict(extracted)
    return None


def _try_parse_json_dict(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_first_json_object(text: str) -> str | None:
    start = text.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escape = False
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : idx + 1]
        start = text.find("{", start + 1)
    return None
