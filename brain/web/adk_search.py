"""Google ADK-backed web search wrapper used by chat tooling."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.providers.setup_hints import gemini_missing_key_message, resolve_gemini_api_key


class WebSearchUnavailableError(RuntimeError):
    """Raised when web search is requested but unavailable."""


@dataclass
class WebSearchResult:
    answer_text: str
    sources: list[dict[str, str]]
    rendered_content_path: str | None = None
    suggestions: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "answer_text": self.answer_text,
            "sources": self.sources,
            "rendered_content_path": self.rendered_content_path,
            "suggestions": self.suggestions or [],
        }


def _extract_urls(text: str) -> list[str]:
    return re.findall(r"https?://[^\s)>\"]+", text or "")


def _extract_rendered_content(payload: Any) -> str | None:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in {"renderedContent", "rendered_content"} and isinstance(value, str):
                return value
            extracted = _extract_rendered_content(value)
            if extracted:
                return extracted
    elif isinstance(payload, list):
        for item in payload:
            extracted = _extract_rendered_content(item)
            if extracted:
                return extracted
    return None


def _json_default(value: Any) -> Any:
    """Best-effort JSON coercion for ADK event payloads."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, bytearray):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, memoryview):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)


def _safe_json_dumps(value: Any) -> str:
    return json.dumps(value, default=_json_default)


def _default_state_dir() -> Path:
    try:
        from brain.config import get_state_dir

        return get_state_dir().expanduser().resolve()
    except Exception:
        return (Path.home() / ".secondbrain" / "state").resolve()


def _extract_text_from_event(event: Any) -> str:
    """Return plain text from an ADK event's content parts.

    Tries direct attribute access first (ADK Event objects), then falls back
    to model_dump() for pydantic models.  Returns an empty string when no
    text parts are found (e.g. pure function-call events).
    """
    # Direct attribute path: event.content.parts[].text
    content = getattr(event, "content", None)
    if content is not None:
        parts = getattr(content, "parts", None) or []
        texts = [str(p.text) for p in parts if getattr(p, "text", None)]
        if texts:
            return " ".join(texts)

    # Pydantic model_dump() path
    if hasattr(event, "model_dump"):
        d = event.model_dump()
        content_d = d.get("content") or {}
        if isinstance(content_d, dict):
            texts = [
                str(p["text"])
                for p in content_d.get("parts", [])
                if isinstance(p, dict) and p.get("text")
            ]
            if texts:
                return " ".join(texts)

    return ""


def _is_final_response(event: Any) -> bool:
    """Return True when the event represents the agent's final answer."""
    if hasattr(event, "is_final_response") and callable(event.is_final_response):
        try:
            return bool(event.is_final_response())
        except Exception:
            pass
    return False


class ADKSearchClient:
    """Isolated ADK agent wrapper around the google_search tool."""

    def __init__(self, model: str = "gemini-2.0-flash", state_dir: Path | None = None):
        self.model = model
        self.state_dir = (
            Path(state_dir).expanduser().resolve()
            if state_dir is not None
            else _default_state_dir()
        )

    def is_available(self) -> tuple[bool, str | None]:
        if not resolve_gemini_api_key():
            return False, gemini_missing_key_message(feature="web search")
        try:
            import google.adk  # noqa: F401
        except ImportError:
            return False, "google-adk is not installed."
        return True, None

    def _write_rendered_content(self, rendered_content: str) -> str:
        rendered_dir = self.state_dir / "web" / "rendered"
        rendered_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        out_path = rendered_dir / f"{ts}.html"
        out_path.write_text(rendered_content, encoding="utf-8")
        return str(out_path)

    @staticmethod
    def _run_awaitable(awaitable_obj: Any) -> Any:
        """Run an awaitable from synchronous code (persistent event loop)."""
        from brain.utils.async_bridge import run_async

        return run_async(awaitable_obj)

    @classmethod
    def _resolve_maybe_awaitable(cls, value: Any) -> Any:
        from brain.utils.async_bridge import resolve_maybe_awaitable

        return resolve_maybe_awaitable(value)

    @classmethod
    def _collect_events(cls, run_result: Any) -> list[Any]:
        """Collect events from sync/async ADK runner outputs."""
        from brain.utils.async_bridge import collect_async_iter

        resolved = cls._resolve_maybe_awaitable(run_result)
        if hasattr(resolved, "__aiter__"):
            return collect_async_iter(resolved, timeout_s=120.0)
        return list(resolved)

    @classmethod
    def _collect_events_safe(cls, run_result: Any) -> tuple[list[Any], Exception | None]:
        """Collect events while preserving partial output on iterator failures."""
        resolved = cls._resolve_maybe_awaitable(run_result)

        if hasattr(resolved, "__aiter__"):

            async def _collect_async(async_iter: Any) -> tuple[list[Any], Exception | None]:
                items: list[Any] = []
                try:
                    async for event in async_iter:
                        items.append(event)
                    return items, None
                except Exception as exc:  # pragma: no cover - defensive for ADK internals
                    return items, exc

            return cls._run_awaitable(_collect_async(resolved))

        items: list[Any] = []
        try:
            for event in resolved:
                items.append(event)
            return items, None
        except Exception as exc:  # pragma: no cover - defensive for ADK internals
            return items, exc

    def search(self, query: str) -> WebSearchResult:
        available, reason = self.is_available()
        if not available:
            raise WebSearchUnavailableError(
                f"Web search unavailable: {reason} Install google-adk to enable it."
            )

        # NOTE: ADK APIs are evolving; keep integration defensive.
        try:
            from google.adk.agents import Agent
            from google.adk.runners import Runner
            from google.adk.sessions import InMemorySessionService
            from google.adk.tools import google_search
            from google.genai import types as genai_types
        except Exception as exc:
            raise WebSearchUnavailableError(
                "Unable to import required ADK/GenAI modules for google_search."
            ) from exc

        try:
            search_agent = Agent(
                name="SearchAgent",
                model=self.model,
                tools=[google_search],
                instruction=(
                    "Use google_search to answer the user query. Return concise grounded answer with sources."  # noqa: E501
                ),
            )
            session_service = InMemorySessionService()
            runner = Runner(
                agent=search_agent,
                app_name="secondbrain_chat",
                session_service=session_service,
            )
            session = self._resolve_maybe_awaitable(
                session_service.create_session(
                    app_name="secondbrain_chat",
                    user_id="secondbrain_user",
                    session_id=f"search_{datetime.now(timezone.utc).timestamp()}",
                )
            )
            user_id = getattr(session, "user_id", None)
            if user_id is None and isinstance(session, dict):
                user_id = session.get("user_id")
            if not user_id:
                user_id = "secondbrain_user"

            session_id = getattr(session, "id", None) or getattr(session, "session_id", None)
            if not session_id and isinstance(session, dict):
                session_id = session.get("id") or session.get("session_id")
            if not session_id:
                session_id = f"search_{datetime.now(timezone.utc).timestamp()}"

            content = genai_types.Content(
                role="user",
                parts=[genai_types.Part(text=query)],
            )
            events, run_error = self._collect_events_safe(
                runner.run_async(
                    user_id=user_id,
                    session_id=session_id,
                    new_message=content,
                )
            )
            if run_error is not None and not events:
                raise WebSearchUnavailableError(
                    f"ADK search execution failed: {run_error}"
                ) from run_error
        except Exception as exc:
            raise WebSearchUnavailableError(f"ADK search execution failed: {exc}") from exc

        answer_text = ""
        sources: list[dict[str, str]] = []
        suggestions: list[str] = []
        rendered_content = None

        for event in events:
            event_dict = (
                event.model_dump()
                if hasattr(event, "model_dump")
                else (event if isinstance(event, dict) else {})
            )
            rendered_content = rendered_content or _extract_rendered_content(event_dict)

            # Extract plain text from the event's content parts.
            event_text = _extract_text_from_event(event)

            # Prefer the final-response event; collect any text as fallback.
            if event_text:
                if _is_final_response(event):
                    answer_text = event_text  # definitive answer
                elif not answer_text:
                    answer_text = event_text  # best guess so far

            # Opportunistically extract URLs from the full event payload.
            candidate_text = _safe_json_dumps(event_dict)
            for url in _extract_urls(candidate_text):
                if not any(s["url"] == url for s in sources):
                    sources.append({"title": url, "url": url, "snippet": ""})

            # Capture possible suggestions payload.
            if isinstance(event_dict, dict):
                for key in ("searchSuggestions", "suggestions"):
                    vals = event_dict.get(key)
                    if isinstance(vals, list):
                        suggestions.extend(str(v) for v in vals[:10])

        if not answer_text:
            answer_text = "No text response from web search."

        rendered_path = self._write_rendered_content(rendered_content) if rendered_content else None
        return WebSearchResult(
            answer_text=answer_text,
            sources=sources[:8],
            rendered_content_path=rendered_path,
            suggestions=suggestions[:10] or None,
        )
