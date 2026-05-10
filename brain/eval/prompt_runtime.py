"""Prompt-backed generation runtime with async LLM-as-judge support."""

from __future__ import annotations

import concurrent.futures
import copy
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from brain.prompts.hashing import stable_render_hash
from brain.prompts import PromptStore, PromptTemplate, RenderedPrompt
from brain.providers.base import ProviderResult

logger = logging.getLogger(__name__)

_JUDGE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4,
    thread_name_prefix="sb-prompt-judge",
)
_JUDGE_FUTURES: set[concurrent.futures.Future[Any]] = set()
_JUDGE_FUTURES_LOCK = threading.Lock()


@dataclass(frozen=True)
class PromptInvocation:
    template: PromptTemplate
    rendered: RenderedPrompt
    messages: tuple[dict[str, str], ...]
    rendered_text: str
    render_hash: str


@dataclass(frozen=True)
class PromptRuntimeResult:
    result: ProviderResult
    prompt: PromptInvocation


def render_prompt_invocation(
    prompt_store: PromptStore,
    *,
    prompt_id: str,
    variables: dict[str, Any] | None = None,
    version: str | None = None,
    default_role: str = "user",
) -> PromptInvocation:
    template = prompt_store.get(prompt_id, version=version)
    rendered = prompt_store.render(prompt_id, variables=variables, version=version)
    messages = _messages_from_rendered(rendered, default_role=default_role)
    rendered_text = _messages_to_text(messages)
    return PromptInvocation(
        template=template,
        rendered=rendered,
        messages=tuple(messages),
        rendered_text=rendered_text,
        render_hash=rendered.render_hash,
    )


def generate_with_prompt(
    provider: Any,
    *,
    prompt_store: PromptStore,
    prompt_id: str,
    variables: dict[str, Any] | None = None,
    version: str | None = None,
    default_role: str = "user",
    system_prompt_id: str | None = None,
    system_variables: dict[str, Any] | None = None,
    system_version: str | None = None,
    prefix_messages: list[dict[str, Any]] | None = None,
    suffix_messages: list[dict[str, Any]] | None = None,
    override_messages: list[dict[str, Any]] | None = None,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str = "none",
    timeout_s: int = 60,
    request_text: str | None = None,
    context_text: str | None = None,
    callsite: str = "",
    session_id: str | None = None,
    trace_id: str | None = None,
    event_log: Any | None = None,
    judge_provider: Any | None = None,
) -> PromptRuntimeResult:
    prompt = render_prompt_invocation(
        prompt_store,
        prompt_id=prompt_id,
        variables=variables,
        version=version,
        default_role=default_role,
    )
    if override_messages is not None:
        messages = [dict(item) for item in override_messages]
    else:
        messages = []
        if prefix_messages:
            messages.extend(dict(item) for item in prefix_messages)
        if system_prompt_id:
            system_prompt = render_prompt_invocation(
                prompt_store,
                prompt_id=system_prompt_id,
                variables=system_variables,
                version=system_version,
                default_role="system",
            )
            messages.extend(dict(item) for item in system_prompt.messages)
        messages.extend(dict(item) for item in prompt.messages)
        if suffix_messages:
            messages.extend(dict(item) for item in suffix_messages)

    rendered_prompt_text = _messages_to_text(messages)
    prompt = PromptInvocation(
        template=prompt.template,
        rendered=prompt.rendered,
        messages=prompt.messages,
        rendered_text=rendered_prompt_text,
        render_hash=stable_render_hash({"messages": messages}),
    )

    result = _call_provider_generate(
        provider,
        messages=messages,
        tools=tools or [],
        tool_choice=tool_choice,
        timeout_s=timeout_s,
    )

    schedule_prompt_judges(
        prompt_store=prompt_store,
        prompt=prompt,
        provider=judge_provider or provider,
        response_text=result.text or "",
        request_text=request_text or prompt.rendered_text,
        context_text=context_text or "",
        rendered_prompt_text=rendered_prompt_text,
        callsite=callsite,
        session_id=session_id,
        trace_id=trace_id,
        event_log=event_log,
    )
    return PromptRuntimeResult(result=result, prompt=prompt)


def schedule_prompt_judges(
    *,
    prompt_store: PromptStore,
    prompt: PromptInvocation,
    provider: Any,
    response_text: str,
    request_text: str,
    context_text: str,
    rendered_prompt_text: str,
    callsite: str,
    session_id: str | None,
    trace_id: str | None,
    event_log: Any | None,
) -> None:
    if event_log is None or not response_text.strip() or not prompt.template.judges:
        return

    judge_provider = _clone_provider(provider)
    judge_inputs = {
        "request_text": request_text or "",
        "response_text": response_text or "",
        "context_text": context_text or "",
        "rendered_prompt_text": rendered_prompt_text or "",
        "callsite": callsite or "",
        "session_id": session_id or "",
        "trace_id": trace_id or "",
    }

    for judge_spec in prompt.template.judges:
        if any(
            not str(judge_inputs.get(name, "")).strip() for name in judge_spec.when_inputs_present
        ):
            continue
        future = _JUDGE_EXECUTOR.submit(
            _run_prompt_judge,
            prompt_store,
            prompt,
            judge_spec.prompt,
            judge_spec.version,
            judge_inputs,
            judge_provider,
            session_id,
            trace_id,
            event_log,
        )
        _track_prompt_judge_future(future)


def wait_for_prompt_judges(timeout_s: float = 10.0) -> None:
    """Wait for currently scheduled prompt judges to finish.

    Prompt judges intentionally run asynchronously in production. Tests call
    this before tearing down temporary state directories so background judge
    writes cannot outlive the SQLite files they are using.
    """
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        with _JUDGE_FUTURES_LOCK:
            done = {future for future in _JUDGE_FUTURES if future.done()}
            _JUDGE_FUTURES.difference_update(done)
            pending = list(_JUDGE_FUTURES)
        if not pending:
            return
        for future in pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            try:
                future.result(timeout=remaining)
            except concurrent.futures.TimeoutError:
                return
            except Exception:  # noqa: BLE001
                continue


def _track_prompt_judge_future(future: concurrent.futures.Future[Any]) -> None:
    with _JUDGE_FUTURES_LOCK:
        _JUDGE_FUTURES.add(future)
    future.add_done_callback(_discard_prompt_judge_future)


def _discard_prompt_judge_future(future: concurrent.futures.Future[Any]) -> None:
    with _JUDGE_FUTURES_LOCK:
        _JUDGE_FUTURES.discard(future)


def _run_prompt_judge(
    prompt_store: PromptStore,
    prompt: PromptInvocation,
    judge_prompt_id: str,
    judge_version: str | None,
    judge_inputs: dict[str, str],
    provider: Any,
    session_id: str | None,
    trace_id: str | None,
    event_log: Any,
) -> None:
    judge_template: PromptTemplate | None = None
    judge_rendered: RenderedPrompt | None = None
    judge_name = judge_prompt_id
    try:
        judge_template = prompt_store.get(judge_prompt_id, version=judge_version)
        judge_rendered = prompt_store.render(
            judge_prompt_id,
            variables=judge_inputs,
            version=judge_version,
        )
        judge_name = str(
            judge_template.metadata.get("evaluator_name")
            or judge_rendered.metadata.get("evaluator_name")
            or judge_prompt_id.split(".")[-1]
        )
        judge_messages = _messages_from_rendered(judge_rendered, default_role="user")
        response = _call_provider_generate(
            provider,
            messages=judge_messages,
            tools=[],
            tool_choice="none",
            timeout_s=30,
        )
        score, label, explanation = _parse_judge_response(
            response.text or "",
            positive_label=str(judge_template.metadata.get("positive_label") or ""),
            negative_label=str(judge_template.metadata.get("negative_label") or ""),
        )
        event_log.log_event(
            event_type=f"eval.{judge_name}",
            actor="eval",
            session_id=session_id,
            inputs={
                "callsite": judge_inputs["callsite"],
                "request_chars": len(judge_inputs["request_text"]),
                "response_chars": len(judge_inputs["response_text"]),
                "context_chars": len(judge_inputs["context_text"]),
                "generation_prompt_id": prompt.template.prompt_id,
                "generation_prompt_version": prompt.template.version,
                "generation_prompt_render_hash": prompt.render_hash,
                "judge_prompt_id": judge_template.prompt_id,
                "judge_prompt_version": judge_template.version,
                "judge_prompt_render_hash": judge_rendered.render_hash,
            },
            outputs={
                "score": score,
                "label": label,
                "explanation": explanation,
            },
            status="completed",
            trace_id=trace_id,
            metadata={
                "generation_prompt_engine": prompt.template.engine,
                "generation_prompt_tags": sorted(prompt.template.tags),
                "judge_prompt_engine": judge_template.engine,
                "judge_prompt_tags": sorted(judge_template.tags),
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Prompt judge failed for %s", judge_prompt_id, exc_info=True)
        event_log.log_event(
            event_type=f"eval.{judge_name}",
            actor="eval",
            session_id=session_id,
            inputs={
                "callsite": judge_inputs.get("callsite", ""),
                "generation_prompt_id": prompt.template.prompt_id,
                "generation_prompt_version": prompt.template.version,
                "generation_prompt_render_hash": prompt.render_hash,
                "judge_prompt_id": judge_prompt_id,
                "judge_prompt_version": judge_version or "",
                "judge_prompt_render_hash": (
                    judge_rendered.render_hash if judge_rendered is not None else ""
                ),
            },
            outputs={
                "score": 0.0,
                "label": "error",
                "explanation": str(exc),
            },
            status="failed",
            trace_id=trace_id,
            metadata={
                "generation_prompt_engine": prompt.template.engine,
                "generation_prompt_tags": sorted(prompt.template.tags),
                "judge_prompt_engine": judge_template.engine if judge_template else "",
                "judge_prompt_tags": sorted(judge_template.tags) if judge_template else [],
            },
        )


def _clone_provider(provider: Any) -> Any:
    try:
        return copy.deepcopy(provider)
    except Exception:  # noqa: BLE001
        return provider


def _call_provider_generate(
    provider: Any,
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    tool_choice: str,
    timeout_s: int | float | None,
) -> ProviderResult:
    kwargs: dict[str, Any] = {
        "messages": messages,
        "tools": tools,
        "tool_choice": tool_choice,
    }
    if timeout_s is not None:
        kwargs["timeout_s"] = timeout_s
    try:
        return _normalize_provider_result(provider.generate(**kwargs))
    except TypeError:
        kwargs.pop("timeout_s", None)
    try:
        return _normalize_provider_result(provider.generate(**kwargs))
    except TypeError:
        kwargs.pop("tool_choice", None)
        return _normalize_provider_result(provider.generate(**kwargs))


def _normalize_provider_result(result: Any) -> ProviderResult:
    if isinstance(result, ProviderResult):
        return result
    if isinstance(result, str):
        return ProviderResult(text=result)
    if isinstance(result, dict):
        text = str(result.get("text") or result.get("content") or "")
        tool_calls_raw = result.get("tool_calls") or []
        tool_calls = []
        for item in tool_calls_raw:
            if isinstance(item, dict):
                tool_calls.append(
                    {
                        "id": item.get("id", ""),
                        "name": item.get("name", ""),
                        "arguments": item.get("arguments", {}),
                    }
                )
        provider_result = ProviderResult(text=text)
        if tool_calls:
            from brain.providers.base import ToolCall

            provider_result.tool_calls = [
                ToolCall(
                    id=str(item["id"]),
                    name=str(item["name"]),
                    arguments=(item["arguments"] if isinstance(item["arguments"], dict) else {}),
                )
                for item in tool_calls
            ]
        return provider_result
    if hasattr(result, "text"):
        provider_result = ProviderResult(
            text=str(getattr(result, "text", "") or ""),
            input_tokens=int(getattr(result, "input_tokens", 0) or 0),
            output_tokens=int(getattr(result, "output_tokens", 0) or 0),
            cache_read_tokens=int(getattr(result, "cache_read_tokens", 0) or 0),
            cache_creation_tokens=int(getattr(result, "cache_creation_tokens", 0) or 0),
            degraded=bool(getattr(result, "degraded", False)),
            degradation_reason=getattr(result, "degradation_reason", None),
            provider_failures=list(getattr(result, "provider_failures", []) or []),
            partial=bool(getattr(result, "partial", False)),
        )
        tool_calls_raw = getattr(result, "tool_calls", None) or []
        if tool_calls_raw:
            from brain.providers.base import ToolCall

            provider_result.tool_calls = [
                item
                if isinstance(item, ToolCall)
                else ToolCall(
                    id=str(getattr(item, "id", "")),
                    name=str(getattr(item, "name", "")),
                    arguments=(
                        getattr(item, "arguments", {})
                        if isinstance(getattr(item, "arguments", {}), dict)
                        else {}
                    ),
                    thought_signature=getattr(item, "thought_signature", None),
                )
                for item in tool_calls_raw
            ]
        return provider_result
    raise TypeError(f"Unsupported provider result type: {type(result)!r}")


def _parse_judge_response(
    raw: str,
    *,
    positive_label: str,
    negative_label: str,
) -> tuple[float, str, str]:
    lines = [line.strip() for line in raw.strip().splitlines() if line.strip()]
    if not lines:
        raise ValueError("Judge returned an empty response")
    label = lines[0].lower()
    explanation = lines[1] if len(lines) > 1 else lines[0]
    if positive_label and label == positive_label.lower():
        return 1.0, label, explanation
    if negative_label and label == negative_label.lower():
        return 0.0, label, explanation
    raise ValueError(f"Could not parse label from response: {raw[:160]!r}")


def _messages_from_rendered(rendered: RenderedPrompt, *, default_role: str) -> list[dict[str, str]]:
    if rendered.rendered_messages:
        return [dict(message) for message in rendered.rendered_messages]
    text = rendered.rendered_text or ""
    if not text.strip():
        return []
    return [{"role": default_role, "content": text}]


def _messages_to_text(messages: list[dict[str, Any]] | tuple[dict[str, Any], ...]) -> str:
    parts = []
    for message in messages:
        role = str(message.get("role", "user")).strip()
        content = str(message.get("content", "")).strip()
        if not content:
            continue
        parts.append(f"[{role}] {content}")
    return "\n\n".join(parts)
