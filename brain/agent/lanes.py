"""Concurrency lane management for sub-agent execution."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, Future
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable


class LanePriority(Enum):
    """Priority levels for execution lanes."""

    LOW = 1
    NORMAL = 2
    HIGH = 3

    @classmethod
    def from_string(cls, value: str) -> "LanePriority":
        try:
            return cls[value.upper()]
        except KeyError:
            return cls.NORMAL


@dataclass
class LaneConfig:
    """Configuration for an execution lane."""

    name: str
    max_concurrent: int = 2
    priority: LanePriority = LanePriority.NORMAL
    timeout_s: int = 300  # 5 minutes default


@dataclass
class LaneStats:
    """Statistics for a lane."""

    active: int = 0
    completed: int = 0
    failed: int = 0
    total_duration_ms: int = 0

    @property
    def avg_duration_ms(self) -> float:
        if self.completed == 0:
            return 0.0
        return self.total_duration_ms / self.completed


@dataclass
class LaneTask:
    """A task submitted to a lane."""

    id: str
    lane_name: str
    future: Future[Any] | None = None
    result: Any = None
    error: str | None = None
    duration_ms: int = 0


class Lane:
    """
    An execution lane with bounded concurrency.

    Lanes provide isolation and resource management for sub-agent execution.
    """

    def __init__(self, config: LaneConfig):
        self.config = config
        self._executor = ThreadPoolExecutor(
            max_workers=config.max_concurrent,
            thread_name_prefix=f"lane-{config.name}",
        )
        self._stats = LaneStats()
        self._lock = threading.Lock()
        self._tasks: dict[str, LaneTask] = {}

    @property
    def name(self) -> str:
        return self.config.name

    @property
    def stats(self) -> LaneStats:
        with self._lock:
            return LaneStats(
                active=self._stats.active,
                completed=self._stats.completed,
                failed=self._stats.failed,
                total_duration_ms=self._stats.total_duration_ms,
            )

    def submit(
        self,
        task_id: str,
        fn: Callable[[], Any],
    ) -> LaneTask:
        """Submit a task to this lane."""
        import time

        def wrapped() -> Any:
            start = time.perf_counter()
            try:
                with self._lock:
                    self._stats.active += 1
                result = fn()
                with self._lock:
                    self._stats.completed += 1
                    task = self._tasks.get(task_id)
                    if task:
                        task.result = result
                        task.duration_ms = int((time.perf_counter() - start) * 1000)
                        self._stats.total_duration_ms += task.duration_ms
                return result
            except Exception as exc:
                with self._lock:
                    self._stats.failed += 1
                    task = self._tasks.get(task_id)
                    if task:
                        task.error = str(exc)
                        task.duration_ms = int((time.perf_counter() - start) * 1000)
                raise
            finally:
                with self._lock:
                    self._stats.active -= 1

        future = self._executor.submit(wrapped)
        task = LaneTask(id=task_id, lane_name=self.name, future=future)

        with self._lock:
            self._tasks[task_id] = task

        return task

    def get_task(self, task_id: str) -> LaneTask | None:
        """Get a task by ID."""
        with self._lock:
            return self._tasks.get(task_id)

    def cancel(self, task_id: str) -> bool:
        """Cancel a task if possible."""
        with self._lock:
            task = self._tasks.get(task_id)
            if task and task.future:
                return task.future.cancel()
        return False

    def shutdown(self, wait: bool = True) -> None:
        """Shutdown the lane executor."""
        self._executor.shutdown(wait=wait)


class LaneManager:
    """
    Manages multiple execution lanes for sub-agent concurrency control.

    Provides named lanes with different concurrency limits and priorities.
    """

    # Default lane configurations
    DEFAULT_LANES = {
        "default": LaneConfig(name="default", max_concurrent=3),
        "research": LaneConfig(name="research", max_concurrent=2, timeout_s=600),
        "fast": LaneConfig(name="fast", max_concurrent=5, priority=LanePriority.HIGH),
        "background": LaneConfig(name="background", max_concurrent=1, priority=LanePriority.LOW),
    }

    def __init__(self, configs: dict[str, LaneConfig] | None = None):
        self._configs = configs or dict(self.DEFAULT_LANES)
        self._lanes: dict[str, Lane] = {}
        self._lock = threading.Lock()

    def get_lane(self, name: str = "default") -> Lane:
        """Get or create a lane by name."""
        with self._lock:
            if name not in self._lanes:
                config = self._configs.get(name)
                if config is None:
                    # Create with default config
                    config = LaneConfig(name=name)
                    self._configs[name] = config
                self._lanes[name] = Lane(config)
            return self._lanes[name]

    def submit(
        self,
        task_id: str,
        fn: Callable[[], Any],
        lane: str = "default",
    ) -> LaneTask:
        """Submit a task to a named lane."""
        return self.get_lane(lane).submit(task_id, fn)

    def get_task(self, task_id: str) -> LaneTask | None:
        """Find a task across all lanes."""
        with self._lock:
            for lane in self._lanes.values():
                task = lane.get_task(task_id)
                if task:
                    return task
        return None

    def get_all_stats(self) -> dict[str, LaneStats]:
        """Get stats for all lanes."""
        with self._lock:
            return {name: lane.stats for name, lane in self._lanes.items()}

    def shutdown(self, wait: bool = True) -> None:
        """Shutdown all lanes."""
        with self._lock:
            for lane in self._lanes.values():
                lane.shutdown(wait=wait)
            self._lanes.clear()
