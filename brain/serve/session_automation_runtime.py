"""Background sweeping for recurring background-session automations in sb serve."""

from __future__ import annotations

import asyncio
import os
from contextlib import suppress
from typing import Any

from brain.background_sessions.automations import BackgroundSessionAutomationRunner

from brain.state import EventLog


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


class SessionAutomationRuntime:
    """Launch due scout/background-session automations on a loop."""

    def __init__(
        self,
        *,
        services: Any,
        event_log: EventLog,
        enabled: bool = True,
        interval_seconds: int = 30,
        run_on_startup: bool = True,
    ) -> None:
        self.services = services
        self.event_log = event_log
        self.enabled = enabled
        self.interval_seconds = max(1, int(interval_seconds))
        self.run_on_startup = run_on_startup
        self._task: asyncio.Task[None] | None = None

    @classmethod
    def from_env(cls, *, services: Any, event_log: EventLog) -> SessionAutomationRuntime:
        return cls(
            services=services,
            event_log=event_log,
            enabled=_env_flag("SB_SERVE_SESSION_AUTOMATIONS_ENABLED", True),
            interval_seconds=_env_int("SB_SERVE_SESSION_AUTOMATIONS_INTERVAL_S", 30),
            run_on_startup=_env_flag("SB_SERVE_SESSION_AUTOMATIONS_RUN_ON_STARTUP", True),
        )

    def run_due_once(
        self,
        *,
        trigger: str,
        as_of: str | None = None,
        limit: int = 20,
        dry_run: bool = False,
        detach: bool = True,
    ) -> dict[str, Any]:
        runner = BackgroundSessionAutomationRunner(services=self.services)
        try:
            if dry_run:
                store = runner.store
                runs = [
                    runner.preview_run(row.automation_id, as_of=as_of)
                    for row in store.due(as_of=as_of, limit=limit)
                ]
                result: dict[str, Any] = {"count": len(runs), "due_only": True, "runs": runs}
            else:
                result = runner.run_due(as_of=as_of, limit=limit, detach=detach)
            count = int(result.get("count") or 0)
            if trigger != "loop" or count > 0:
                self.event_log.log_event(
                    event_type="session_automations_sweep",
                    actor="system",
                    session_id="serve:session_automations",
                    inputs={
                        "trigger": trigger,
                        "as_of": as_of,
                        "limit": limit,
                        "dry_run": dry_run,
                        "detach": detach,
                    },
                    outputs={
                        "count": count,
                        "automation_ids": [
                            str(
                                (
                                    row.get("automation_id")
                                    or ((row.get("automation") or {}).get("automation_id"))
                                )
                                or ""
                            )
                            for row in result.get("runs", [])
                        ],
                        "session_ids": [
                            str(((row.get("session") or {}).get("session_id")) or "")
                            for row in result.get("runs", [])
                        ],
                    },
                    status="completed",
                    metadata={"component": "session_automation_runtime"},
                )
            return result
        except Exception as exc:
            self.event_log.log_event(
                event_type="runtime_error",
                actor="system",
                session_id="serve:session_automations",
                outputs={"error": str(exc), "trigger": trigger},
                status="failed",
                metadata={"component": "session_automation_runtime"},
            )
            raise

    async def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        if self.run_on_startup:
            await asyncio.to_thread(self.run_due_once, trigger="startup")
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.interval_seconds)
            try:
                await asyncio.to_thread(self.run_due_once, trigger="loop")
            except Exception:
                continue
