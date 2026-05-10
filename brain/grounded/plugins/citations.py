"""Citation enforcement plugin for grounded reasoning.

Enforces the Memory API's brand promise: every grounded answer must rest on
a minimum number of valid citations. In strict mode, answers that fail the
gate are rewritten with an "insufficient evidence" marker so callers can
distinguish a confidently-grounded answer from a thinly-supported one.
"""

from __future__ import annotations

import re

from brain.grounded.harness.lifecycle import LifecycleHook
from brain.grounded.harness.trajectory import StepKind, Trajectory, TrajectoryStep

_CITATION_PATTERN = re.compile(r"\[([a-zA-Z0-9_\-]+)\]")
_INSUFFICIENT_EVIDENCE_MARKER = (
    "[citation_gate:insufficient_evidence] The grounded Memory API could not "
    "produce an answer meeting the minimum citation requirement. Reason: {reason}"
)


class CitationEnforcementPlugin(LifecycleHook):
    """Tracks and validates citations in answer steps.

    Two layers of validation:
      1. Inline [chunk_id] citations in the answer text — must reference
         chunk_ids that actually appear in trajectory retrieval events.
      2. Trajectory-level citation count — `traj.citations` (built from
         retrieval events) must contain at least ``min_citations`` entries.

    When ``strict`` is True, gate failures rewrite ``traj.final_answer`` with
    an insufficient-evidence marker. The gate result is always recorded at
    ``traj.metadata['citation_gate']`` so callers can inspect it.
    """

    name = "citation_enforcement"

    def __init__(
        self,
        *,
        strict: bool = False,
        min_citations: int = 1,
        min_valid_inline: int = 0,
    ):
        self.strict = strict
        self.min_citations = max(0, int(min_citations))
        self.min_valid_inline = max(0, int(min_valid_inline))
        self.valid_citations: list[str] = []
        self.invalid_citations: list[str] = []

    def after_step(self, trajectory: Trajectory, step: TrajectoryStep) -> None:
        if step.kind != StepKind.ANSWER:
            return

        retrieved_ids = trajectory.unique_chunk_ids()
        cited = set(_CITATION_PATTERN.findall(step.content))

        self.valid_citations = [c for c in cited if c in retrieved_ids]
        self.invalid_citations = [c for c in cited if c not in retrieved_ids]

        step.metadata["citations_valid"] = len(self.valid_citations)
        step.metadata["citations_invalid"] = len(self.invalid_citations)
        step.metadata["citations_total"] = len(cited)

    def on_finish(self, trajectory: Trajectory) -> None:
        # The environment doesn't fire after_step for ANSWER steps, so re-parse
        # inline citations here to be self-sufficient.
        answer_steps = [s for s in trajectory.steps if s.kind == StepKind.ANSWER]
        if answer_steps:
            retrieved_ids = trajectory.unique_chunk_ids()
            cited = set(_CITATION_PATTERN.findall(answer_steps[-1].content))
            self.valid_citations = [c for c in cited if c in retrieved_ids]
            self.invalid_citations = [c for c in cited if c not in retrieved_ids]

        actual_citations = len(trajectory.citations)
        gate_passed, reason = self._evaluate_gate(actual_citations)

        gate_result = {
            "passed": gate_passed,
            "reason": reason,
            "min_citations": self.min_citations,
            "actual_citations": actual_citations,
            "min_valid_inline": self.min_valid_inline,
            "valid_inline": list(self.valid_citations),
            "invalid_inline": list(self.invalid_citations),
            "strict": self.strict,
        }
        trajectory.metadata["citation_gate"] = gate_result

        # Bump the Prometheus counter — best-effort, never block on import or
        # registry mutation errors. The /metrics endpoint reads from a
        # process-wide registry; tests that bypass FastAPI still increment.
        try:
            from brain.serve.metrics import record_citation_gate

            record_citation_gate(gate_passed)
        except Exception:  # noqa: BLE001
            pass

        if trajectory.steps:
            trajectory.steps[-1].metadata.setdefault(
                "citation_summary",
                {
                    "valid": list(self.valid_citations),
                    "invalid": list(self.invalid_citations),
                },
            )

        if not gate_passed and self.strict:
            trajectory.final_answer = _INSUFFICIENT_EVIDENCE_MARKER.format(reason=reason)
            trajectory.termination_reason = "citation_gate_failed"

    def _evaluate_gate(self, actual_citations: int) -> tuple[bool, str]:
        if actual_citations < self.min_citations:
            return (
                False,
                f"Got {actual_citations} retrieval citations; required {self.min_citations}.",
            )
        if self.invalid_citations:
            return (
                False,
                f"Answer cites unknown chunk_ids: {sorted(self.invalid_citations)}.",
            )
        if self.min_valid_inline > 0 and len(self.valid_citations) < self.min_valid_inline:
            return (
                False,
                f"Got {len(self.valid_citations)} valid inline citations; "
                f"required {self.min_valid_inline}.",
            )
        return True, "ok"
