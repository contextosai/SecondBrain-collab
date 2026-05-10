from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from brain.storage.context_db import ContextDB

logger = logging.getLogger(__name__)

AutomationHandler = Callable[[list[dict[str, Any]]], None]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AutomationRunStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class AutomationContext:
    """Context payload passed to typed code and LLM automation handlers."""

    rows: list[dict[str, Any]]
    query: str
    triggered_at: str = field(default_factory=_utc_now)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_prompt_json(self, *, limit: int = 20) -> str:
        return json.dumps(
            {
                "query": self.query,
                "triggered_at": self.triggered_at,
                "metadata": self.metadata,
                "context": self.rows[: max(1, int(limit))],
            },
            ensure_ascii=True,
            sort_keys=True,
        )


@dataclass(frozen=True)
class AutomationRunResult:
    """Structured result from one automation handler invocation."""

    name: str
    status: AutomationRunStatus
    output: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    started_at: str = field(default_factory=_utc_now)
    finished_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status.value,
            "output": dict(self.output),
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "metadata": dict(self.metadata),
        }


TypedAutomationHandler = Callable[[AutomationContext], AutomationRunResult | dict[str, Any] | None]


class CodeAutomation:
    """Typed wrapper for deterministic Python automation logic."""

    def __init__(
        self,
        name: str,
        handler: TypedAutomationHandler,
        *,
        description: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.description = description
        self.handler = handler
        self.metadata = dict(metadata or {})

    def run(self, context: AutomationContext) -> AutomationRunResult:
        started_at = _utc_now()
        result = self.handler(context)
        return _coerce_result(
            result,
            name=self.name,
            started_at=started_at,
            metadata={"description": self.description, **self.metadata},
        )


class LLMAutomation:
    """LLM-backed automation handler with explicit provider injection.

    ``provider`` should implement the local ``LLMProvider.generate`` method.
    The class intentionally does not create a provider by default, keeping the
    legacy automation engine offline-safe unless a caller opts into model use.
    """

    def __init__(
        self,
        name: str,
        *,
        provider: Any,
        prompt: str,
        system_prompt: str | None = None,
        max_context_items: int = 20,
        timeout_s: int = 60,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.provider = provider
        self.prompt = prompt
        self.system_prompt = system_prompt or (
            "You are running a SecondBrain automation. Use the supplied local "
            "context only, return concise findings, and call out uncertainty."
        )
        self.max_context_items = max(1, int(max_context_items))
        self.timeout_s = max(1, int(timeout_s))
        self.metadata = dict(metadata or {})

    def run(self, context: AutomationContext) -> AutomationRunResult:
        started_at = _utc_now()
        messages = [
            {"role": "system", "content": self.system_prompt},
            {
                "role": "user",
                "content": "\n\n".join(
                    [
                        self.prompt.strip(),
                        "Automation context JSON:",
                        context.to_prompt_json(limit=self.max_context_items),
                    ]
                ),
            },
        ]
        result = self.provider.generate(
            messages=messages,
            tools=[],
            tool_choice="none",
            timeout_s=self.timeout_s,
        )
        return AutomationRunResult(
            name=self.name,
            status=AutomationRunStatus.COMPLETED,
            output={
                "text": getattr(result, "text", "") or "",
                "input_tokens": int(getattr(result, "input_tokens", 0) or 0),
                "output_tokens": int(getattr(result, "output_tokens", 0) or 0),
                "responding_provider": getattr(result, "responding_provider", "") or "",
            },
            started_at=started_at,
            finished_at=_utc_now(),
            metadata=dict(self.metadata),
        )


class AutomationEngine:
    """
    Runs background scripts periodically to act on the captured context.
    Similar to 'pipes', these are background agent workflows.
    """

    def __init__(
        self,
        db: ContextDB,
        *,
        handlers: Iterable[Any] | None = None,
        context_query: str | None = None,
        interval_seconds: int = 3600,
        context_limit: int = 100,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.db = db
        self.running = False
        self.interval_seconds = interval_seconds
        self.context_limit = max(1, int(context_limit))
        self.context_query = context_query
        self._handlers = list(handlers or [])
        self._thread: threading.Thread | None = None
        self.metadata = dict(metadata or {})
        self.last_results: list[AutomationRunResult] = []

    def register(self, handler: Any) -> None:
        self._handlers.append(handler)

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self, *, timeout_s: float | None = 5.0) -> None:
        self.running = False
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_s)

    def _run_loop(self) -> None:
        while self.running:
            self.run_automations()
            time.sleep(self.interval_seconds)

    def run_automations(self) -> int:
        """Run handlers once and return the legacy successful-handler count."""
        return sum(
            1 for result in self.run_once() if result.status == AutomationRunStatus.COMPLETED
        )

    def run_once(self) -> list[AutomationRunResult]:
        """Run handlers once and return structured per-handler results."""
        if not self._handlers:
            self.last_results = []
            return []
        if not self.context_query:
            logger.warning("AutomationEngine has handlers but no context query configured.")
            self.last_results = []
            return []
        try:
            rows = self.db.search_context(query=self.context_query, limit=self.context_limit)
        except Exception:
            logger.exception("AutomationEngine context search failed")
            self.last_results = []
            return []
        if not rows:
            self.last_results = []
            return []

        context = AutomationContext(
            rows=rows,
            query=self.context_query,
            metadata=self.metadata,
        )
        results: list[AutomationRunResult] = []
        for handler in self._handlers:
            started_at = _utc_now()
            try:
                if hasattr(handler, "run"):
                    raw_result = handler.run(context)
                else:
                    handler(rows)
                    raw_result = None
                results.append(
                    _coerce_result(
                        raw_result,
                        name=_handler_name(handler),
                        started_at=started_at,
                    )
                )
            except Exception as exc:
                logger.exception("Automation handler failed")
                results.append(
                    AutomationRunResult(
                        name=_handler_name(handler),
                        status=AutomationRunStatus.FAILED,
                        error=str(exc),
                        started_at=started_at,
                        finished_at=_utc_now(),
                    )
                )
        self.last_results = results
        return results


def _handler_name(handler: Any) -> str:
    return str(
        getattr(handler, "name", None)
        or getattr(handler, "__name__", None)
        or handler.__class__.__name__
    )


def _coerce_result(
    result: AutomationRunResult | dict[str, Any] | None,
    *,
    name: str,
    started_at: str,
    metadata: dict[str, Any] | None = None,
) -> AutomationRunResult:
    if isinstance(result, AutomationRunResult):
        if result.finished_at is not None:
            return result
        return AutomationRunResult(
            name=result.name,
            status=result.status,
            output=result.output,
            error=result.error,
            started_at=result.started_at,
            finished_at=_utc_now(),
            metadata={**dict(metadata or {}), **result.metadata},
        )
    if isinstance(result, dict):
        return AutomationRunResult(
            name=str(result.get("name") or name),
            status=_coerce_status(result.get("status")),
            output=result.get("output") if isinstance(result.get("output"), dict) else result,
            error=str(result.get("error")) if result.get("error") else None,
            started_at=started_at,
            finished_at=_utc_now(),
            metadata=dict(metadata or {}),
        )
    return AutomationRunResult(
        name=name,
        status=AutomationRunStatus.COMPLETED,
        started_at=started_at,
        finished_at=_utc_now(),
        metadata=dict(metadata or {}),
    )


def _coerce_status(value: Any) -> AutomationRunStatus:
    if isinstance(value, AutomationRunStatus):
        return value
    return AutomationRunStatus(str(value or AutomationRunStatus.COMPLETED.value))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    db = ContextDB()
    engine = AutomationEngine(db)
    if not engine._handlers:
        raise SystemExit("No automation handlers configured.")
    engine.start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        engine.stop()
