"""The chat harness derives a per-turn situation and passes it to memory recall.

This is what makes situation-aware memory *live* in chat: the harness infers the
operating window from the user message (deterministically) and threads it into
retrieve_for_context. Ordinary turns infer nothing → situation=None → neutral.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from brain.agent.harness import AgentHarness
from brain.memory.models import MemoryContext
from brain.providers.base import LLMProvider, ProviderResult


def _make_harness(memory_retriever):
    class FakeProv(LLMProvider):
        def generate(self, messages, tools, **kw):
            return ProviderResult(text="done")

    tools = MagicMock()
    tools.available_tool_schemas.return_value = []
    tools.tools = {}
    event_log = MagicMock()
    event_log.log_chat_message.return_value = "msg_id"
    return AgentHarness(
        provider=FakeProv(),
        tools=tools,
        event_log=event_log,
        memory_retriever=memory_retriever,
    )


def _retriever_capturing_situation():
    retriever = MagicMock()
    retriever.retrieve_for_context.return_value = MemoryContext()
    return retriever


def test_incident_turn_passes_situation():
    retriever = _retriever_capturing_situation()
    harness = _make_harness(retriever)
    harness._load_memory_context(
        user_message="we have a sev-1 incident, what is the break-glass policy?",
        session_id="s1",
    )
    _, kwargs = retriever.retrieve_for_context.call_args
    assert kwargs["situation"] == {"operating_window": "incident"}


def test_ordinary_turn_passes_no_situation():
    retriever = _retriever_capturing_situation()
    harness = _make_harness(retriever)
    harness._load_memory_context(
        user_message="what did we decide about the logo color?",
        session_id="s2",
    )
    _, kwargs = retriever.retrieve_for_context.call_args
    assert kwargs["situation"] is None
