"""Tests for the Runner ↔ ExecutionLog integration.

Cover the additive lifecycle hookup: opt-in via RunnerConfig.execution_log,
PENDING-at-start, COMPLETED on success, FAILED on error, agent-id stamped
from the AgentDefinition, in-flight rejection, and exec_id surfaced on
RunResult.
"""

from __future__ import annotations

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.execution_log import (
    ExecutionLogError,
    ExecutionState,
    InFlightTracker,
    InMemoryExecutionLog,
)
from brain.kernel.run_context import RunContext
from brain.kernel.runner import ModelReply, Runner, RunnerConfig


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_records_pending_then_completed_on_success() -> None:
    log = InMemoryExecutionLog()

    async def model(ctx, agent, items):
        return ModelReply(content="done")

    result = await Runner.run(
        AgentDefinition(name="planner"),
        "hello",
        model_call_fn=model,
        config=RunnerConfig(execution_log=log),
    )

    assert result.error is None
    assert result.exec_id  # auto-minted
    events = await log.events(result.exec_id)
    states = [ev.state for ev in events]
    assert states == [ExecutionState.PENDING, ExecutionState.COMPLETED]
    # The PENDING row captured the original prompt.
    start = events[0]
    assert start.agent_id == "planner"
    assert start.inputs == [{"role": "user", "content": "hello"}]


@pytest.mark.asyncio
async def test_runner_uses_supplied_exec_id() -> None:
    log = InMemoryExecutionLog()

    async def model(ctx, agent, items):
        return ModelReply(content="done")

    result = await Runner.run(
        AgentDefinition(name="planner"),
        "hi",
        model_call_fn=model,
        config=RunnerConfig(execution_log=log, exec_id="my-fixed-id"),
    )
    assert result.exec_id == "my-fixed-id"
    assert await log.latest_state("my-fixed-id") == ExecutionState.COMPLETED


@pytest.mark.asyncio
async def test_runner_passes_session_id_from_ctx() -> None:
    log = InMemoryExecutionLog()

    async def model(ctx, agent, items):
        return ModelReply(content="done")

    ctx = RunContext(agent_name="planner", session_id="sess-42")
    result = await Runner.run(
        AgentDefinition(name="planner"),
        "hi",
        model_call_fn=model,
        ctx=ctx,
        config=RunnerConfig(execution_log=log),
    )
    pending = await log.find_pending("sess-42")
    # Completed runs aren't pending — verify by walking events directly.
    events = await log.events(result.exec_id)
    assert events[0].session_id == "sess-42"
    assert pending == []  # we completed, so nothing pending


@pytest.mark.asyncio
async def test_runner_session_id_from_config_wins() -> None:
    """An explicit config.session_id overrides whatever ctx has.

    Useful when the caller wants exec lifecycle written under a
    different namespace than the conversation session.
    """
    log = InMemoryExecutionLog()

    async def model(ctx, agent, items):
        return ModelReply(content="done")

    ctx = RunContext(agent_name="planner", session_id="sess-from-ctx")
    result = await Runner.run(
        AgentDefinition(name="planner"),
        "hi",
        model_call_fn=model,
        ctx=ctx,
        config=RunnerConfig(execution_log=log, session_id="sess-from-config"),
    )
    events = await log.events(result.exec_id)
    assert events[0].session_id == "sess-from-config"


# ---------------------------------------------------------------------------
# Failure paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_records_failed_when_model_returns_unparseable_outputs() -> None:
    """When the model exits with no final output and we're past max_turns,
    the runner returns RunResult with error set; the wrapper must mark
    the exec FAILED with that error string."""
    log = InMemoryExecutionLog()

    async def model(ctx, agent, items):
        # Always return an empty content so the runner keeps looping.
        return ModelReply(content="")

    result = await Runner.run(
        AgentDefinition(name="planner"),
        "hi",
        model_call_fn=model,
        config=RunnerConfig(execution_log=log, max_turns=1),
    )

    assert result.error is not None
    events = await log.events(result.exec_id)
    assert events[-1].state == ExecutionState.FAILED
    assert events[-1].error == result.error


@pytest.mark.asyncio
async def test_runner_records_failed_on_model_exception() -> None:
    """If the model_call_fn itself blows up, the wrapper still marks the
    exec FAILED before propagating."""
    log = InMemoryExecutionLog()

    async def model(ctx, agent, items):
        raise RuntimeError("model is down")

    with pytest.raises(RuntimeError, match="model is down"):
        await Runner.run(
            AgentDefinition(name="planner"),
            "hi",
            model_call_fn=model,
            config=RunnerConfig(execution_log=log, exec_id="will-fail"),
        )

    events = await log.events("will-fail")
    assert events[-1].state == ExecutionState.FAILED
    assert "model is down" in events[-1].error


# ---------------------------------------------------------------------------
# In-flight rejection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_rejects_concurrent_writer_with_in_flight_tracker() -> None:
    log = InMemoryExecutionLog()
    tracker = InFlightTracker()
    # Pre-acquire the id so the Runner sees it as already held.
    _, _release = tracker.acquire("locked-id")

    async def model(ctx, agent, items):
        return ModelReply(content="done")

    with pytest.raises(ExecutionLogError, match="already in flight"):
        await Runner.run(
            AgentDefinition(name="planner"),
            "hi",
            model_call_fn=model,
            config=RunnerConfig(
                execution_log=log,
                in_flight_tracker=tracker,
                exec_id="locked-id",
            ),
        )


@pytest.mark.asyncio
async def test_runner_releases_in_flight_lock_on_success() -> None:
    log = InMemoryExecutionLog()
    tracker = InFlightTracker()

    async def model(ctx, agent, items):
        return ModelReply(content="done")

    await Runner.run(
        AgentDefinition(name="planner"),
        "hi",
        model_call_fn=model,
        config=RunnerConfig(
            execution_log=log,
            in_flight_tracker=tracker,
            exec_id="auto-released",
        ),
    )
    assert tracker.in_flight("auto-released") is False


@pytest.mark.asyncio
async def test_runner_releases_in_flight_lock_on_failure() -> None:
    log = InMemoryExecutionLog()
    tracker = InFlightTracker()

    async def model(ctx, agent, items):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await Runner.run(
            AgentDefinition(name="planner"),
            "hi",
            model_call_fn=model,
            config=RunnerConfig(
                execution_log=log,
                in_flight_tracker=tracker,
                exec_id="failing-id",
            ),
        )
    assert tracker.in_flight("failing-id") is False


# ---------------------------------------------------------------------------
# Opt-in: no execution log → zero behaviour change
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_with_no_execution_log_leaves_exec_id_empty() -> None:
    async def model(ctx, agent, items):
        return ModelReply(content="done")

    result = await Runner.run(
        AgentDefinition(name="planner"),
        "hi",
        model_call_fn=model,
    )
    assert result.exec_id == ""
    assert result.error is None


# ---------------------------------------------------------------------------
# Resume detection — re-running with the same exec_id picks up where we
# crashed instead of writing a duplicate start row
# ---------------------------------------------------------------------------


async def _seed_pending(
    log: InMemoryExecutionLog,
    exec_id: str,
    *,
    agent: str,
    session: str = "sess-1",
    prompt: str = "original-prompt",
) -> None:
    """Pre-populate a PENDING start row as if the prior run had crashed."""
    await log.start(
        exec_id,
        session,
        agent,
        inputs=[{"role": "user", "content": prompt}],
    )
    await log.record_outputs(exec_id, [{"role": "assistant", "content": "partial"}])


@pytest.mark.asyncio
async def test_runner_resume_skips_duplicate_start_row() -> None:
    """On resume, the wrapper must NOT write another PENDING start —
    the existing one is canonical."""
    log = InMemoryExecutionLog()
    await _seed_pending(log, "resumed-id", agent="planner")

    async def model(ctx, agent, items):
        return ModelReply(content="finished")

    result = await Runner.run(
        AgentDefinition(name="planner"),
        "anything",
        model_call_fn=model,
        config=RunnerConfig(execution_log=log, exec_id="resumed-id"),
    )

    events = await log.events("resumed-id")
    states = [ev.state for ev in events]
    # Original: PENDING(start) + PENDING(outputs). Resume adds: COMPLETED.
    # No second start row.
    assert states == [
        ExecutionState.PENDING,
        ExecutionState.PENDING,
        ExecutionState.COMPLETED,
    ]
    # The agent_id on the start event still matches the original.
    starts = [ev for ev in events if ev.agent_id]
    assert len(starts) == 1
    assert result.exec_id == "resumed-id"
    assert result.error is None


@pytest.mark.asyncio
async def test_runner_resume_rejects_mismatched_agent() -> None:
    log = InMemoryExecutionLog()
    await _seed_pending(log, "resumed-id", agent="coding")

    async def model(ctx, agent, items):
        return ModelReply(content="done")

    with pytest.raises(ExecutionLogError, match="resumption not allowed"):
        await Runner.run(
            AgentDefinition(name="planner"),  # different agent
            "anything",
            model_call_fn=model,
            config=RunnerConfig(execution_log=log, exec_id="resumed-id"),
        )


@pytest.mark.asyncio
async def test_runner_rejects_rerun_of_completed_exec() -> None:
    """A settled exec must not be silently re-run — callers should
    mint a fresh id if they want to retry."""
    log = InMemoryExecutionLog()
    await log.start("done-id", "sess-1", "planner")
    await log.complete("done-id")

    async def model(ctx, agent, items):
        return ModelReply(content="should-not-fire")

    with pytest.raises(ExecutionLogError, match="already completed"):
        await Runner.run(
            AgentDefinition(name="planner"),
            "hi",
            model_call_fn=model,
            config=RunnerConfig(execution_log=log, exec_id="done-id"),
        )


@pytest.mark.asyncio
async def test_runner_rejects_rerun_of_failed_exec() -> None:
    log = InMemoryExecutionLog()
    await log.start("dead-id", "sess-1", "planner")
    await log.fail("dead-id", "exploded")

    async def model(ctx, agent, items):
        return ModelReply(content="should-not-fire")

    with pytest.raises(ExecutionLogError, match="terminated as FAILED"):
        await Runner.run(
            AgentDefinition(name="planner"),
            "hi",
            model_call_fn=model,
            config=RunnerConfig(execution_log=log, exec_id="dead-id"),
        )


# ---------------------------------------------------------------------------
# Recovery helper
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recover_pending_returns_canonical_metadata() -> None:
    log = InMemoryExecutionLog()
    await _seed_pending(
        log,
        "recover-me",
        agent="planner",
        session="sess-42",
        prompt="please clean up /tmp",
    )

    info = await Runner.recover_pending("recover-me", log)
    assert info == {
        "agent_name": "planner",
        "session_id": "sess-42",
        "prompt": "please clean up /tmp",
    }


@pytest.mark.asyncio
async def test_recover_pending_rejects_unknown_id() -> None:
    log = InMemoryExecutionLog()
    with pytest.raises(ExecutionLogError, match="no events"):
        await Runner.recover_pending("nope", log)


@pytest.mark.asyncio
async def test_recover_pending_rejects_completed() -> None:
    log = InMemoryExecutionLog()
    await log.start("done", "sess-1", "planner")
    await log.complete("done")
    with pytest.raises(ExecutionLogError, match="not resumable"):
        await Runner.recover_pending("done", log)


# ---------------------------------------------------------------------------
# Parent/child linkage threaded through RunnerConfig.parent_exec_id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_stamps_parent_exec_id_on_child_run() -> None:
    log = InMemoryExecutionLog()

    async def model(ctx, agent, items):
        return ModelReply(content="done")

    # Parent run (no parent linkage).
    parent = await Runner.run(
        AgentDefinition(name="planner"),
        "outer",
        model_call_fn=model,
        config=RunnerConfig(execution_log=log, exec_id="parent-id"),
    )
    # Child run linked to the parent.
    child = await Runner.run(
        AgentDefinition(name="coding"),
        "inner",
        model_call_fn=model,
        config=RunnerConfig(
            execution_log=log,
            exec_id="child-id",
            parent_exec_id=parent.exec_id,
        ),
    )

    events = await log.events(child.exec_id)
    assert events[0].parent_exec_id == "parent-id"
    children = await log.find_children("parent-id")
    assert children == ["child-id"]


@pytest.mark.asyncio
async def test_runner_resume_does_not_overwrite_parent_linkage() -> None:
    """When resuming a PENDING exec, the wrapper skips the start write
    and therefore must NOT clobber the original parent linkage."""
    log = InMemoryExecutionLog()
    await log.start(
        "child-id",
        "sess-1",
        "coding",
        inputs=[{"role": "user", "content": "original"}],
        parent_exec_id="parent-id",
    )

    async def model(ctx, agent, items):
        return ModelReply(content="finished")

    # Resume the child. parent_exec_id on the resuming config is
    # different — irrelevant because we shouldn't write a new start.
    await Runner.run(
        AgentDefinition(name="coding"),
        "anything",
        model_call_fn=model,
        config=RunnerConfig(
            execution_log=log,
            exec_id="child-id",
            parent_exec_id="wrong-parent",  # must not overwrite
        ),
    )
    events = await log.events("child-id")
    # The original start event still has the original parent.
    starts = [ev for ev in events if ev.agent_id]
    assert len(starts) == 1
    assert starts[0].parent_exec_id == "parent-id"


@pytest.mark.asyncio
async def test_recover_pending_then_resume_is_a_round_trip() -> None:
    """End-to-end: crash, recover_pending → resume → completed."""
    log = InMemoryExecutionLog()
    await _seed_pending(
        log,
        "round-trip",
        agent="planner",
        session="sess-1",
        prompt="finish it",
    )

    info = await Runner.recover_pending("round-trip", log)
    assert info["agent_name"] == "planner"

    async def model(ctx, agent, items):
        return ModelReply(content="finished")

    result = await Runner.run(
        AgentDefinition(name=info["agent_name"]),
        info["prompt"],
        model_call_fn=model,
        config=RunnerConfig(execution_log=log, exec_id="round-trip"),
    )
    assert result.error is None
    assert await log.latest_state("round-trip") == ExecutionState.COMPLETED
