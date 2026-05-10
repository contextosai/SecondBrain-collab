"""Live task-event broker for local A2A streaming transports."""

from __future__ import annotations

import asyncio
import json
import queue
import threading
from dataclasses import dataclass
from typing import Any
from uuid import uuid4


@dataclass
class A2ALiveTaskEvent:
    sequence: int
    payload: dict[str, Any]


def _copy_event(event: A2ALiveTaskEvent) -> A2ALiveTaskEvent:
    return A2ALiveTaskEvent(
        sequence=event.sequence,
        payload=json.loads(json.dumps(event.payload, ensure_ascii=True)),
    )


def _copy_events(events: list[A2ALiveTaskEvent]) -> list[A2ALiveTaskEvent]:
    return [_copy_event(event) for event in events]


@dataclass
class A2AAsyncSubscription:
    token: str
    task_id: str
    queue: asyncio.Queue[list[A2ALiveTaskEvent]]
    initial_events: list[A2ALiveTaskEvent]


@dataclass
class A2ASyncSubscription:
    token: str
    task_id: str
    queue: "queue.Queue[list[A2ALiveTaskEvent]]"
    initial_events: list[A2ALiveTaskEvent]


class A2ALiveEventBroker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest_by_task: dict[str, list[A2ALiveTaskEvent]] = {}
        self._async_subscribers: dict[
            str, dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Queue[list[A2ALiveTaskEvent]]]]
        ] = {}
        self._sync_subscribers: dict[str, dict[str, "queue.Queue[list[A2ALiveTaskEvent]]"]] = {}

    def publish(self, task_id: str, events: list[A2ALiveTaskEvent]) -> None:
        copied = _copy_events(events)
        with self._lock:
            self._latest_by_task[task_id] = copied
            async_targets = list(self._async_subscribers.get(task_id, {}).values())
            sync_targets = list(self._sync_subscribers.get(task_id, {}).values())

        for loop, target_queue in async_targets:
            try:
                loop.call_soon_threadsafe(target_queue.put_nowait, _copy_events(copied))
            except Exception:
                continue
        for target_queue in sync_targets:
            try:
                target_queue.put_nowait(_copy_events(copied))
            except Exception:
                continue

    def subscribe_async(self, task_id: str) -> A2AAsyncSubscription:
        token = f"sub_{uuid4().hex[:16]}"
        target_queue: asyncio.Queue[list[A2ALiveTaskEvent]] = asyncio.Queue()
        loop = asyncio.get_running_loop()
        with self._lock:
            self._async_subscribers.setdefault(task_id, {})[token] = (loop, target_queue)
            initial_events = _copy_events(self._latest_by_task.get(task_id, []))
        return A2AAsyncSubscription(
            token=token,
            task_id=task_id,
            queue=target_queue,
            initial_events=initial_events,
        )

    def unsubscribe_async(self, subscription: A2AAsyncSubscription) -> None:
        with self._lock:
            subscribers = self._async_subscribers.get(subscription.task_id)
            if not subscribers:
                return
            subscribers.pop(subscription.token, None)
            if not subscribers:
                self._async_subscribers.pop(subscription.task_id, None)

    def subscribe_sync(self, task_id: str) -> A2ASyncSubscription:
        token = f"sub_{uuid4().hex[:16]}"
        target_queue: "queue.Queue[list[A2ALiveTaskEvent]]" = queue.Queue()
        with self._lock:
            self._sync_subscribers.setdefault(task_id, {})[token] = target_queue
            initial_events = _copy_events(self._latest_by_task.get(task_id, []))
        return A2ASyncSubscription(
            token=token,
            task_id=task_id,
            queue=target_queue,
            initial_events=initial_events,
        )

    def unsubscribe_sync(self, subscription: A2ASyncSubscription) -> None:
        with self._lock:
            subscribers = self._sync_subscribers.get(subscription.task_id)
            if not subscribers:
                return
            subscribers.pop(subscription.token, None)
            if not subscribers:
                self._sync_subscribers.pop(subscription.task_id, None)


_BROKER = A2ALiveEventBroker()


def get_a2a_live_event_broker() -> A2ALiveEventBroker:
    return _BROKER
