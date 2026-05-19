"""Kernel-level knowledge aggregation — symmetric to compaction.

Compaction *removes* events to respect a budget. Aggregation *creates* durable
knowledge from events so that future runs start with continuity.

Two layers, mirroring the compaction module:

- **Trigger** — :class:`AggregateTrigger` is a deterministic schedule
  (every-N-messages, on-end). Fires the aggregator.
- **Strategy** — :class:`AggregateStrategy` is a pluggable extract-and-write
  step. Reads events, optionally calls an LLM-backed :class:`Summarizer`
  (reused from :mod:`brain.kernel.compaction`), writes to a
  :class:`KnowledgeSink`.

The aggregator emits :class:`brain.kernel.events.AggregationCompleted` so REPLs
and dashboards observe knowledge writes uniformly.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .compaction import Summarizer
from .events import AggregationCompleted, EventBus
from .policies import ChatMessage

__all__ = [
    "AggregateOutcome",
    "AggregateStrategy",
    "AggregateTrigger",
    "Aggregator",
    "ConversationSummaryAggregate",
    "InMemoryKnowledgeSink",
    "KnowledgeSink",
    "WorkingMemoryAggregate",
]


# ---------------------------------------------------------------------------
# Sink
# ---------------------------------------------------------------------------


@runtime_checkable
class KnowledgeSink(Protocol):
    """A keyed write target for aggregated knowledge.

    Implementations may persist to a vault, a SQLite memory table, a remote
    KV store, or anything else. The kernel never inspects the storage.
    """

    def read(self, key: str) -> str: ...

    def write(self, key: str, content: str, *, metadata: dict[str, Any] | None = None) -> None: ...

    def list(self, prefix: str = "") -> list[str]: ...


class InMemoryKnowledgeSink:
    """Dict-backed sink for tests and lightweight in-process use."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self._meta: dict[str, dict[str, Any]] = {}

    def read(self, key: str) -> str:
        return self._store.get(key, "")

    def write(self, key: str, content: str, *, metadata: dict[str, Any] | None = None) -> None:
        self._store[key] = content
        if metadata is not None:
            self._meta[key] = dict(metadata)

    def list(self, prefix: str = "") -> list[str]:
        return sorted(k for k in self._store if k.startswith(prefix))

    def metadata(self, key: str) -> dict[str, Any]:
        return dict(self._meta.get(key, {}))


# ---------------------------------------------------------------------------
# Trigger
# ---------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class AggregateTrigger:
    """Deterministic conditions that fire aggregation.

    Any non-zero condition fires the aggregator. ``on_end`` is opt-in because
    end-of-conversation aggregation is typically the most expensive (one LLM
    call per strategy).
    """

    every_n_messages: int = 0
    on_end: bool = False

    def evaluate(
        self,
        messages: list[ChatMessage],
        *,
        ended: bool = False,
    ) -> tuple[bool, str]:
        """Return ``(should_aggregate, reason)``."""
        if ended and self.on_end:
            return True, "on_end"
        if (
            self.every_n_messages > 0
            and len(messages) > 0
            and len(messages) % self.every_n_messages == 0
        ):
            return True, "every_n_messages"
        return False, ""


# ---------------------------------------------------------------------------
# Strategy contract
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class AggregateOutcome:
    """Outcome of running a single aggregation strategy."""

    strategy: str
    written_keys: list[str] = field(default_factory=list)
    summary_text: str = ""
    skipped: bool = False
    notes: list[str] = field(default_factory=list)


@runtime_checkable
class AggregateStrategy(Protocol):
    """A pluggable aggregation strategy.

    Strategies read events, optionally invoke a summariser, and write to a
    :class:`KnowledgeSink`. Failures must raise — the orchestrator catches
    and records degradation.
    """

    name: str

    def aggregate(
        self,
        messages: list[ChatMessage],
        sink: KnowledgeSink,
    ) -> AggregateOutcome: ...


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------


def _ts_key(prefix: str) -> str:
    """Stable monotonically-increasing key using ``time.time_ns``."""
    return f"{prefix}{time.time_ns()}"


class ConversationSummaryAggregate:
    """Write a per-conversation summary to ``conversations/<ts>.md``.

    The key prefix is configurable. The default puts files alongside vault
    conventions (``memory/conversations/``).
    """

    name = "conversation_summary"

    def __init__(
        self,
        *,
        summarizer: Summarizer,
        key_prefix: str = "memory/conversations/",
        key_suffix: str = ".md",
    ) -> None:
        self._summarizer = summarizer
        self._prefix = key_prefix
        self._suffix = key_suffix

    def aggregate(
        self,
        messages: list[ChatMessage],
        sink: KnowledgeSink,
    ) -> AggregateOutcome:
        if not messages:
            return AggregateOutcome(strategy=self.name, skipped=True, notes=["empty_messages"])

        summary = (self._summarizer.summarize(messages) or "").strip()
        if not summary:
            return AggregateOutcome(strategy=self.name, skipped=True, notes=["empty_summary"])

        key = f"{_ts_key(self._prefix)}{self._suffix}"
        sink.write(
            key,
            summary,
            metadata={"strategy": self.name, "message_count": len(messages)},
        )
        return AggregateOutcome(
            strategy=self.name,
            written_keys=[key],
            summary_text=summary,
        )


_DEFAULT_WORKING_MEMORY_KEY = "memory/working.md"


class WorkingMemoryAggregate:
    """Merge new events into an evolving working-memory document.

    Reads the existing working-memory text from ``sink`` (or empty), passes
    ``(existing + new events)`` to a :class:`Summarizer`, writes the merged
    result back to the same key. Mirrors the journaling pattern: preserve
    facts still relevant, drop outdated content.

    Pass a custom :class:`Summarizer` whose prompt produces whatever shape
    you want (procedural memory, reflections, task state) — the strategy
    itself is shape-agnostic.
    """

    name = "working_memory"

    def __init__(
        self,
        *,
        summarizer: Summarizer,
        key: str = _DEFAULT_WORKING_MEMORY_KEY,
    ) -> None:
        self._summarizer = summarizer
        self._key = key

    def aggregate(
        self,
        messages: list[ChatMessage],
        sink: KnowledgeSink,
    ) -> AggregateOutcome:
        if not messages:
            return AggregateOutcome(strategy=self.name, skipped=True, notes=["empty_messages"])

        existing = (sink.read(self._key) or "").strip()
        existing_block = existing or "(empty)"
        framing: ChatMessage = {
            "role": "system",
            "content": (
                "Update the agent's working memory using the events below. "
                "Preserve relevant existing facts, drop outdated ones, stay concise.\n"
                f"## Current Working Memory\n{existing_block}\n## New Events"
            ),
        }
        merged = (self._summarizer.summarize([framing, *messages]) or "").strip()
        if not merged:
            return AggregateOutcome(
                strategy=self.name,
                skipped=True,
                notes=["empty_summary"],
            )

        sink.write(
            self._key,
            merged,
            metadata={"strategy": self.name, "previous_chars": len(existing)},
        )
        return AggregateOutcome(
            strategy=self.name,
            written_keys=[self._key],
            summary_text=merged,
        )


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


class Aggregator:
    """Pairs a :class:`AggregateTrigger` with one or more strategies.

    Call :meth:`maybe_aggregate` once per message append (or once at the end
    of a conversation, with ``ended=True``). When the trigger fires, every
    configured strategy runs against the sink and an
    :class:`AggregationCompleted` event is emitted for each.

    Strategy failures are caught and recorded in the returned outcome's
    ``notes``; one strategy's failure does not block the others.
    """

    def __init__(
        self,
        *,
        trigger: AggregateTrigger,
        strategies: list[AggregateStrategy],
        sink: KnowledgeSink,
        event_bus: EventBus | None = None,
    ) -> None:
        if not strategies:
            raise ValueError("Aggregator requires at least one strategy")
        self._trigger = trigger
        self._strategies = list(strategies)
        self._sink = sink
        self._bus = event_bus

    @property
    def trigger(self) -> AggregateTrigger:
        return self._trigger

    @property
    def strategies(self) -> tuple[AggregateStrategy, ...]:
        return tuple(self._strategies)

    @property
    def sink(self) -> KnowledgeSink:
        return self._sink

    def maybe_aggregate(
        self,
        messages: list[ChatMessage],
        *,
        ended: bool = False,
        run_id: str = "",
    ) -> list[AggregateOutcome]:
        """Run all strategies if the trigger fires; otherwise return ``[]``."""
        should, reason = self._trigger.evaluate(messages, ended=ended)
        if not should:
            return []

        outcomes: list[AggregateOutcome] = []
        for strategy in self._strategies:
            try:
                outcome = strategy.aggregate(messages, self._sink)
            except Exception as exc:  # noqa: BLE001 — isolate each strategy  # silent-ok: fail-soft, surface via metric/log elsewhere
                name = str(getattr(strategy, "name", strategy.__class__.__name__))
                outcomes.append(
                    AggregateOutcome(
                        strategy=name,
                        skipped=True,
                        notes=[f"failed: {type(exc).__name__}: {exc}"],
                    )
                )
                continue
            outcomes.append(outcome)
            if self._bus is not None:
                self._bus.emit(
                    AggregationCompleted(
                        run_id=run_id,
                        strategy=outcome.strategy,
                        written_keys=len(outcome.written_keys),
                        summary_chars=len(outcome.summary_text or ""),
                        reason=reason,
                    )
                )
        return outcomes
