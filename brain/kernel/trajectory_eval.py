"""Trajectory evaluation — grade the path, not just the answer (Wave 5E follow-on).

A scorecard over final output (:mod:`brain.kernel.eval`) tells you *whether* an
agent landed the right answer; it can't tell you *how*. A run that returns the
right number after issuing a refund twice, or after skipping the eligibility
check, is a bug wearing a passing grade. This module evaluates the **tool
trajectory**: the ordered sequence of tool calls a run actually made, against a
declared expectation.

It closes the one ``fail`` in ``sb harness audit`` (control #27, "Trajectory
evals — expected vs actual tool trajectory with step quality assessment").

Author an :class:`ExpectedTrajectory` (in code or YAML), point it at a
:class:`~brain.kernel.run_result.RunResult` (or any ``RunItem`` list), and get a
typed :class:`TrajectoryResult` back: per-step diffs (matched / missing /
unexpected / wrong-args / out-of-order / forbidden), an overall score, and a
pass/fail verdict. Three match modes cover the common shapes:

* ``STRICT`` — the actual tool calls must equal the expected ones, in order.
* ``SUBSEQUENCE`` — the expected steps must appear in order; extra calls between
  them are allowed unless ``allow_unexpected=False``.
* ``UNORDERED`` — the expected steps must all appear, order irrelevant (set).

``forbid`` names tools that must never appear (e.g. a destructive write in a
read-only flow). Pure and deterministic — no agent run, no I/O — so it unit-tests
cleanly and can gate CI alongside the output evals.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable

from brain.kernel.items import RunItem, filter_items

__all__ = [
    "StepMatchMode",
    "StepStatus",
    "ToolStep",
    "ActualStep",
    "ExpectedTrajectory",
    "StepDiff",
    "TrajectoryResult",
    "extract_trajectory",
    "evaluate_trajectory",
    "evaluate_run",
]


class StepMatchMode(str, Enum):
    STRICT = "strict"  # actual == expected, in order, no extras
    SUBSEQUENCE = "subsequence"  # expected appears in order; extras allowed
    UNORDERED = "unordered"  # expected all appear; order irrelevant


class StepStatus(str, Enum):
    MATCHED = "matched"
    MISSING = "missing"  # an expected (required) step never appeared
    UNEXPECTED = "unexpected"  # an actual step not accounted for by expectation
    WRONG_ARGS = "wrong_args"  # tool matched but args_subset didn't
    OUT_OF_ORDER = "out_of_order"  # right calls, wrong order (STRICT)
    FORBIDDEN = "forbidden"  # a forbidden tool was called


# ---------------------------------------------------------------------------
# Expected + actual steps
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolStep:
    """One expected step in a trajectory.

    A step matches an actual call when the tool name matches (exact ``tool`` or
    ``tool_pattern`` regex) and every key in ``args_subset`` is present in the
    actual args with an equal value (subset match — extra actual args are fine).
    ``optional`` steps may be absent without counting as missing.
    ``require_success`` additionally demands the matched call succeeded.
    """

    tool: str = ""
    tool_pattern: str = ""
    args_subset: dict[str, Any] = field(default_factory=dict)
    optional: bool = False
    require_success: bool = True

    def matches(self, actual: "ActualStep") -> bool:
        if not self._tool_matches(actual.tool_name):
            return False
        if self.require_success and not actual.success:
            return False
        return self._args_match(actual.arguments)

    def matches_tool_only(self, actual: "ActualStep") -> bool:
        """Tool name matches but args may not — used to classify WRONG_ARGS."""
        return self._tool_matches(actual.tool_name)

    def _tool_matches(self, name: str) -> bool:
        if self.tool_pattern:
            return re.search(self.tool_pattern, name) is not None
        return name == self.tool

    def _args_match(self, args: dict[str, Any]) -> bool:
        return all(k in args and args[k] == v for k, v in self.args_subset.items())

    @property
    def label(self) -> str:
        return self.tool or f"~{self.tool_pattern}"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ToolStep":
        return cls(
            tool=str(data.get("tool", "")),
            tool_pattern=str(data.get("tool_pattern", "")),
            args_subset=dict(data.get("args_subset") or data.get("args") or {}),
            optional=bool(data.get("optional", False)),
            require_success=bool(data.get("require_success", True)),
        )


@dataclass(frozen=True)
class ActualStep:
    """One tool call a run actually made."""

    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    success: bool = True
    call_id: str | None = None


@dataclass(frozen=True)
class ExpectedTrajectory:
    """The declared expectation for a run's tool path."""

    steps: list[ToolStep] = field(default_factory=list)
    mode: StepMatchMode = StepMatchMode.SUBSEQUENCE
    allow_unexpected: bool = True
    forbid: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExpectedTrajectory":
        return cls(
            steps=[ToolStep.from_dict(s) for s in (data.get("steps") or [])],
            mode=StepMatchMode(str(data.get("mode", "subsequence"))),
            allow_unexpected=bool(data.get("allow_unexpected", True)),
            forbid=[str(t) for t in (data.get("forbid") or [])],
        )


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StepDiff:
    status: StepStatus
    expected: ToolStep | None = None
    actual: ActualStep | None = None
    detail: str = ""


@dataclass
class TrajectoryResult:
    diffs: list[StepDiff]
    mode: StepMatchMode

    @property
    def matched(self) -> int:
        return sum(1 for d in self.diffs if d.status is StepStatus.MATCHED)

    @property
    def missing(self) -> int:
        return sum(1 for d in self.diffs if d.status is StepStatus.MISSING)

    @property
    def unexpected(self) -> int:
        return sum(1 for d in self.diffs if d.status is StepStatus.UNEXPECTED)

    @property
    def wrong_args(self) -> int:
        return sum(1 for d in self.diffs if d.status is StepStatus.WRONG_ARGS)

    @property
    def out_of_order(self) -> int:
        return sum(1 for d in self.diffs if d.status is StepStatus.OUT_OF_ORDER)

    @property
    def forbidden(self) -> int:
        return sum(1 for d in self.diffs if d.status is StepStatus.FORBIDDEN)

    @property
    def passed(self) -> bool:
        """Pass iff every required expectation is satisfied and nothing illegal happened."""
        bad = {
            StepStatus.MISSING,
            StepStatus.WRONG_ARGS,
            StepStatus.OUT_OF_ORDER,
            StepStatus.FORBIDDEN,
        }
        if any(d.status in bad for d in self.diffs):
            return False
        return self.unexpected == 0  # unexpected diffs are only emitted when disallowed

    @property
    def score(self) -> float:
        """Score in [0,1]: fraction of required steps matched, penalised for faults.

        The denominator is the required-step accounting (matched + missing +
        wrong-args + out-of-order); forbidden and disallowed-unexpected calls
        each apply a flat penalty on top.
        """
        req_total = self.matched + self.missing + self.wrong_args + self.out_of_order
        base = (self.matched / req_total) if req_total else 1.0
        faults = self.forbidden + self.unexpected
        penalty = min(1.0, 0.25 * faults)
        return max(0.0, min(1.0, base - penalty))


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def extract_trajectory(items: Iterable[RunItem]) -> list[ActualStep]:
    """Pull the ordered tool-call trajectory out of a run's items.

    Each :class:`~brain.kernel.items.ToolCallItem` becomes an
    :class:`ActualStep`; success is read from the paired
    :class:`~brain.kernel.items.ToolOutputItem` (by ``call_id`` when present,
    else positionally by tool name).
    """
    items = list(items)
    outputs = list(filter_items(items, kind="tool_output"))
    by_call_id = {o.call_id: o for o in outputs if getattr(o, "call_id", None)}
    used_positional: set[int] = set()

    steps: list[ActualStep] = []
    for call in filter_items(items, kind="tool_call"):
        success = True
        out = by_call_id.get(getattr(call, "call_id", None))
        if out is None:
            # positional fall-back: first unused output with the same tool name
            for idx, candidate in enumerate(outputs):
                if idx in used_positional:
                    continue
                if candidate.tool_name == call.tool_name and not getattr(
                    candidate, "call_id", None
                ):
                    out = candidate
                    used_positional.add(idx)
                    break
        if out is not None:
            success = bool(getattr(out, "success", True))
        steps.append(
            ActualStep(
                tool_name=call.tool_name,
                arguments=dict(call.arguments or {}),
                success=success,
                call_id=getattr(call, "call_id", None),
            )
        )
    return steps


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def evaluate_trajectory(
    expected: ExpectedTrajectory,
    actual: list[ActualStep],
) -> TrajectoryResult:
    """Compare an *actual* trajectory against the *expected* one."""
    diffs: list[StepDiff] = []

    # Forbidden tools first — an illegal call fails regardless of structure.
    forbid = set(expected.forbid)
    for step in actual:
        if step.tool_name in forbid:
            diffs.append(
                StepDiff(StepStatus.FORBIDDEN, actual=step, detail=f"{step.tool_name} is forbidden")
            )

    if expected.mode is StepMatchMode.UNORDERED:
        diffs.extend(_eval_unordered(expected, actual))
    elif expected.mode is StepMatchMode.STRICT:
        diffs.extend(_eval_strict(expected, actual))
    else:
        diffs.extend(_eval_subsequence(expected, actual))

    return TrajectoryResult(diffs=diffs, mode=expected.mode)


def _wrong_args_or_missing(step: ToolStep, candidate: ActualStep | None) -> StepDiff:
    """Classify a non-match: WRONG_ARGS if the tool was right, else MISSING/optional."""
    if candidate is not None and step.matches_tool_only(candidate):
        return StepDiff(
            StepStatus.WRONG_ARGS,
            expected=step,
            actual=candidate,
            detail=f"{step.label} args/success mismatch",
        )
    if step.optional:
        return StepDiff(StepStatus.MATCHED, expected=step, detail=f"{step.label} optional, skipped")
    return StepDiff(StepStatus.MISSING, expected=step, detail=f"{step.label} never called")


def _eval_strict(expected: ExpectedTrajectory, actual: list[ActualStep]) -> list[StepDiff]:
    diffs: list[StepDiff] = []
    steps = expected.steps
    n = max(len(steps), len(actual))
    for i in range(n):
        step = steps[i] if i < len(steps) else None
        act = actual[i] if i < len(actual) else None
        if step is None:
            diffs.append(
                StepDiff(
                    StepStatus.UNEXPECTED,
                    actual=act,
                    detail=f"extra call {act.tool_name if act else ''}",
                )
            )
        elif act is None:
            diffs.append(_wrong_args_or_missing(step, None))
        elif step.matches(act):
            diffs.append(StepDiff(StepStatus.MATCHED, expected=step, actual=act))
        elif step.matches_tool_only(act):
            diffs.append(
                StepDiff(
                    StepStatus.WRONG_ARGS,
                    expected=step,
                    actual=act,
                    detail=f"{step.label} args/success mismatch",
                )
            )
        else:
            # right step elsewhere? then this is an ordering problem.
            diffs.append(
                StepDiff(
                    StepStatus.OUT_OF_ORDER,
                    expected=step,
                    actual=act,
                    detail=f"expected {step.label}, saw {act.tool_name}",
                )
            )
    return diffs


def _eval_subsequence(expected: ExpectedTrajectory, actual: list[ActualStep]) -> list[StepDiff]:
    diffs: list[StepDiff] = []
    ai = 0
    consumed: set[int] = set()
    for step in expected.steps:
        found = -1
        for j in range(ai, len(actual)):
            if step.matches(actual[j]):
                found = j
                break
        if found >= 0:
            diffs.append(StepDiff(StepStatus.MATCHED, expected=step, actual=actual[found]))
            consumed.add(found)
            ai = found + 1
        else:
            # look ahead for a tool-name match to distinguish wrong-args from missing
            cand = next(
                (actual[j] for j in range(ai, len(actual)) if step.matches_tool_only(actual[j])),
                None,
            )
            diffs.append(_wrong_args_or_missing(step, cand))
    if not expected.allow_unexpected:
        for idx, act in enumerate(actual):
            if idx not in consumed:
                diffs.append(
                    StepDiff(
                        StepStatus.UNEXPECTED, actual=act, detail=f"unexpected call {act.tool_name}"
                    )
                )
    return diffs


def _eval_unordered(expected: ExpectedTrajectory, actual: list[ActualStep]) -> list[StepDiff]:
    diffs: list[StepDiff] = []
    consumed: set[int] = set()
    for step in expected.steps:
        found = -1
        for j, act in enumerate(actual):
            if j in consumed:
                continue
            if step.matches(act):
                found = j
                break
        if found >= 0:
            diffs.append(StepDiff(StepStatus.MATCHED, expected=step, actual=actual[found]))
            consumed.add(found)
        else:
            cand = next(
                (
                    actual[j]
                    for j in range(len(actual))
                    if j not in consumed and step.matches_tool_only(actual[j])
                ),
                None,
            )
            diffs.append(_wrong_args_or_missing(step, cand))
    if not expected.allow_unexpected:
        for idx, act in enumerate(actual):
            if idx not in consumed:
                diffs.append(
                    StepDiff(
                        StepStatus.UNEXPECTED, actual=act, detail=f"unexpected call {act.tool_name}"
                    )
                )
    return diffs


def evaluate_run(expected: ExpectedTrajectory, result: Any) -> TrajectoryResult:
    """Convenience: evaluate against a RunResult (or anything with ``.items``)."""
    items = getattr(result, "items", result)
    return evaluate_trajectory(expected, extract_trajectory(items))
