"""Tests for brain.kernel.memory_provider."""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.memory_provider import (
    MemoryContext,
    MemoryFault,
    MemoryProvider,
    MemoryRouter,
    NullMemoryProvider,
    TooManyProvidersError,
)


# ---------------------------------------------------------------------------
# Fake providers
# ---------------------------------------------------------------------------


class _RecordingProvider:
    """Test double that records lifecycle calls."""

    name = "recorder"

    def __init__(self, *, prompt_block: str = "", prefetch_delay: float = 0.0):
        self.events: list[tuple[str, tuple]] = []
        self._prompt_block = prompt_block
        self._prefetch_delay = prefetch_delay

    async def initialize(self, context: MemoryContext) -> None:
        self.events.append(("init", (context.agent_id,)))

    async def system_prompt_block(self, context: MemoryContext) -> str:
        self.events.append(("prompt", (context.agent_id,)))
        return self._prompt_block

    async def prefetch(self, query: str, context: MemoryContext) -> None:
        self.events.append(("prefetch", (query,)))
        if self._prefetch_delay:
            await asyncio.sleep(self._prefetch_delay)

    async def sync_turn(
        self, user_message: str, assistant_message: str, context: MemoryContext
    ) -> None:
        self.events.append(("sync_turn", (user_message, assistant_message)))

    async def shutdown(self) -> None:
        self.events.append(("shutdown", ()))


class _BrokenProvider:
    name = "broken"

    async def initialize(self, context: MemoryContext) -> None:
        raise RuntimeError("init boom")

    async def system_prompt_block(self, context: MemoryContext) -> str:
        raise RuntimeError("prompt boom")

    async def prefetch(self, query: str, context: MemoryContext) -> None:
        raise RuntimeError("prefetch boom")

    async def sync_turn(self, u: str, a: str, context: MemoryContext) -> None:
        raise RuntimeError("sync boom")

    async def shutdown(self) -> None:
        raise RuntimeError("shutdown boom")


# ---------------------------------------------------------------------------
# Protocol conformance
# ---------------------------------------------------------------------------


class TestProtocolConformance:
    def test_null_provider_is_protocol_compliant(self):
        assert isinstance(NullMemoryProvider(), MemoryProvider)

    def test_recording_provider_is_protocol_compliant(self):
        assert isinstance(_RecordingProvider(), MemoryProvider)

    def test_random_object_is_not(self):
        assert not isinstance(object(), MemoryProvider)


# ---------------------------------------------------------------------------
# NullMemoryProvider semantics
# ---------------------------------------------------------------------------


class TestNullProvider:
    @pytest.mark.asyncio
    async def test_all_methods_noop(self):
        p = NullMemoryProvider()
        ctx = MemoryContext(agent_id="a")
        # No raises; system_prompt_block returns "".
        await p.initialize(ctx)
        assert (await p.system_prompt_block(ctx)) == ""
        await p.prefetch("q", ctx)
        await p.sync_turn("u", "a", ctx)
        await p.shutdown()


# ---------------------------------------------------------------------------
# Router provider management
# ---------------------------------------------------------------------------


class TestProviderManagement:
    def test_defaults_to_null_provider(self):
        r = MemoryRouter()
        assert isinstance(r.provider, NullMemoryProvider)

    def test_construct_with_provider(self):
        p = _RecordingProvider()
        r = MemoryRouter(provider=p)
        assert r.provider is p

    def test_set_provider_replaces_null(self):
        r = MemoryRouter()
        p = _RecordingProvider()
        r.set_provider(p)
        assert r.provider is p

    def test_set_provider_rejects_second_without_replace(self):
        r = MemoryRouter(provider=_RecordingProvider())
        with pytest.raises(TooManyProvidersError):
            r.set_provider(_RecordingProvider())

    def test_set_provider_replace_true_displaces(self):
        first = _RecordingProvider()
        second = _RecordingProvider()
        r = MemoryRouter(provider=first)
        r.set_provider(second, replace=True)
        assert r.provider is second

    def test_clear_returns_to_null(self):
        r = MemoryRouter(provider=_RecordingProvider())
        r.clear()
        assert isinstance(r.provider, NullMemoryProvider)


# ---------------------------------------------------------------------------
# Lifecycle forwarding (happy path)
# ---------------------------------------------------------------------------


class TestLifecycleForwarding:
    @pytest.mark.asyncio
    async def test_initialize_forwarded(self):
        p = _RecordingProvider()
        r = MemoryRouter(provider=p)
        await r.initialize(MemoryContext(agent_id="alice"))
        assert ("init", ("alice",)) in p.events

    @pytest.mark.asyncio
    async def test_system_prompt_block_returned(self):
        p = _RecordingProvider(prompt_block="known prefs")
        r = MemoryRouter(provider=p)
        out = await r.system_prompt_block(MemoryContext(agent_id="bob"))
        assert out == "known prefs"

    @pytest.mark.asyncio
    async def test_prefetch_forwarded(self):
        p = _RecordingProvider()
        r = MemoryRouter(provider=p)
        await r.prefetch("query", MemoryContext())
        assert ("prefetch", ("query",)) in p.events

    @pytest.mark.asyncio
    async def test_sync_turn_forwarded(self):
        p = _RecordingProvider()
        r = MemoryRouter(provider=p)
        await r.sync_turn("u", "a", MemoryContext())
        assert ("sync_turn", ("u", "a")) in p.events

    @pytest.mark.asyncio
    async def test_shutdown_forwarded(self):
        p = _RecordingProvider()
        r = MemoryRouter(provider=p)
        await r.shutdown()
        assert ("shutdown", ()) in p.events


# ---------------------------------------------------------------------------
# Fault tolerance
# ---------------------------------------------------------------------------


class TestFaultTolerance:
    @pytest.mark.asyncio
    async def test_broken_provider_does_not_propagate_when_suppressed(self):
        r = MemoryRouter(provider=_BrokenProvider(), suppress_errors=True)
        # None of these should raise.
        await r.initialize(MemoryContext())
        await r.prefetch("q", MemoryContext())
        await r.sync_turn("u", "a", MemoryContext())
        await r.shutdown()
        # Faults recorded with stage tags.
        stages = {f.stage for f in r.faults}
        assert {"initialize", "prefetch", "sync_turn", "shutdown"} <= stages
        for f in r.faults:
            assert f.provider_name == "broken"

    @pytest.mark.asyncio
    async def test_system_prompt_block_returns_empty_on_error(self):
        r = MemoryRouter(provider=_BrokenProvider(), suppress_errors=True)
        out = await r.system_prompt_block(MemoryContext())
        assert out == ""
        assert any(f.stage == "system_prompt_block" for f in r.faults)

    @pytest.mark.asyncio
    async def test_unsuppressed_errors_propagate(self):
        r = MemoryRouter(provider=_BrokenProvider(), suppress_errors=False)
        with pytest.raises(RuntimeError):
            await r.initialize(MemoryContext())

    @pytest.mark.asyncio
    async def test_reset_faults(self):
        r = MemoryRouter(provider=_BrokenProvider())
        await r.initialize(MemoryContext())
        assert r.faults
        r.reset_faults()
        assert r.faults == []


# ---------------------------------------------------------------------------
# queue_prefetch
# ---------------------------------------------------------------------------


class TestQueuePrefetch:
    @pytest.mark.asyncio
    async def test_queues_and_drains(self):
        p = _RecordingProvider(prefetch_delay=0.01)
        r = MemoryRouter(provider=p)
        ctx = MemoryContext()
        task = r.queue_prefetch("first", ctx)
        assert task is not None
        assert r.pending_prefetches == 1
        await r.drain()
        assert r.pending_prefetches == 0
        assert ("prefetch", ("first",)) in p.events

    @pytest.mark.asyncio
    async def test_concurrent_queues(self):
        p = _RecordingProvider(prefetch_delay=0.01)
        r = MemoryRouter(provider=p)
        ctx = MemoryContext()
        for i in range(5):
            r.queue_prefetch(f"q{i}", ctx)
        assert r.pending_prefetches == 5
        await r.drain()
        prefetched = {evt[1][0] for evt in p.events if evt[0] == "prefetch"}
        assert prefetched == {f"q{i}" for i in range(5)}

    @pytest.mark.asyncio
    async def test_queue_prefetch_swallows_provider_error(self):
        r = MemoryRouter(provider=_BrokenProvider())
        ctx = MemoryContext()
        task = r.queue_prefetch("q", ctx)
        assert task is not None
        await r.drain()
        # Fault recorded, drain returned cleanly.
        assert any(f.stage == "queue_prefetch" for f in r.faults)

    @pytest.mark.asyncio
    async def test_shutdown_drains_pending(self):
        p = _RecordingProvider(prefetch_delay=0.02)
        r = MemoryRouter(provider=p)
        r.queue_prefetch("late", MemoryContext())
        await r.shutdown()
        # Pending prefetch ran before shutdown finalised.
        assert ("prefetch", ("late",)) in p.events
        assert ("shutdown", ()) in p.events

    def test_queue_prefetch_without_loop_returns_none(self):
        p = _RecordingProvider()
        r = MemoryRouter(provider=p)
        # No running loop in this sync test.
        result = r.queue_prefetch("q", MemoryContext())
        assert result is None


# ---------------------------------------------------------------------------
# MemoryContext / MemoryFault
# ---------------------------------------------------------------------------


class TestData:
    def test_memory_context_defaults(self):
        ctx = MemoryContext()
        assert ctx.agent_id == ""
        assert ctx.agent_context == "primary"
        assert ctx.custom == {}

    def test_memory_context_is_frozen(self):
        ctx = MemoryContext(agent_id="a")
        with pytest.raises(Exception):
            ctx.agent_id = "b"  # type: ignore[misc]

    def test_memory_fault_str(self):
        f = MemoryFault(stage="prefetch", message="boom", provider_name="mem0")
        s = str(f)
        assert "mem0" in s and "prefetch" in s and "boom" in s
