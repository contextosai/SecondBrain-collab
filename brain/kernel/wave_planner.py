"""Group tool calls into parallel-execution waves.

When the model emits several tool calls in one reply, some are
independent (search "x" and search "y") and some have data
dependencies (search for a doc, *then* summarise the result). Naive
serial execution leaves latency on the table; naive parallel
execution races on dependent calls.

This module computes a wave assignment: each wave is a set of tool
calls that can run concurrently because none depends on another in
the same wave. The runner runs wave 0 in parallel, awaits all of it,
then runs wave 1 in parallel, and so on.

Two ways to declare dependencies:

* **Explicit** — attach a ``depends_on`` list of upstream ``call_id``s
  to a call via :class:`PlannedCall` directly. Cycles raise
  :class:`WavePlanError`.
* **Inferred** — pass a :class:`PlannerHints` with a list of
  ``(consumer_tool, produced_arg, producer_tool)`` triples and the
  planner will mark a call as depending on any earlier call that
  produces a value it consumes.

The planner is pure (no side effects, no IO) so it's trivially
testable. The runner wires it together with
:func:`brain.kernel.parallel_tools.parallel_invoke_tools`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "PlannedCall",
    "PlannerHints",
    "WavePlan",
    "WavePlanError",
    "plan_waves",
]


class WavePlanError(ValueError):
    """Raised on cycles or invalid ``depends_on`` references."""


@dataclass
class PlannedCall:
    """A tool invocation tagged with its (possibly empty) dependencies."""

    call_id: str
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    depends_on: list[str] = field(default_factory=list)


@dataclass
class PlannerHints:
    """Optional inference hints for the planner.

    Each ``(consumer_tool, arg_name, producer_tool)`` triple says
    "when *consumer_tool* receives ``arg_name`` it likely came from a
    call to *producer_tool*". The planner uses this to insert
    dependencies automatically — any earlier call whose ``tool_name``
    matches *producer_tool* is added to the consumer's
    ``depends_on``.
    """

    produces: list[tuple[str, str, str]] = field(default_factory=list)


@dataclass
class WavePlan:
    """The result of :func:`plan_waves` — waves of call_ids in execution order."""

    waves: list[list[str]] = field(default_factory=list)

    @property
    def num_waves(self) -> int:
        return len(self.waves)

    @property
    def total_calls(self) -> int:
        return sum(len(w) for w in self.waves)

    def wave_for(self, call_id: str) -> int | None:
        for i, wave in enumerate(self.waves):
            if call_id in wave:
                return i
        return None


def plan_waves(
    calls: Sequence[PlannedCall],
    *,
    hints: PlannerHints | None = None,
) -> WavePlan:
    """Compute a wave assignment for *calls* honouring dependencies.

    Returns a :class:`WavePlan` whose ``waves[i]`` is a list of
    ``call_id``s safe to execute concurrently. Calls without
    dependencies land in wave 0; each subsequent wave contains calls
    whose entire dependency set has been satisfied by earlier waves.
    Raises :class:`WavePlanError` on cycles or dangling references.
    """
    if not calls:
        return WavePlan(waves=[])

    by_id: dict[str, PlannedCall] = {}
    for call in calls:
        if call.call_id in by_id:
            raise WavePlanError(f"duplicate call_id: {call.call_id!r}")
        by_id[call.call_id] = call

    # Apply inference hints to fill in implicit deps.
    if hints is not None:
        producer_index: dict[str, list[str]] = {}
        for c in calls:
            producer_index.setdefault(c.tool_name, []).append(c.call_id)
        for consumer_tool, arg_name, producer_tool in hints.produces:
            for c in calls:
                if c.tool_name != consumer_tool or arg_name not in c.arguments:
                    continue
                # Add every earlier-listed call producing this tool as a dep
                for upstream_id in producer_index.get(producer_tool, []):
                    if upstream_id == c.call_id:
                        continue
                    if (
                        _appears_before(upstream_id, c.call_id, calls)
                        and upstream_id not in c.depends_on
                    ):
                        c.depends_on.append(upstream_id)

    # Validate every dep references a real call_id.
    for c in calls:
        for dep in c.depends_on:
            if dep not in by_id:
                raise WavePlanError(f"call {c.call_id!r} depends on unknown {dep!r}")

    # Kahn-style toposort with parallel layering.
    remaining_deps = {c.call_id: set(c.depends_on) for c in calls}
    placed: set[str] = set()
    waves: list[list[str]] = []

    # Preserve input order within a wave for determinism.
    input_order = [c.call_id for c in calls]

    while len(placed) < len(calls):
        wave = [cid for cid in input_order if cid not in placed and not remaining_deps[cid]]
        if not wave:
            # Cycle: every remaining call has an outstanding dep.
            stuck = [cid for cid in input_order if cid not in placed]
            raise WavePlanError(f"dependency cycle among calls: {stuck!r}")
        waves.append(wave)
        for cid in wave:
            placed.add(cid)
        for cid in input_order:
            if cid not in placed:
                remaining_deps[cid] -= set(wave)

    return WavePlan(waves=waves)


def _appears_before(a: str, b: str, calls: Iterable[PlannedCall]) -> bool:
    """True if *a* appears before *b* in the input order."""
    seen_a = False
    for c in calls:
        if c.call_id == a:
            seen_a = True
        elif c.call_id == b:
            return seen_a
    return False
