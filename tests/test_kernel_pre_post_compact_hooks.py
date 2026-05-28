"""Wave 3C: PRE_COMPACT / POST_COMPACT hooks bracket the CompactionItem emit.

These tests pin the call sequencing pre/post the CompactionItem land
in :func:`brain.kernel.session_compactor.rewrite_session_in_place`:

* PRE_COMPACT fires first, with the seq window that's about to be
  collapsed and ``tokens_before`` populated from the decision.
* POST_COMPACT fires last, after the synthetic CompactionItem is
  already readable from the session, with ``tokens_after`` populated.
* A PRE_COMPACT hook returning FAILED_ABORT aborts the rewrite — the
  session is left untouched (no clear, no CompactionItem).
* fire_hooks=False bypasses the dispatch path entirely (back-compat).
"""

from __future__ import annotations

import pytest

from brain.kernel.compaction import TailWindowStrategy
from brain.kernel.hook_registry import HookRegistry
from brain.kernel.hooks import (
    HookEvent,
    HookResult,
    PostCompactPayload,
    PreCompactPayload,
)
from brain.kernel.items import CompactionItem
from brain.kernel.session import InMemorySession
from brain.kernel.session_compactor import rewrite_session_in_place


async def _seed_session(name: str, *, count: int = 10) -> InMemorySession:
    session = InMemorySession(name)
    await session.add_items([{"role": "user", "content": f"msg{i}"} for i in range(count)])
    return session


@pytest.fixture
def event_registry() -> HookRegistry:
    return HookRegistry(install_defaults=False)


@pytest.mark.asyncio
async def test_pre_and_post_compact_fire_and_bracket_compaction_item(event_registry):
    """The classic three-phase sequence: PRE → CompactionItem → POST."""
    timeline: list[str] = []

    async def pre_hook(payload: PreCompactPayload):
        assert isinstance(payload, PreCompactPayload)
        assert payload.event is HookEvent.PRE_COMPACT
        # Seq range must be non-zero — InMemorySession allocates real seqs.
        assert payload.seq_start >= 1
        assert payload.seq_end >= payload.seq_start
        assert payload.tokens_before is not None
        timeline.append("pre")
        return HookResult.CONTINUE

    async def post_hook(payload: PostCompactPayload):
        assert isinstance(payload, PostCompactPayload)
        assert payload.event is HookEvent.POST_COMPACT
        assert payload.tokens_before is not None
        assert payload.tokens_after is not None
        assert payload.tokens_after <= payload.tokens_before
        timeline.append("post")
        return HookResult.CONTINUE

    event_registry.register_event(HookEvent.PRE_COMPACT, pre_hook)
    event_registry.register_event(HookEvent.POST_COMPACT, post_hook)

    session = await _seed_session("compact-bracket-1")
    strategy = TailWindowStrategy(max_messages=3)

    await rewrite_session_in_place(
        session,
        strategy,
        run_id="run-bracket",
        hook_registry=event_registry,
    )

    # Both hooks fired in order.
    assert timeline == ["pre", "post"]

    # The synthetic CompactionItem is readable from the session — it was
    # written *between* pre and post, so its presence proves the bracket.
    enveloped = await session.get_enveloped()
    comp_items = [env for env in enveloped if isinstance(env.item, CompactionItem)]
    assert len(comp_items) == 1


@pytest.mark.asyncio
async def test_pre_compact_seq_range_matches_real_session_seqs(event_registry):
    """The seq range reported to PRE_COMPACT mirrors the actual seqs."""
    captured: list[PreCompactPayload] = []

    async def capture(payload: PreCompactPayload):
        captured.append(payload)
        return HookResult.CONTINUE

    event_registry.register_event(HookEvent.PRE_COMPACT, capture)

    session = await _seed_session("compact-seq", count=5)
    # Inspect seqs before compaction to compare.
    pairs_before = await session.get_items_with_seq()
    expected_start = int(pairs_before[0][0])
    expected_end = int(pairs_before[-1][0])

    await rewrite_session_in_place(
        session,
        TailWindowStrategy(max_messages=2),
        hook_registry=event_registry,
    )

    assert len(captured) == 1
    assert (captured[0].seq_start, captured[0].seq_end) == (expected_start, expected_end)


@pytest.mark.asyncio
async def test_pre_compact_failed_abort_aborts_the_rewrite(event_registry):
    """An aborting PRE_COMPACT hook prevents the session mutation."""

    async def block(payload: PreCompactPayload):
        return HookResult.FAILED_ABORT

    post_fired: list[PostCompactPayload] = []

    async def post(payload: PostCompactPayload):
        post_fired.append(payload)
        return HookResult.CONTINUE

    event_registry.register_event(HookEvent.PRE_COMPACT, block)
    event_registry.register_event(HookEvent.POST_COMPACT, post)

    session = await _seed_session("compact-aborted", count=6)
    pairs_before = await session.get_items_with_seq()

    await rewrite_session_in_place(
        session,
        TailWindowStrategy(max_messages=2),
        hook_registry=event_registry,
    )

    # Session is unchanged: no clear, no CompactionItem.
    pairs_after = await session.get_items_with_seq()
    assert [p[1] for p in pairs_after] == [p[1] for p in pairs_before]
    enveloped = await session.get_enveloped()
    assert not any(isinstance(env.item, CompactionItem) for env in enveloped)
    # POST_COMPACT must NOT have fired because the rewrite was aborted.
    assert post_fired == []


@pytest.mark.asyncio
async def test_fire_hooks_false_skips_dispatch_entirely(event_registry):
    """Back-compat: callers that opt out get the pre-Wave-3C behaviour."""

    async def pre(payload):
        raise AssertionError("PRE_COMPACT must not fire when fire_hooks=False")

    async def post(payload):
        raise AssertionError("POST_COMPACT must not fire when fire_hooks=False")

    event_registry.register_event(HookEvent.PRE_COMPACT, pre)
    event_registry.register_event(HookEvent.POST_COMPACT, post)

    session = await _seed_session("compact-no-hooks")
    await rewrite_session_in_place(
        session,
        TailWindowStrategy(max_messages=3),
        hook_registry=event_registry,
        fire_hooks=False,
    )

    # Compaction still happened — fire_hooks only gates the bus.
    enveloped = await session.get_enveloped()
    assert any(isinstance(env.item, CompactionItem) for env in enveloped)


@pytest.mark.asyncio
async def test_post_compact_payload_carries_summary_message(event_registry):
    """When SummarizeStrategy runs, the POST payload exposes the summary text
    that replaced the older history — useful for downstream telemetry."""
    from brain.kernel.compaction import SummarizeStrategy

    class FakeSummarizer:
        def summarize(self, messages):
            return "we resolved X; Y pending"

    captured: list[PostCompactPayload] = []

    async def post(payload):
        captured.append(payload)
        return HookResult.CONTINUE

    event_registry.register_event(HookEvent.POST_COMPACT, post)

    session = InMemorySession("compact-summary")
    await session.add_items(
        [{"role": "user", "content": f"q{i}"} for i in range(6)]
        + [{"role": "assistant", "content": f"a{i}"} for i in range(6)]
    )

    await rewrite_session_in_place(
        session,
        SummarizeStrategy(keep_recent=2, summarizer=FakeSummarizer()),
        hook_registry=event_registry,
    )

    assert len(captured) == 1
    assert "resolved X" in captured[0].summary_message


@pytest.mark.asyncio
async def test_failing_hook_doesnt_block_compaction(event_registry):
    """A misbehaving hook returns FAILED_CONTINUE, the rewrite proceeds."""

    async def boom(payload):
        raise RuntimeError("subscriber bug")

    event_registry.register_event(HookEvent.PRE_COMPACT, boom)
    event_registry.register_event(HookEvent.POST_COMPACT, boom)

    session = await _seed_session("compact-with-broken-hook")
    await rewrite_session_in_place(
        session,
        TailWindowStrategy(max_messages=3),
        hook_registry=event_registry,
    )

    enveloped = await session.get_enveloped()
    assert any(isinstance(env.item, CompactionItem) for env in enveloped)
