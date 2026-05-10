"""Lifecycle plugin that pushes trajectory events into a queue for streaming.

Used by ``POST /v1/grounded/answer/stream`` to surface retrieval steps,
intermediate observations, and the final answer as Server-Sent Events
instead of blocking until the multi-step grounded loop completes.

Each lifecycle callback maps to a streaming event:

  * ``on_start``   → ``run_started`` (trajectory_id, prompt)
  * ``after_step`` → ``step``        (step kind, content, retrieval payload)
  * ``on_finish``  → ``run_complete``(final answer, citations, gate result)

The plugin **never blocks** the grounded loop — events are pushed onto a
non-blocking queue. The streaming route drains the queue from a separate
thread/coroutine and formats each event as SSE on the wire.
"""

from __future__ import annotations

import queue
import time
from typing import Any

from brain.grounded.harness.lifecycle import LifecycleHook
from brain.grounded.harness.trajectory import Trajectory, TrajectoryStep


# Sentinel used to signal the producer is done. Distinguished from None
# because None could legitimately appear in event payloads.
_DONE = object()


class StreamingPlugin(LifecycleHook):
    """Push trajectory events into ``self.events`` as the loop runs.

    Subscribers (e.g. the SSE route's generator) drain the queue and
    format each event for the wire. ``mark_done()`` posts the sentinel so
    consumers know to terminate the stream.
    """

    name = "streaming"

    def __init__(self, max_queue: int = 1024) -> None:
        # Bounded queue — defends against runaway producers if the consumer
        # disconnects. With max_queue=1024 we'd buffer ~1024 lifecycle events
        # which is far above any realistic grounded-loop step count.
        self.events: "queue.Queue[Any]" = queue.Queue(maxsize=max_queue)
        self._closed = False

    # ── Lifecycle hooks ────────────────────────────────────────────────────

    def on_start(self, trajectory: Trajectory) -> None:
        self._emit(
            "run_started",
            {
                "trajectory_id": trajectory.trajectory_id,
                "prompt": trajectory.prompt,
                "ts": time.time(),
            },
        )

    def after_step(self, trajectory: Trajectory, step: TrajectoryStep) -> None:
        payload: dict[str, Any] = {
            "step_index": step.step_index,
            "kind": step.kind.value,
            "content": (step.content or "")[:2000],
            "ts": time.time(),
        }
        if step.retrieval is not None:
            ev = step.retrieval
            payload["retrieval"] = {
                "query": ev.query,
                "chunk_count": len(ev.chunk_ids),
                "chunk_ids": list(ev.chunk_ids),
                "scores": [float(s) for s in ev.scores],
                "source_paths": list(ev.source_paths),
            }
        self._emit("step", payload)

    def on_finish(self, trajectory: Trajectory) -> None:
        citations = []
        for c in trajectory.citations or []:
            chunk_id = getattr(c, "chunk_id", "") or ""
            chunk_hash = chunk_id.rsplit("#", 1)[1] if "#" in chunk_id else chunk_id
            citations.append(
                {
                    "chunk_hash": chunk_hash,
                    "source_path": getattr(c, "source_path", "") or "",
                    "score": float(getattr(c, "score", 0.0) or 0.0),
                }
            )
        self._emit(
            "run_complete",
            {
                "trajectory_id": trajectory.trajectory_id,
                "final_answer": trajectory.final_answer,
                "termination_reason": trajectory.termination_reason,
                "citation_gate": trajectory.metadata.get("citation_gate"),
                "citations": citations,
                "ts": time.time(),
            },
        )
        self.mark_done()

    # ── Producer / consumer interface ──────────────────────────────────────

    def _emit(self, event_type: str, data: dict[str, Any]) -> None:
        if self._closed:
            return
        try:
            self.events.put_nowait({"type": event_type, "data": data})
        except queue.Full:
            # Don't crash the run if the consumer is slow / gone.
            pass

    def mark_done(self) -> None:
        """Signal that no more events will be produced."""
        self._closed = True
        try:
            self.events.put_nowait(_DONE)
        except queue.Full:
            pass

    def emit_error(self, exc: BaseException) -> None:
        """Surface an exception from the runner thread to consumers."""
        try:
            self.events.put_nowait(
                {
                    "type": "error",
                    "data": {
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                        "ts": time.time(),
                    },
                }
            )
        except queue.Full:
            pass
        self.mark_done()


def is_done_sentinel(value: Any) -> bool:
    """Return True iff ``value`` is the streaming-done sentinel."""
    return value is _DONE
