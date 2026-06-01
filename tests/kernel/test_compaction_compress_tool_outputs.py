"""Tests for CompressToolOutputsStrategy — reversible, deterministic compaction."""

from __future__ import annotations

import json

from brain.kernel.compaction import (
    CompactStrategy,
    CompactionDecision,
    CompressToolOutputsStrategy,
)
from brain.kernel.compression import (
    ContentCompressionRouter,
    ReversibleStore,
    RouterConfig,
    extract_restore_hashes,
)


def _router_with_store():
    store = ReversibleStore()
    router = ContentCompressionRouter(RouterConfig(min_chars=200), store=store)
    return router, store


def _big_log(n: int = 400) -> str:
    lines = [f"2026-06-01 INFO worker {i} handled request ok" for i in range(n)]
    lines.append("2026-06-01 ERROR worker 9 failed: ValueError: boom")
    return "\n".join(lines)


def _strategy(**kwargs):
    router, store = _router_with_store()
    return CompressToolOutputsStrategy(router=router, **kwargs), store


# ─── core behavior ─────────────────────────────────────────────────────────


def test_implements_compact_strategy_protocol():
    strat, _ = _strategy()
    assert isinstance(strat, CompactStrategy)


def test_compresses_openai_tool_message_reversibly():
    strat, store = _strategy(protect_recent=0)
    log = _big_log()
    messages = [
        {"role": "user", "content": "investigate the failure"},
        {"role": "tool", "content": log},
    ]
    decision = strat.compact(messages)
    assert decision.tokens_after < decision.tokens_before
    assert len(decision.messages) == 2  # no drops
    digest = decision.messages[1]["content"]
    assert "ValueError: boom" in digest  # signal preserved
    hashes = extract_restore_hashes(digest)
    assert hashes and store.retrieve(hashes[0]) == log  # reversible


def test_compresses_kernel_tool_result_output():
    strat, store = _strategy(protect_recent=0)
    rows = [{"id": i, "status": "ok"} for i in range(500)]
    messages = [
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
        {"role": "tool_result", "tool_name": "query", "output": rows, "call_id": "c1"},
    ]
    decision = strat.compact(messages)
    out = decision.messages[1]["output"]
    assert isinstance(out, str)  # structured payload replaced by a digest string
    hashes = extract_restore_hashes(out)
    assert hashes and store.retrieve(hashes[0]) == json.dumps(rows, ensure_ascii=False, default=str)


def test_compresses_anthropic_tool_result_block():
    strat, store = _strategy(protect_recent=0)
    log = _big_log()
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": log},
            ],
        },
    ]
    decision = strat.compact(messages)
    block = decision.messages[0]["content"][0]
    assert extract_restore_hashes(block["content"])  # block was compressed + reversible
    assert store.retrieve(extract_restore_hashes(block["content"])[0]) == log


# ─── protection / scope ────────────────────────────────────────────────────


def test_protect_recent_leaves_tail_untouched():
    strat, _ = _strategy(protect_recent=1)
    log = _big_log()
    messages = [
        {"role": "tool", "content": log},  # old → compressed
        {"role": "tool", "content": log},  # recent → protected
    ]
    decision = strat.compact(messages)
    assert extract_restore_hashes(decision.messages[0]["content"])  # compressed
    assert decision.messages[1]["content"] == log  # untouched


def test_does_not_touch_user_or_system_messages():
    strat, _ = _strategy(protect_recent=0)
    big_text = "lorem ipsum dolor " * 500
    messages = [
        {"role": "system", "content": big_text},
        {"role": "user", "content": big_text},
        {"role": "assistant", "content": big_text},
    ]
    decision = strat.compact(messages)
    assert decision.messages[0]["content"] == big_text
    assert decision.messages[1]["content"] == big_text
    assert decision.messages[2]["content"] == big_text
    assert decision.tokens_after == decision.tokens_before


def test_small_tool_output_passes_through():
    strat, _ = _strategy(protect_recent=0)
    messages = [{"role": "tool", "content": "tiny result"}]
    decision = strat.compact(messages)
    assert decision.messages[0]["content"] == "tiny result"
    assert "compressed" not in " ".join(decision.notes)


def test_does_not_mutate_input_messages():
    strat, _ = _strategy(protect_recent=0)
    log = _big_log()
    messages = [{"role": "tool", "content": log}]
    strat.compact(messages)
    assert messages[0]["content"] == log  # original list untouched (deep-copied)


# ─── chained fallback ──────────────────────────────────────────────────────


class _FakeInner:
    name = "fake_summarize"

    def __init__(self):
        self.called_with = None

    def compact(self, messages):
        self.called_with = messages
        return CompactionDecision(
            messages=messages[-1:],
            tokens_before=0,
            tokens_after=1,
            kept_recent=1,
            strategy=self.name,
            notes=["inner ran"],
        )


def test_fallback_runs_only_when_still_over_budget():
    inner = _FakeInner()
    router, _ = _router_with_store()
    strat = CompressToolOutputsStrategy(router=router, protect_recent=0, max_tokens=1, then=inner)
    messages = [{"role": "tool", "content": _big_log()}]
    decision = strat.compact(messages)
    assert inner.called_with is not None  # fallback fired (after > max_tokens=1)
    assert decision.strategy == "compress_tool_outputs+fake_summarize"
    assert "inner ran" in decision.notes
    assert decision.tokens_before > 0  # true start preserved, not inner's 0


def test_fallback_skipped_when_compression_suffices():
    inner = _FakeInner()
    router, _ = _router_with_store()
    strat = CompressToolOutputsStrategy(
        router=router, protect_recent=0, max_tokens=10_000_000, then=inner
    )
    messages = [{"role": "tool", "content": _big_log()}]
    decision = strat.compact(messages)
    assert inner.called_with is None  # under budget after compression → no fallback
    assert decision.strategy == "compress_tool_outputs"
