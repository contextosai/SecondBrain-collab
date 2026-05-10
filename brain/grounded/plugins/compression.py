"""Compression plugin — triggers context compression when history crosses a threshold."""

from __future__ import annotations

import logging
from typing import Any

from brain.grounded.harness.lifecycle import LifecycleHook
from brain.grounded.harness.trajectory import (
    CompressionEvent,
    StepKind,
    Trajectory,
    TrajectoryStep,
)

logger = logging.getLogger(__name__)

_CHARS_PER_TOKEN = 4


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // _CHARS_PER_TOKEN)


class CompressionPlugin(LifecycleHook):
    """Compress older trajectory spans when cumulative tokens exceed a threshold.

    Compression artifacts are persisted as first-class COMPRESS steps.
    Each compressed span retains traceability to original step indices.
    """

    name = "compression"

    def __init__(
        self,
        *,
        token_threshold: int = 4000,
        preserve_recent: int = 2,
        compress_fn: Any | None = None,
    ):
        self.token_threshold = token_threshold
        self.preserve_recent = preserve_recent
        self._compress_fn = compress_fn

    def after_step(self, trajectory: Trajectory, step: TrajectoryStep) -> None:
        total_tokens = sum(_estimate_tokens(s.content) for s in trajectory.steps)
        if total_tokens <= self.token_threshold:
            return

        compressible = (
            trajectory.steps[: -self.preserve_recent]
            if self.preserve_recent > 0
            else list(trajectory.steps)
        )
        compressible = [
            s for s in compressible if s.kind not in (StepKind.COMPRESS, StepKind.ANSWER)
        ]

        if not compressible:
            return

        original_tokens = sum(_estimate_tokens(s.content) for s in compressible)
        summary = self._compress(compressible)
        compressed_tokens = _estimate_tokens(summary)

        for s in compressible:
            s.content = ""
            s.metadata["compressed"] = True

        trajectory.add_step(
            StepKind.COMPRESS,
            content=summary,
            compression=CompressionEvent(
                original_token_count=original_tokens,
                compressed_token_count=compressed_tokens,
                spans_compressed=len(compressible),
                summary=summary,
            ),
        )
        logger.debug(
            "Compressed %d spans (%d -> %d tokens)",
            len(compressible),
            original_tokens,
            compressed_tokens,
        )

    def _compress(self, steps: list[TrajectoryStep]) -> str:
        if self._compress_fn is not None:
            return self._compress_fn(steps)

        parts: list[str] = []
        for s in steps:
            if s.content:
                label = s.kind.value.upper()
                parts.append(f"[{label}] {s.content[:200]}")
        return "Compressed context:\n" + "\n".join(parts)
