"""Bottom toolbar builder for the chat REPL prompt_toolkit session."""

from __future__ import annotations

from typing import Any


def build_toolbar(state: Any) -> str:
    """Build a one-line bottom toolbar string from session state.

    The returned string uses prompt_toolkit HTML-style formatting.
    Fields shown: model, permission mode, token count, cost, context usage.
    """
    parts: list[str] = []

    # Model
    model = getattr(state, "model", None) or ""
    if model:
        parts.append(model)

    # Permission mode
    mode = getattr(state, "permission_mode", None)
    if mode is not None:
        parts.append(getattr(mode, "value", str(mode)))

    # Cost tracker (if available)
    cost_tracker = getattr(state, "cost_tracker", None)
    if cost_tracker is not None:
        oneline = cost_tracker.format_oneline()
        if oneline:
            parts.append(oneline)

    # Context usage percentage
    context_pct = getattr(state, "context_pct", None)
    if context_pct is not None:
        parts.append(f"ctx {context_pct}%")

    if not parts:
        return ""
    return " | ".join(parts)


def context_label(
    state: Any,
    *,
    max_tokens: int,
    estimate_messages_tokens_fn,
) -> str:
    """Return a cached context-usage label for prompt redraws.

    Prompt-toolkit can redraw on every keystroke. Re-estimating the entire chat
    history each time makes typing sluggish in long sessions, so cache against a
    lightweight signature that changes when history changes.
    """
    history = getattr(state, "history", None) or []
    msg_count = len(history)
    signature = _history_signature(history)
    cached_signature = getattr(state, "_toolbar_history_signature", None)
    cached_label = getattr(state, "_toolbar_ctx_label", None)
    if cached_signature == signature and isinstance(cached_label, str):
        return cached_label

    try:
        token_est = estimate_messages_tokens_fn(history)
        pct = min(int(token_est / max_tokens * 100), 100) if max_tokens > 0 else 0
        state.context_pct = pct
        filled = pct // 10
        if pct >= 85:
            bar = "!" * filled + "-" * (10 - filled)
            ctx_style = "WARN "
        elif pct >= 60:
            bar = "#" * filled + "-" * (10 - filled)
            ctx_style = ""
        else:
            bar = "=" * filled + "-" * (10 - filled)
            ctx_style = ""
        label = f"ctx: {ctx_style}[{bar}] {pct}%"
    except Exception:
        label = f"msgs:{msg_count}"

    setattr(state, "_toolbar_history_signature", signature)
    setattr(state, "_toolbar_ctx_label", label)
    return label


def _history_signature(history: list[dict[str, Any]]) -> tuple[Any, ...]:
    if not history:
        return (id(history), 0, "", 0)
    last = history[-1]
    content = last.get("content", "")
    if isinstance(content, list):
        content_size = sum(len(str(part)) for part in content[:4])
    else:
        content_size = len(str(content))
    return (
        id(history),
        len(history),
        str(last.get("role", "")),
        content_size,
    )
