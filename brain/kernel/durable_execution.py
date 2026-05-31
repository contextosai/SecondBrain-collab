"""Durable execution — checkpoint a multi-step workflow so it can resume.

``RunState`` snapshots a run between turns; this journals *within* a workflow, at
each step, so a crash or pause resumes from the last completed step instead of
restarting (and re-issuing side effects). It closes harness-audit control #25
("durable execution — checkpoint/replay mechanism for resumable workflows").

A :class:`WorkflowJournal` is an ordered list of :class:`StepCheckpoint`s. After
each step the runner calls :meth:`WorkflowJournal.record_step`; on restart it
reads :meth:`resume_point` (the first not-completed step) and replays only what
remains. Serialisable (``to_dict`` / ``from_dict``) so the journal survives the
process that wrote it.

Pure, kernel leaf.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

__all__ = ["StepStatus", "StepCheckpoint", "WorkflowJournal"]

StepStatus = Literal["pending", "running", "completed", "failed"]


@dataclass(frozen=True)
class StepCheckpoint:
    """The recorded state of one workflow step."""

    step_id: str
    index: int
    status: StepStatus = "completed"
    state: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "index": self.index,
            "status": self.status,
            "state": self.state,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StepCheckpoint":
        return cls(
            step_id=str(data["step_id"]),
            index=int(data["index"]),
            status=data.get("status", "completed"),  # type: ignore[arg-type]
            state=dict(data.get("state") or {}),
        )


@dataclass
class WorkflowJournal:
    """An ordered, resumable journal of workflow-step checkpoints."""

    workflow_id: str
    steps: list[StepCheckpoint] = field(default_factory=list)

    def record_step(
        self,
        step_id: str,
        *,
        status: StepStatus = "completed",
        state: dict[str, Any] | None = None,
    ) -> StepCheckpoint:
        cp = StepCheckpoint(
            step_id=step_id, index=len(self.steps), status=status, state=dict(state or {})
        )
        self.steps.append(cp)
        return cp

    def completed_steps(self) -> list[StepCheckpoint]:
        return [s for s in self.steps if s.status == "completed"]

    def last_completed(self) -> StepCheckpoint | None:
        done = self.completed_steps()
        return done[-1] if done else None

    def resume_point(self) -> int:
        """Index to resume from — one past the last completed step."""
        last = self.last_completed()
        return (last.index + 1) if last is not None else 0

    @property
    def is_resumable(self) -> bool:
        """True if work remains *and* some progress was made (a real resume)."""
        return any(s.status in ("failed", "running", "pending") for s in self.steps) and bool(
            self.completed_steps()
        )

    def to_dict(self) -> dict[str, Any]:
        return {"workflow_id": self.workflow_id, "steps": [s.to_dict() for s in self.steps]}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkflowJournal":
        return cls(
            workflow_id=str(data.get("workflow_id", "")),
            steps=[StepCheckpoint.from_dict(s) for s in (data.get("steps") or [])],
        )
