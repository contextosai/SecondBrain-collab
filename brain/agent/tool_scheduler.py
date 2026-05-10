"""ToolScheduler — safe wave partitioning for parallel tool execution.

The original harness placed both ``READ_ONLY`` **and** ``LOCAL_WRITE`` tools
into the parallel wave.  Parallel LOCAL_WRITE is unsafe: two tools that both
write to the vault, the event log, or the database can interleave and corrupt
state.

New invariants:
  - ``READ_ONLY`` tools with **non-overlapping resource keys** → parallel wave
  - ``READ_ONLY`` tools with **overlapping resource keys** → sequential wave
  - ``LOCAL_WRITE`` tools → **always sequential**  ← fixed bug
  - ``NETWORK`` / ``DESTRUCTIVE`` tools → always sequential

Resource keys are declared via ``ToolSpec.metadata["resource_keys"]`` as a
list of strings (e.g. ``["vault", "sqlite:events"]``).  When not declared,
the tool name itself is the resource key (conservative: two invocations of
the same tool cannot run concurrently).

Usage::

    scheduler = ToolScheduler()
    waves = scheduler.schedule(tool_calls, tool_registry)
    for wave in waves:
        if wave.parallel:
            run_concurrently(wave.calls)
        else:
            for call in wave.calls:
                run_sequentially(call)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from brain.providers.base import ToolCall

logger = logging.getLogger(__name__)

# Safety classes that are safe to read in parallel (if resource keys don't overlap)
_PARALLEL_SAFE_CLASSES = frozenset({"READ_ONLY", "read_only"})

# Safety classes that must always run sequentially
_SEQUENTIAL_CLASSES = frozenset(
    {"LOCAL_WRITE", "local_write", "NETWORK", "network", "DESTRUCTIVE", "destructive"}
)


@dataclass
class ToolWave:
    """One execution wave: a batch of calls that share the same concurrency policy."""

    calls: list[ToolCall] = field(default_factory=list)
    parallel: bool = False
    resource_keys: frozenset[str] = field(default_factory=frozenset)

    def __repr__(self) -> str:
        names = [c.name for c in self.calls]
        mode = "parallel" if self.parallel else "sequential"
        return f"ToolWave({mode}, calls={names})"


class ToolScheduler:
    """Partitions a list of ToolCalls into safe execution waves.

    A wave is either:
    - A **parallel** set of READ_ONLY calls with non-overlapping resource keys, or
    - A **sequential** single call (LOCAL_WRITE, NETWORK, DESTRUCTIVE, or
      READ_ONLY with overlapping resource keys).

    The scheduler guarantees that no two writes to the same resource are ever
    in the same parallel wave.
    """

    def schedule(
        self,
        calls: list[ToolCall],
        tool_registry: Any,
        *,
        parallel_enabled: bool = True,
    ) -> list[ToolWave]:
        """Partition *calls* into ordered ``ToolWave`` objects.

        Args:
            calls: Tool calls from a single LLM generation step.
            tool_registry: AgentToolRegistry or similar; used to look up specs.
            parallel_enabled: Global kill-switch; if False, every wave is sequential.

        Returns:
            Ordered list of waves.  All calls in a parallel wave are safe
            to dispatch concurrently; sequential waves contain exactly one call.
        """
        if not calls:
            return []
        if not parallel_enabled or len(calls) == 1:
            return [ToolWave(calls=list(calls), parallel=False)]

        waves: list[ToolWave] = []
        parallel_candidates: list[ToolCall] = []
        used_resources: set[str] = set()

        for call in calls:
            safety = _get_safety_class(call.name, tool_registry)
            res_keys = _get_resource_keys(call.name, tool_registry)

            if safety not in _PARALLEL_SAFE_CLASSES:
                # Flush any accumulated parallel candidates first
                if parallel_candidates:
                    waves.extend(_flush_parallel(parallel_candidates))
                    parallel_candidates = []
                    used_resources = set()
                # Sequential (single-call wave)
                waves.append(ToolWave(calls=[call], parallel=False))
                continue

            # READ_ONLY — check resource overlap
            if res_keys & used_resources:
                # Overlaps with existing parallel batch → flush and start fresh
                waves.extend(_flush_parallel(parallel_candidates))
                parallel_candidates = [call]
                used_resources = set(res_keys)
            else:
                parallel_candidates.append(call)
                used_resources |= res_keys

        # Flush remaining parallel candidates
        if parallel_candidates:
            waves.extend(_flush_parallel(parallel_candidates))

        return waves


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _flush_parallel(calls: list[ToolCall]) -> list[ToolWave]:
    """Convert a batch of parallel-safe calls into waves.

    If there's only one call, it runs sequentially (no overhead).
    If there are multiple, they run as a single parallel wave.
    """
    if not calls:
        return []
    if len(calls) == 1:
        return [ToolWave(calls=calls, parallel=False)]
    rkeys: frozenset[str] = frozenset(c.name for c in calls)  # conservative
    return [ToolWave(calls=calls, parallel=True, resource_keys=rkeys)]


def _get_safety_class(tool_name: str, registry: Any) -> str:
    """Look up the safety class string for *tool_name* in *registry*."""
    # AgentToolRegistry exposes _get_tool_safety_class
    fn = getattr(registry, "_get_tool_safety_class", None)
    if callable(fn):
        return str(fn(tool_name) or "READ_ONLY")

    # Fallback: look for a .tools dict with ToolSpec objects
    tools_dict = getattr(registry, "tools", None)
    if isinstance(tools_dict, dict):
        spec = tools_dict.get(tool_name)
        if spec is not None:
            sc = getattr(spec, "safety_class", None)
            if sc is not None:
                return str(getattr(sc, "value", sc))

    return "READ_ONLY"


def _get_resource_keys(tool_name: str, registry: Any) -> frozenset[str]:
    """Return the resource keys declared by *tool_name*, or {tool_name}."""
    tools_dict = getattr(registry, "tools", None)
    if isinstance(tools_dict, dict):
        spec = tools_dict.get(tool_name)
        if spec is not None:
            metadata = getattr(spec, "metadata", None)
            if isinstance(metadata, dict):
                keys = metadata.get("resource_keys")
                if isinstance(keys, (list, tuple, set, frozenset)):
                    return frozenset(str(k) for k in keys)
    return frozenset({tool_name})
