"""Live-path wiring of the reversible tool-output pre-compaction pass.

The branch logic inside ``_execute_turn_loop_v2`` is thin glue over
``CompressToolOutputsStrategy`` (covered in tests/kernel/) and the
``ContextWarningTracker``; these tests pin the two things the wiring owns:

1. The harness builds the reversible compactor only when opted in.
2. The reversible pre-pass actually reduces a message list with a big tool
   output and stays reversible (the contract the branch relies on).
"""

from __future__ import annotations

from unittest.mock import MagicMock

from brain.agent.harness import AgentHarness
from brain.agent.tool_payloads import build_reversible_tool_output_compactor
from brain.kernel.compression import extract_restore_hashes, retrieve_original


def _harness() -> AgentHarness:
    tools = MagicMock()
    tools.tools = {}
    return AgentHarness(provider=MagicMock(), tools=tools, event_log=MagicMock())


def test_builder_off_by_default(monkeypatch):
    monkeypatch.delenv("SB_COMPRESS_TOOL_OUTPUT", raising=False)
    assert build_reversible_tool_output_compactor() is None


def test_builder_on_when_enabled(monkeypatch):
    monkeypatch.setenv("SB_COMPRESS_TOOL_OUTPUT", "1")
    compactor = build_reversible_tool_output_compactor()
    assert compactor is not None
    assert compactor.name == "compress_tool_outputs"


def test_harness_has_no_reversible_compactor_by_default(monkeypatch):
    monkeypatch.delenv("SB_COMPRESS_TOOL_OUTPUT", raising=False)
    assert _harness()._reversible_compactor is None


def test_harness_wires_reversible_compactor_when_enabled(monkeypatch):
    monkeypatch.setenv("SB_COMPRESS_TOOL_OUTPUT", "1")
    harness = _harness()
    assert harness._reversible_compactor is not None
    assert harness._reversible_compactor.name == "compress_tool_outputs"


def test_pre_pass_reduces_messages_reversibly(monkeypatch):
    """The exact operation the branch performs: compactor.compact(messages)
    shrinks a big tool output and the original stays retrievable."""
    monkeypatch.setenv("SB_COMPRESS_TOOL_OUTPUT", "1")
    harness = _harness()
    big_log = "\n".join(
        [f"2026-06-01 INFO worker {i} ok" for i in range(500)]
        + ["2026-06-01 ERROR worker 9 failed: ValueError: boom"]
    )
    # The big tool output is an OLDER turn — past the protected recent tail
    # (preserve_recent defaults to 4), so the pre-pass is eligible to compress it.
    messages = [
        {"role": "user", "content": "what failed?"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": big_log},
        {"role": "assistant", "content": "looking into it"},
        {"role": "user", "content": "any update?"},
        {"role": "assistant", "content": "still working"},
        {"role": "user", "content": "and now?"},
    ]
    decision = harness._reversible_compactor.compact(messages)
    assert decision.tokens_after < decision.tokens_before
    assert len(decision.messages) == len(messages)  # no turns dropped
    digest = decision.messages[2]["content"]
    assert "ValueError: boom" in digest  # signal preserved
    hashes = extract_restore_hashes(digest)
    assert hashes and retrieve_original(hashes[0]) == big_log  # reversible
