"""Named-stage event emitter for the ingest pipeline.

Replaces the ad-hoc ``_emit_event`` / ``_fail`` pattern in
``brain/ingest/pipeline.py`` with a context-managed stage emitter. Each
stage transition produces an :class:`IngestObservation` that is logged to
:class:`brain.state.event_log.EventLog` and accumulated on the
``PipelineResult``, so callers can see exactly which stages ran, how
long each took, and whether any failed — without exceptions being
silently swallowed downstream.

Usage::

    emitter = PipelineEventEmitter(event_log, capture)
    with emitter.stage(PipelineStage.CLASSIFIED, note_type=note_type) as fields:
        ...do work, optionally mutate fields...
    observations = emitter.observations()
"""

from __future__ import annotations

import time
import traceback as _traceback
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterator

from brain.ingest.models import RawCapture
from brain.state.event_log import EventLog


class PipelineStage(str, Enum):
    RECEIVED = "received"
    DEDUPED = "deduped"
    PERSISTED = "persisted"
    CLASSIFIED = "classified"
    EXTRACTED = "extracted"
    DISTILLED = "distilled"
    WRITTEN = "written"
    INDEXED = "indexed"
    FAILED = "failed"


# Stages that are always logged to the event log even when verbose=False.
# Everything else stays in-memory on the PipelineResult.
_ALWAYS_LOGGED = {
    PipelineStage.RECEIVED,
    PipelineStage.INDEXED,  # terminal happy-path stage
    PipelineStage.FAILED,
}


@dataclass(frozen=True)
class StageFailure:
    stage: PipelineStage
    error_type: str
    message: str
    traceback: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage.value,
            "error_type": self.error_type,
            "message": self.message,
            "traceback": self.traceback,
        }


@dataclass
class IngestObservation:
    capture_id: str
    stage: PipelineStage
    started_at: float
    duration_ms: float
    ok: bool
    fields: dict[str, Any] = field(default_factory=dict)
    failure: StageFailure | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "capture_id": self.capture_id,
            "stage": self.stage.value,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
            "ok": self.ok,
            "fields": dict(self.fields),
            "failure": self.failure.to_dict() if self.failure else None,
        }


class PipelineEventEmitter:
    """Context-manager wrapper around ``EventLog`` for ingest stages.

    The emitter is constructed once per capture. Each stage opens a
    ``with emitter.stage(...) as fields`` block; mutating ``fields`` inside
    the block enriches the resulting observation. Exceptions raised inside
    the block are captured into a :class:`StageFailure` and re-raised so
    the pipeline can decide whether to bail or continue (the current
    pipeline catches them at the outermost level for non-terminal stages,
    and now records them instead of swallowing).
    """

    def __init__(
        self,
        event_log: EventLog | None,
        capture: RawCapture,
        *,
        verbose: bool = True,
    ):
        self.event_log = event_log
        self.capture = capture
        self.verbose = bool(verbose)
        self._observations: list[IngestObservation] = []

    @contextmanager
    def stage(self, stage: PipelineStage, **fields: Any) -> Iterator[dict[str, Any]]:
        started_at = time.monotonic()
        live_fields: dict[str, Any] = dict(fields)
        try:
            yield live_fields
        except Exception as exc:
            duration_ms = (time.monotonic() - started_at) * 1000.0
            failure = StageFailure(
                stage=stage,
                error_type=type(exc).__name__,
                message=str(exc)[:1000],
                traceback=_traceback.format_exc()[:4000],
            )
            obs = IngestObservation(
                capture_id=self.capture.capture_id,
                stage=stage,
                started_at=started_at,
                duration_ms=duration_ms,
                ok=False,
                fields=live_fields,
                failure=failure,
            )
            self._observations.append(obs)
            self._log(obs)
            raise
        duration_ms = (time.monotonic() - started_at) * 1000.0
        obs = IngestObservation(
            capture_id=self.capture.capture_id,
            stage=stage,
            started_at=started_at,
            duration_ms=duration_ms,
            ok=True,
            fields=live_fields,
        )
        self._observations.append(obs)
        self._log(obs)

    def record_failure(
        self,
        stage: PipelineStage,
        exc: BaseException,
        *,
        fields: dict[str, Any] | None = None,
    ) -> IngestObservation:
        """Record a failure that was caught at the call site rather than
        propagated through ``stage()``. Used by stage 7 (indexing) where
        we want to keep the pipeline returning a valid result instead of
        raising."""
        failure = StageFailure(
            stage=stage,
            error_type=type(exc).__name__,
            message=str(exc)[:1000],
            traceback="".join(_traceback.format_exception(type(exc), exc, exc.__traceback__))[
                :4000
            ],
        )
        obs = IngestObservation(
            capture_id=self.capture.capture_id,
            stage=stage,
            started_at=time.monotonic(),
            duration_ms=0.0,
            ok=False,
            fields=dict(fields or {}),
            failure=failure,
        )
        self._observations.append(obs)
        self._log(obs)
        return obs

    def observations(self) -> list[IngestObservation]:
        return list(self._observations)

    def _log(self, obs: IngestObservation) -> None:
        if self.event_log is None:
            return
        if not self.verbose and obs.ok and obs.stage not in _ALWAYS_LOGGED:
            return
        try:
            inputs: dict[str, Any] = {
                "capture_id": obs.capture_id,
                "duration_ms": round(obs.duration_ms, 2),
            }
            if obs.fields:
                inputs.update(obs.fields)
            outputs: dict[str, Any] = {}
            if obs.failure is not None:
                outputs["failure"] = obs.failure.to_dict()
            self.event_log.log_event(
                event_type=f"capture.{obs.stage.value}",
                actor="capture_pipeline",
                inputs=inputs,
                outputs=outputs or None,
                status="completed" if obs.ok else "failed",
                latency_ms=int(obs.duration_ms),
            )
        except Exception:
            # Event-log write must never block the pipeline.
            pass


__all__ = [
    "IngestObservation",
    "PipelineEventEmitter",
    "PipelineStage",
    "StageFailure",
]
