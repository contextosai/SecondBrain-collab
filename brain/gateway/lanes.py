"""Per-session async lanes for realtime and heartbeat execution."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


LaneCallable = Callable[[], Awaitable[Any]]


@dataclass
class _SessionQueues:
    realtime: deque[tuple[LaneCallable, asyncio.Future[Any]]] = field(default_factory=deque)
    heartbeat: deque[tuple[LaneCallable, asyncio.Future[Any]]] = field(default_factory=deque)
    worker: asyncio.Task[None] | None = None


class SessionLaneManager:
    """Serialize work per session with lane priority (realtime before heartbeat)."""

    def __init__(self) -> None:
        self._sessions: dict[str, _SessionQueues] = {}
        self._lock = asyncio.Lock()

    async def submit_realtime(self, session_id: str, op: LaneCallable) -> Any:
        return await self._submit(session_id=session_id, lane_name="realtime", op=op)

    async def submit_heartbeat(self, session_id: str, op: LaneCallable) -> Any:
        return await self._submit(session_id=session_id, lane_name="heartbeat", op=op)

    async def _submit(self, *, session_id: str, lane_name: str, op: LaneCallable) -> Any:
        session = await self._get_or_create_session(session_id)
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        item = (op, future)
        if lane_name == "realtime":
            session.realtime.append(item)
        else:
            session.heartbeat.append(item)
        if session.worker is None or session.worker.done():
            session.worker = asyncio.create_task(self._worker_loop(session_id))
        return await future

    async def _get_or_create_session(self, session_id: str) -> _SessionQueues:
        async with self._lock:
            existing = self._sessions.get(session_id)
            if existing is not None:
                return existing
            created = _SessionQueues()
            self._sessions[session_id] = created
            return created

    async def _worker_loop(self, session_id: str) -> None:
        while True:
            async with self._lock:
                session = self._sessions.get(session_id)
                if session is None:
                    return
                item: tuple[LaneCallable, asyncio.Future[Any]] | None = None
                if session.realtime:
                    item = session.realtime.popleft()
                elif session.heartbeat:
                    item = session.heartbeat.popleft()
                else:
                    if session.worker is asyncio.current_task():
                        session.worker = None
                    self._sessions.pop(session_id, None)
                    return
            op, future = item
            try:
                result = await op()
                if not future.done():
                    future.set_result(result)
            except Exception as exc:  # pragma: no cover - defensive
                if not future.done():
                    future.set_exception(exc)

    def active_session_count(self) -> int:
        return len(self._sessions)
