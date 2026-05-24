"""Rule-based selection of a model + provider for a given request.

The kernel's provider dispatch
(:mod:`brain.kernel.providers.build_model_call_fn`) is good at
*executing* a model call once you've decided which model to use; it
isn't opinionated about *which* model that should be. In practice
agent runtimes want to make that decision based on the shape of the
request:

* **Cheap model for short prompts.** Don't waste opus tokens
  paraphrasing a one-line lookup.
* **Vision-capable model when images are present.** Vendors silently
  reject images on text-only endpoints.
* **Long-context model for big inputs.** Avoid mid-flight 413s.
* **Reasoning-tier model for explicit task types.** Code review and
  multi-step planning benefit from the upgrade; meeting summaries
  don't.
* **Configurable budget tier.** A nightly cron and an interactive
  chat session can share infra without sharing token bills.

:class:`ModelRouter` is a small ordered rule engine that captures
those decisions. Routes are plain :class:`ModelRoute` records — name,
target model + optional provider, a boolean predicate, and a
priority. ``select()`` returns the highest-priority route whose
predicate returns True for the given :class:`RoutingContext`. A
default-fallback route at priority ``-inf`` is always available so
``select()`` never returns ``None``.

Rule predicates are plain Python — there is no DSL on top. That
keeps the wiring debuggable (you read the code, not a config schema)
and lets callers reuse their own signal helpers without bringing in
new dependencies.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

__all__ = [
    "ModelRoute",
    "ModelRouter",
    "NoRouteFoundError",
    "RoutingContext",
]


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class RoutingContext:
    """Facts the router uses to decide which model to call.

    Most fields are optional — callers should populate what they know
    and leave the rest as defaults. Custom signals beyond the
    standard set can be passed through :attr:`custom_signals`.
    """

    task_type: str = ""
    """Free-form label, e.g. 'chat', 'code_review', 'meeting_summary'."""

    input_chars: int = 0
    """Rough char count of the prompt (cheap to estimate, no
    tokenization required)."""

    has_image: bool = False
    has_tools: bool = False
    has_audio: bool = False
    requires_reasoning: bool = False
    budget_tier: str = "default"
    """'cheap', 'default', 'premium', etc. Caller-defined."""

    locale: str = ""
    custom_signals: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


PredicateFn = Callable[[RoutingContext], bool]


@dataclass(slots=True, frozen=True)
class ModelRoute:
    """One routing rule."""

    name: str
    """Stable identifier — useful in logs / telemetry."""

    model: str
    """Model id to use when the route is selected."""

    predicate: PredicateFn = field(default=lambda _ctx: True)
    """Returns True iff this route should fire for the context."""

    provider: str | None = None
    """Optional provider override (e.g. switch from default
    anthropic to openai-responses for this task)."""

    priority: float = 0.0
    """Higher values win on ties."""

    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class NoRouteFoundError(RuntimeError):
    """Raised when :meth:`ModelRouter.select` finds no matching route
    and no default was provided."""


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------


class ModelRouter:
    """Ordered, priority-driven model selector.

    Construct, call :meth:`add_route` for each rule, then call
    :meth:`select` per request. Routes added later with equal
    priority win against those added earlier (so adapter overrides
    can win against built-in defaults by being registered later).

    Args:
        default_route: A :class:`ModelRoute` returned by
            :meth:`select` when no other route matches. Without one,
            :meth:`select` raises :class:`NoRouteFoundError` on a
            non-match. The default's :attr:`priority` is forced to
            negative infinity so an explicit zero-priority rule
            always beats it.
    """

    def __init__(self, *, default_route: ModelRoute | None = None) -> None:
        self._routes: list[ModelRoute] = []
        self._lock = threading.Lock()
        self._default = (
            None if default_route is None else _replace_priority(default_route, -math.inf)
        )

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def add_route(self, route: ModelRoute) -> None:
        """Register a new route. Later registrations beat ties."""

        with self._lock:
            self._routes.append(route)

    def remove_route(self, name: str) -> bool:
        """Drop the named route; returns True if it existed."""

        with self._lock:
            before = len(self._routes)
            self._routes = [r for r in self._routes if r.name != name]
            return len(self._routes) != before

    def clear(self) -> None:
        """Drop every non-default route."""

        with self._lock:
            self._routes.clear()

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------

    def routes(self) -> list[ModelRoute]:
        with self._lock:
            return list(self._routes)

    @property
    def default(self) -> ModelRoute | None:
        return self._default

    # ------------------------------------------------------------------
    # Selection
    # ------------------------------------------------------------------

    def select(self, context: RoutingContext | None = None) -> ModelRoute:
        """Return the best :class:`ModelRoute` for *context*.

        Strategy: walk all registered routes, keep the one with the
        highest priority whose predicate returns True. Ties broken
        by registration order (later wins — matches Python's stable
        sort + the explicit choice to enumerate later routes last).
        Predicate exceptions are treated as a non-match (and never
        leak out of :meth:`select`).
        """

        ctx = context or RoutingContext()
        with self._lock:
            best: ModelRoute | None = None
            for route in self._routes:
                try:
                    if not route.predicate(ctx):
                        continue
                except Exception:  # noqa: BLE001  # silent-ok: a buggy
                    # predicate must never block other routes.
                    continue
                if best is None or route.priority >= best.priority:
                    best = route
            if best is not None:
                return best

        if self._default is not None:
            return self._default
        raise NoRouteFoundError(
            f"no route matched and no default supplied (routes={[r.name for r in self._routes]!r})"
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _replace_priority(route: ModelRoute, priority: float) -> ModelRoute:
    """Return a copy of *route* with a different priority (frozen dataclass)."""

    return ModelRoute(
        name=route.name,
        model=route.model,
        predicate=route.predicate,
        provider=route.provider,
        priority=priority,
        metadata=dict(route.metadata),
    )
