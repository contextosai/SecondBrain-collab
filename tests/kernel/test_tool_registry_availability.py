"""Tests for ToolRegistry TTL availability cache + generation counter."""

from __future__ import annotations


from brain.kernel.contracts import SafetyClass, ToolSpec
from brain.kernel.tooling.registry import ToolRegistry


def _spec(tool_id: str = "x.tool") -> ToolSpec:
    return ToolSpec(
        tool_id=tool_id,
        name="X",
        description="",
        safety_class=SafetyClass.READ_ONLY,
        idempotent=True,
    )


# ---------------------------------------------------------------------------
# Generation counter
# ---------------------------------------------------------------------------


class TestGenerationCounter:
    def test_starts_at_zero(self):
        reg = ToolRegistry()
        assert reg.generation == 0

    def test_bumps_on_register(self):
        reg = ToolRegistry()
        reg.register(_spec("a.tool"))
        reg.register(_spec("b.tool"))
        assert reg.generation == 2

    def test_bumps_on_unregister_only_when_removed(self):
        reg = ToolRegistry()
        reg.register(_spec("a.tool"))
        gen_after_register = reg.generation
        assert reg.unregister("a.tool") is True
        assert reg.generation == gen_after_register + 1
        # Unregistering a missing tool must NOT bump.
        before = reg.generation
        assert reg.unregister("missing") is False
        assert reg.generation == before


# ---------------------------------------------------------------------------
# TTL caching
# ---------------------------------------------------------------------------


class _Counter:
    def __init__(self, result: bool = True):
        self.calls = 0
        self.result = result

    def __call__(self) -> bool:
        self.calls += 1
        return self.result


class TestAvailabilityTTLCache:
    def test_first_call_runs_check(self):
        reg = ToolRegistry()
        counter = _Counter(True)
        reg.register(_spec("a.tool"), check_fn=counter)
        assert reg.is_available("a.tool") is True
        assert counter.calls == 1

    def test_repeated_calls_within_ttl_use_cache(self):
        reg = ToolRegistry()
        counter = _Counter(True)
        reg.register(_spec("a.tool"), check_fn=counter)
        for _ in range(10):
            assert reg.is_available("a.tool") is True
        assert counter.calls == 1

    def test_use_cache_false_forces_fresh_probe(self):
        reg = ToolRegistry()
        counter = _Counter(True)
        reg.register(_spec("a.tool"), check_fn=counter)
        reg.is_available("a.tool")
        reg.is_available("a.tool", use_cache=False)
        reg.is_available("a.tool", use_cache=False)
        assert counter.calls == 3

    def test_ttl_zero_disables_caching(self):
        reg = ToolRegistry(availability_ttl_s=0)
        counter = _Counter(True)
        reg.register(_spec("a.tool"), check_fn=counter)
        reg.is_available("a.tool")
        reg.is_available("a.tool")
        assert counter.calls == 2

    def test_register_invalidates_cache_for_that_tool(self):
        reg = ToolRegistry()
        counter1 = _Counter(True)
        reg.register(_spec("a.tool"), check_fn=counter1)
        reg.is_available("a.tool")  # caches True
        # Re-register with a new check_fn that flips the result.
        counter2 = _Counter(False)
        reg.register(_spec("a.tool"), check_fn=counter2)
        # Should re-probe and now return False — not the stale cached True.
        assert reg.is_available("a.tool") is False
        assert counter2.calls == 1

    def test_unregister_invalidates_cache(self):
        reg = ToolRegistry()
        counter = _Counter(True)
        reg.register(_spec("a.tool"), check_fn=counter)
        reg.is_available("a.tool")
        reg.unregister("a.tool")
        # Re-register with a check that flips the result; cache must not hit.
        flipped = _Counter(False)
        reg.register(_spec("a.tool"), check_fn=flipped)
        assert reg.is_available("a.tool") is False

    def test_invalidate_availability_cache_specific(self):
        reg = ToolRegistry()
        counter = _Counter(True)
        reg.register(_spec("a.tool"), check_fn=counter)
        reg.is_available("a.tool")
        reg.invalidate_availability_cache("a.tool")
        reg.is_available("a.tool")
        assert counter.calls == 2

    def test_invalidate_availability_cache_all(self):
        reg = ToolRegistry()
        c1, c2 = _Counter(True), _Counter(True)
        reg.register(_spec("a.tool"), check_fn=c1)
        reg.register(_spec("b.tool"), check_fn=c2)
        reg.is_available("a.tool")
        reg.is_available("b.tool")
        reg.invalidate_availability_cache()
        reg.is_available("a.tool")
        reg.is_available("b.tool")
        assert c1.calls == 2
        assert c2.calls == 2

    def test_check_fn_exception_treated_as_unavailable_and_cached(self):
        reg = ToolRegistry()

        def boom() -> bool:
            raise RuntimeError("nope")

        reg.register(_spec("a.tool"), check_fn=boom)
        # First call returns False; second call should hit cache (no re-raise).
        assert reg.is_available("a.tool") is False
        assert reg.is_available("a.tool") is False

    def test_ttl_expiry_re_probes(self, monkeypatch):
        reg = ToolRegistry(availability_ttl_s=10.0)
        counter = _Counter(True)
        reg.register(_spec("a.tool"), check_fn=counter)

        clock = {"t": 1_000.0}

        def fake_monotonic() -> float:
            return clock["t"]

        monkeypatch.setattr("brain.kernel.tooling.registry.time.monotonic", fake_monotonic)
        reg.invalidate_availability_cache()
        reg.is_available("a.tool")
        clock["t"] += 5.0  # still in window
        reg.is_available("a.tool")
        clock["t"] += 10.0  # window expired
        reg.is_available("a.tool")
        assert counter.calls == 2


# ---------------------------------------------------------------------------
# availability_snapshot
# ---------------------------------------------------------------------------


class TestAvailabilitySnapshot:
    def test_returns_generation_and_available_set(self):
        reg = ToolRegistry()
        reg.register(_spec("a.tool"))
        reg.register(_spec("b.tool"), check_fn=lambda: False)
        reg.register(_spec("c.tool"), check_fn=lambda: True)
        gen, available = reg.availability_snapshot()
        assert gen == reg.generation
        assert available == frozenset({"a.tool", "c.tool"})

    def test_snapshot_is_hashable(self):
        reg = ToolRegistry()
        reg.register(_spec("a.tool"))
        snap = reg.availability_snapshot()
        # Must be usable as a dict key / set member.
        seen: dict = {}
        seen[snap] = 1
        assert seen[snap] == 1

    def test_snapshot_changes_when_tool_added(self):
        reg = ToolRegistry()
        reg.register(_spec("a.tool"))
        snap1 = reg.availability_snapshot()
        reg.register(_spec("b.tool"))
        snap2 = reg.availability_snapshot()
        assert snap1 != snap2
        assert snap2[0] > snap1[0]

    def test_snapshot_changes_when_availability_flips(self):
        reg = ToolRegistry(availability_ttl_s=0)  # disable caching
        flag = {"ok": True}
        reg.register(_spec("a.tool"), check_fn=lambda: flag["ok"])
        snap1 = reg.availability_snapshot()
        assert "a.tool" in snap1[1]
        flag["ok"] = False
        snap2 = reg.availability_snapshot()
        assert "a.tool" not in snap2[1]
