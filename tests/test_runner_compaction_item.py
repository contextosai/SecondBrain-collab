"""CompactionItem emission from compaction.py + session_compactor.py.

The compaction layer is *decoupled* from the session — it operates on
ChatMessage dicts, not on EnvelopedItems. Wave 2 wires the two:
:func:`decision_to_item` projects a :class:`CompactionDecision` into a
typed :class:`CompactionItem`, and
:func:`session_compactor.rewrite_session_in_place` emits that item
through ``add_enveloped`` with ``source="compaction"`` after the
trimmed history is persisted.

These tests pin down:

* decision_to_item carries strategy + range + summary + token counts;
* rewrite_session_in_place emits exactly one CompactionItem;
* the emitted envelope's source is "compaction" (not "runner");
* derived state via :func:`default_metadata_appliers` records
  ``compaction_count`` and ``last_compaction_seq`` correctly.
"""

from __future__ import annotations

import pytest

from brain.kernel.compaction import (
    CompactionDecision,
    SummarizeStrategy,
    TailWindowStrategy,
    decision_to_item,
)
from brain.kernel.item_applier import default_metadata_appliers
from brain.kernel.items import CompactionItem
from brain.kernel.session import InMemorySession
from brain.kernel.session_compactor import rewrite_session_in_place


def test_decision_to_item_carries_full_payload():
    decision = CompactionDecision(
        messages=[{"role": "user", "content": "x"}],
        tokens_before=400,
        tokens_after=80,
        kept_recent=1,
        strategy="summarize",
        summary_text="we did A then B",
    )
    item = decision_to_item(decision, original_range=(1, 10))
    assert isinstance(item, CompactionItem)
    assert item.strategy == "summarize"
    assert item.original_range == (1, 10)
    assert item.summary_message == "we did A then B"
    assert item.tokens_before == 400
    assert item.tokens_after == 80


def test_decision_to_item_rejects_invalid_range():
    decision = CompactionDecision(
        messages=[], tokens_before=0, tokens_after=0, kept_recent=0, strategy="tail_window"
    )
    with pytest.raises(ValueError, match="original_range"):
        decision_to_item(decision, original_range=(5, 1))  # end < start
    with pytest.raises(ValueError, match="original_range"):
        decision_to_item(decision, original_range=(-1, 1))


@pytest.mark.asyncio
async def test_rewrite_session_in_place_emits_compaction_item_with_source_compaction():
    session = InMemorySession("compaction-s1")
    # Seed enough messages that the tail strategy actually trims.
    await session.add_items([{"role": "user", "content": f"msg{i}"} for i in range(10)])

    strategy = TailWindowStrategy(max_messages=3)
    decision = await rewrite_session_in_place(session, strategy, run_id="run-X", trace_id="trace-X")

    assert decision.strategy == "tail_window"
    enveloped = await session.get_enveloped()
    comp = [env for env in enveloped if isinstance(env.item, CompactionItem)]
    assert len(comp) == 1
    assert comp[0].envelope.source == "compaction"
    assert comp[0].envelope.run_id == "run-X"
    assert comp[0].envelope.trace_id == "trace-X"


@pytest.mark.asyncio
async def test_rewrite_session_in_place_summarize_strategy_includes_summary_text():
    class FakeSummarizer:
        def summarize(self, messages):
            return "earlier discussion about X"

    session = InMemorySession("compaction-s2")
    await session.add_items(
        [{"role": "user", "content": f"q{i}"} for i in range(8)]
        + [{"role": "assistant", "content": f"a{i}"} for i in range(8)]
    )

    strategy = SummarizeStrategy(keep_recent=2, summarizer=FakeSummarizer())
    await rewrite_session_in_place(session, strategy, run_id="run-Y")

    enveloped = await session.get_enveloped()
    comp = next(env.item for env in enveloped if isinstance(env.item, CompactionItem))
    assert comp.strategy == "summarize"
    assert "earlier discussion" in comp.summary_message


@pytest.mark.asyncio
async def test_derived_state_records_compaction_count_and_last_seq():
    session = InMemorySession("compaction-s3")
    await session.add_items([{"role": "user", "content": f"m{i}"} for i in range(6)])

    strategy = TailWindowStrategy(max_messages=2)
    await rewrite_session_in_place(session, strategy)

    state = await session.derived_state(default_metadata_appliers())
    assert state.get("compaction_count") == 1
    assert "last_compaction_seq" in state
