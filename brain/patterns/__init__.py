"""brain.patterns — canonical agent pattern library.

Seven production-ready patterns, all governed by SecondBrain's kernel and
provider resilience layer. Each pattern works offline with ``LocalEchoProvider``.

Patterns
--------
ReActAgent
    Reasoning + Acting loop (Yao et al., 2022).
    Alternates Thought → Action → Observation until a Final Answer is reached.

PlanAndExecuteAgent
    Separate planning from execution (Wang et al., 2023).
    LLM decomposes the task, then executes each step sequentially.

ReflexionAgent
    Self-critique + retry loop (Shinn et al., 2023).
    Generates an answer, critiques it, reflects, and improves up to N times.

MultiAgentOrchestrator
    Parallel sub-agents with consensus synthesis.
    Spawns N agents concurrently, then synthesizes results.

RAGAgent
    Retrieval-Augmented Generation (Lewis et al., 2020).
    Retrieve → Augment → Generate with cited sources.

StreamingReActAgent
    ReAct with a generator interface — yields PatternEvent objects in real time.
    Ideal for streaming UIs and progress-reporting pipelines.

HITLAgent
    Human-in-the-Loop ReAct — every tool call requires reviewer approval.
    Supports interactive, automated policy, and override-input review modes.

Quick start
-----------
>>> from brain.patterns import ReActAgent
>>> agent = ReActAgent()                   # uses LocalEchoProvider (no API key needed)
>>> result = agent.run("What is 2 + 2?")
>>> print(result.answer)

>>> from brain.patterns import StreamingReActAgent
>>> agent = StreamingReActAgent(tools={"search": my_search})
>>> for event in agent.stream("Summarize AI notes"):
...     print(event.kind, event.text)

>>> from brain.patterns import HITLAgent, allow_all
>>> agent = HITLAgent(tools={...}, review_fn=allow_all)
>>> result = agent.run("Delete old records")
>>> print(result.approved_steps, result.rejected_steps)
"""

from .async_patterns import (
    AsyncBasePattern,
    AsyncPatternChain,
    AsyncPatternRouter,
    AsyncPlanAndExecuteAgent,
    AsyncRAGAgent,
    AsyncReActAgent,
    AsyncReflexionAgent,
    run_concurrent,
)
from .base import BasePattern, PatternResult, Step, Tool
from .agent import Agent
from .prompts import PromptTemplate, PromptRegistry, PromptEntry, registry, prompt, render
from .testing import (
    AgentHarness,
    MockProvider,
    RecordingProvider,
    assert_answer_contains,
    assert_iterations,
    assert_ok,
    assert_steps_taken,
    assert_tool_called,
    capture_events,
)
from .tools import ToolSpec, tool, tools_to_dict, tools_to_openai_schemas
from .compose import ChainStepRecord, PatternChain, PatternRouter, RouteFn, TransformFn
from .memory import ConversationMemory, MemoryEntry
from .human_in_loop import (
    HITLAgent,
    HITLResult,
    HITLStep,
    ReviewFn,
    Verdict,
    VerdictKind,
    allow_all,
    block_all,
    block_tools,
)
from .multi_agent import MultiAgentOrchestrator, SubTask
from .plan_execute import PlanAndExecuteAgent
from .rag import RAGAgent, Retriever
from .react import ReActAgent
from .reflexion import ReflexionAgent
from .streaming import EventKind, PatternEvent, StreamingReActAgent
from .tracing import TracedPattern, trace_pattern

__all__ = [
    # Base types
    "BasePattern",
    "PatternResult",
    "Step",
    "Tool",
    "Retriever",
    # Unified Agent
    "Agent",
    # Prompt registry
    "PromptTemplate",
    "PromptEntry",
    "PromptRegistry",
    "registry",
    "prompt",
    "render",
    # Testing utilities
    "MockProvider",
    "RecordingProvider",
    "AgentHarness",
    "assert_ok",
    "assert_answer_contains",
    "assert_tool_called",
    "assert_steps_taken",
    "assert_iterations",
    "capture_events",
    # Tool specs
    "ToolSpec",
    "tool",
    "tools_to_dict",
    "tools_to_openai_schemas",
    # Core patterns
    "ReActAgent",
    "PlanAndExecuteAgent",
    "ReflexionAgent",
    "MultiAgentOrchestrator",
    "SubTask",
    "RAGAgent",
    # Streaming
    "StreamingReActAgent",
    "PatternEvent",
    "EventKind",
    # Human-in-the-loop
    "HITLAgent",
    "HITLResult",
    "HITLStep",
    "Verdict",
    "VerdictKind",
    "ReviewFn",
    "allow_all",
    "block_all",
    "block_tools",
    # Composition
    "PatternChain",
    "PatternRouter",
    "ChainStepRecord",
    "TransformFn",
    "RouteFn",
    # Tracing
    "TracedPattern",
    "trace_pattern",
    # Memory
    "ConversationMemory",
    "MemoryEntry",
    # Async patterns
    "AsyncBasePattern",
    "AsyncReActAgent",
    "AsyncReflexionAgent",
    "AsyncPlanAndExecuteAgent",
    "AsyncRAGAgent",
    "AsyncPatternChain",
    "AsyncPatternRouter",
    "run_concurrent",
]
