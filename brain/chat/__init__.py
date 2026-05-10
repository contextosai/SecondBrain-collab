"""Chat REPL package with lazy exports to avoid import cycles."""

from __future__ import annotations

from typing import Any

__all__ = ["ChatRepl", "ChatSessionState"]


def __getattr__(name: str) -> Any:
    if name in {"ChatRepl", "ChatSessionState"}:
        from .repl import ChatRepl, ChatSessionState

        return {"ChatRepl": ChatRepl, "ChatSessionState": ChatSessionState}[name]
    raise AttributeError(name)
