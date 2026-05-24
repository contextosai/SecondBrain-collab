"""Tests for brain.kernel.model_router."""

from __future__ import annotations

import math

import pytest

from brain.kernel.model_router import (
    ModelRoute,
    ModelRouter,
    NoRouteFoundError,
    RoutingContext,
)


# ---------------------------------------------------------------------------
# Selection basics
# ---------------------------------------------------------------------------


class TestSelectionBasics:
    def test_no_routes_no_default_raises(self):
        router = ModelRouter()
        with pytest.raises(NoRouteFoundError):
            router.select(RoutingContext())

    def test_default_returned_when_no_match(self):
        default = ModelRoute(name="fallback", model="cheap-1")
        router = ModelRouter(default_route=default)
        result = router.select(RoutingContext())
        assert result.name == "fallback"
        assert result.model == "cheap-1"

    def test_default_priority_is_neg_inf(self):
        # The default's priority is clamped to -inf so any explicit
        # zero-priority route still beats it.
        default = ModelRoute(name="fb", model="cheap", priority=999.0)
        router = ModelRouter(default_route=default)
        assert router.default is not None
        assert router.default.priority == -math.inf

    def test_matching_route_beats_default(self):
        router = ModelRouter(default_route=ModelRoute(name="def", model="def-model"))
        router.add_route(ModelRoute(name="r1", model="m1", predicate=lambda c: True, priority=0))
        result = router.select(RoutingContext())
        assert result.model == "m1"


# ---------------------------------------------------------------------------
# Priority ordering
# ---------------------------------------------------------------------------


class TestPriority:
    def test_higher_priority_wins(self):
        router = ModelRouter()
        router.add_route(ModelRoute(name="low", model="m-low", priority=1))
        router.add_route(ModelRoute(name="high", model="m-high", priority=10))
        # Both predicates default to True.
        assert router.select(RoutingContext()).name == "high"

    def test_ties_resolved_by_registration_order_last_wins(self):
        router = ModelRouter()
        router.add_route(ModelRoute(name="first", model="m1"))
        router.add_route(ModelRoute(name="second", model="m2"))
        assert router.select(RoutingContext()).name == "second"

    def test_predicate_filters_out_higher_priority(self):
        router = ModelRouter(default_route=ModelRoute(name="d", model="d"))
        router.add_route(
            ModelRoute(
                name="hi",
                model="hi-model",
                predicate=lambda c: c.has_image,
                priority=100,
            )
        )
        router.add_route(ModelRoute(name="lo", model="lo-model", priority=1))
        # No image -> 'hi' predicate False -> 'lo' wins.
        assert router.select(RoutingContext()).name == "lo"
        # With image -> 'hi' wins.
        assert router.select(RoutingContext(has_image=True)).name == "hi"


# ---------------------------------------------------------------------------
# Real-world predicate scenarios
# ---------------------------------------------------------------------------


class TestPredicateScenarios:
    def _router(self) -> ModelRouter:
        router = ModelRouter(default_route=ModelRoute(name="default", model="sonnet"))
        router.add_route(
            ModelRoute(
                name="vision",
                model="claude-opus-4-7-vision",
                predicate=lambda c: c.has_image,
                priority=50,
            )
        )
        router.add_route(
            ModelRoute(
                name="cheap_short",
                model="haiku",
                predicate=lambda c: c.input_chars < 200 and c.budget_tier != "premium",
                priority=10,
            )
        )
        router.add_route(
            ModelRoute(
                name="reasoning",
                model="claude-opus-4-7",
                predicate=lambda c: c.requires_reasoning,
                priority=40,
            )
        )
        router.add_route(
            ModelRoute(
                name="long_context",
                model="claude-opus-4-7-1m",
                predicate=lambda c: c.input_chars > 100_000,
                priority=60,
            )
        )
        return router

    def test_short_prompt_goes_cheap(self):
        r = self._router()
        sel = r.select(RoutingContext(input_chars=50))
        assert sel.name == "cheap_short"

    def test_long_prompt_skips_cheap(self):
        r = self._router()
        sel = r.select(RoutingContext(input_chars=5_000))
        assert sel.name == "default"

    def test_image_picks_vision(self):
        r = self._router()
        sel = r.select(RoutingContext(input_chars=50, has_image=True))
        assert sel.name == "vision"

    def test_reasoning_picks_opus(self):
        r = self._router()
        sel = r.select(RoutingContext(input_chars=5_000, requires_reasoning=True))
        assert sel.name == "reasoning"

    def test_long_context_beats_reasoning(self):
        r = self._router()
        sel = r.select(RoutingContext(input_chars=500_000, requires_reasoning=True))
        # long_context priority (60) > reasoning priority (40).
        assert sel.name == "long_context"

    def test_premium_tier_skips_cheap(self):
        r = self._router()
        sel = r.select(RoutingContext(input_chars=50, budget_tier="premium"))
        assert sel.name == "default"

    def test_task_type_routing(self):
        r = ModelRouter(default_route=ModelRoute(name="d", model="d"))
        r.add_route(
            ModelRoute(
                name="meeting",
                model="meeting-model",
                predicate=lambda c: c.task_type == "meeting_summary",
                priority=10,
            )
        )
        assert r.select(RoutingContext(task_type="meeting_summary")).name == "meeting"
        assert r.select(RoutingContext(task_type="other")).name == "d"

    def test_custom_signals(self):
        r = ModelRouter(default_route=ModelRoute(name="d", model="d"))
        r.add_route(
            ModelRoute(
                name="locale-jp",
                model="jp-model",
                predicate=lambda c: c.custom_signals.get("region") == "jp",
                priority=10,
            )
        )
        ctx = RoutingContext(custom_signals={"region": "jp"})
        assert r.select(ctx).name == "locale-jp"


# ---------------------------------------------------------------------------
# Mutation
# ---------------------------------------------------------------------------


class TestMutation:
    def test_remove_route(self):
        router = ModelRouter(default_route=ModelRoute(name="d", model="d"))
        router.add_route(ModelRoute(name="r1", model="m1"))
        assert router.select(RoutingContext()).name == "r1"
        assert router.remove_route("r1") is True
        assert router.select(RoutingContext()).name == "d"

    def test_remove_unknown_route_returns_false(self):
        router = ModelRouter()
        assert router.remove_route("nope") is False

    def test_clear(self):
        router = ModelRouter(default_route=ModelRoute(name="d", model="d"))
        router.add_route(ModelRoute(name="r1", model="m1"))
        router.add_route(ModelRoute(name="r2", model="m2"))
        router.clear()
        # Default still applies; explicit routes gone.
        assert router.select(RoutingContext()).name == "d"

    def test_routes_returns_snapshot(self):
        router = ModelRouter()
        router.add_route(ModelRoute(name="r1", model="m1"))
        snap = router.routes()
        snap.append(ModelRoute(name="x", model="x"))
        # Original router unaffected.
        assert [r.name for r in router.routes()] == ["r1"]


# ---------------------------------------------------------------------------
# Safety
# ---------------------------------------------------------------------------


class TestSafety:
    def test_buggy_predicate_is_skipped(self):
        router = ModelRouter(default_route=ModelRoute(name="d", model="d"))

        def bad(_ctx):
            raise RuntimeError("nope")

        router.add_route(ModelRoute(name="buggy", model="x", predicate=bad, priority=100))
        router.add_route(ModelRoute(name="good", model="g", priority=10))
        # Buggy route silently dropped from consideration; good route wins.
        assert router.select(RoutingContext()).name == "good"

    def test_provider_override_preserved(self):
        router = ModelRouter()
        router.add_route(ModelRoute(name="r1", model="m1", provider="anthropic"))
        sel = router.select(RoutingContext())
        assert sel.provider == "anthropic"

    def test_metadata_preserved(self):
        router = ModelRouter()
        router.add_route(
            ModelRoute(
                name="r1",
                model="m1",
                metadata={"reason": "code-review default"},
            )
        )
        sel = router.select(RoutingContext())
        assert sel.metadata == {"reason": "code-review default"}

    def test_routing_context_defaults_when_omitted(self):
        router = ModelRouter(default_route=ModelRoute(name="d", model="d"))
        # No context arg should still work — uses a fresh empty one.
        sel = router.select()
        assert sel.name == "d"
