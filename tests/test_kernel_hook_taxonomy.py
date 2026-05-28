"""Wave 3C hook taxonomy — enum + payload shape coverage.

These tests are the *canonical* contract for the new event surface:
they pin every :class:`HookEvent` value, assert the payload-type
registry stays exhaustive, and pin the field shapes the rest of the
kernel will rely on.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone

import pytest

from brain.kernel.hooks import (
    HookEvent,
    HookOutcome,
    HookPayloadBase,
    HookResult,
    PermissionRequestPayload,
    PostCompactPayload,
    PostToolUsePayload,
    PreCompactPayload,
    PreToolUsePayload,
    SessionStartPayload,
    StopPayload,
    SubagentStartPayload,
    SubagentStopPayload,
    UserPromptSubmitPayload,
    all_event_payload_types,
    coerce_hook_return,
    event_payload_type,
)

EXPECTED_EVENT_VALUES = {
    "session_start",
    "pre_tool_use",
    "post_tool_use",
    "pre_compact",
    "post_compact",
    "user_prompt_submit",
    "subagent_start",
    "subagent_stop",
    "permission_request",
    "stop",
}


def test_hook_event_has_exactly_10_members():
    """Pin the event count — adding/removing one is a deliberate change."""
    assert len(list(HookEvent)) == 10


def test_hook_event_values_match_expected_taxonomy():
    """Pin the exact string values — these are persisted in audit logs."""
    actual = {e.value for e in HookEvent}
    assert actual == EXPECTED_EVENT_VALUES


def test_hook_event_str_enum_serialises_to_value():
    """StrEnum: ``str(event)`` is the lowercase snake_case identifier."""
    assert str(HookEvent.SESSION_START) == "session_start"
    assert str(HookEvent.PRE_COMPACT) == "pre_compact"
    # JSON round-trip works because StrEnum is a str subclass.
    import json

    assert json.dumps([HookEvent.SUBAGENT_START]) == '["subagent_start"]'


def test_hook_result_has_three_states():
    assert {r.value for r in HookResult} == {
        "continue",
        "failed_continue",
        "failed_abort",
    }


def test_hook_outcome_should_abort_only_on_failed_abort():
    assert HookOutcome(result=HookResult.CONTINUE).should_abort is False
    assert HookOutcome(result=HookResult.FAILED_CONTINUE).should_abort is False
    assert HookOutcome(result=HookResult.FAILED_ABORT).should_abort is True


def test_hook_outcome_is_frozen():
    """HookOutcome is frozen so it can be shared across threads safely."""
    outcome = HookOutcome(result=HookResult.CONTINUE)
    with pytest.raises(dataclasses.FrozenInstanceError):
        outcome.result = HookResult.FAILED_ABORT  # type: ignore[misc]


def test_event_payload_type_mapping_is_exhaustive():
    """Every HookEvent value MUST have a registered payload type."""
    mapping = all_event_payload_types()
    assert set(mapping.keys()) == set(HookEvent)


def test_event_payload_type_returns_correct_class_per_event():
    """Pin every event → payload-class binding so a rename can't slip in."""
    expected = {
        HookEvent.SESSION_START: SessionStartPayload,
        HookEvent.STOP: StopPayload,
        HookEvent.USER_PROMPT_SUBMIT: UserPromptSubmitPayload,
        HookEvent.PRE_TOOL_USE: PreToolUsePayload,
        HookEvent.POST_TOOL_USE: PostToolUsePayload,
        HookEvent.PRE_COMPACT: PreCompactPayload,
        HookEvent.POST_COMPACT: PostCompactPayload,
        HookEvent.SUBAGENT_START: SubagentStartPayload,
        HookEvent.SUBAGENT_STOP: SubagentStopPayload,
        HookEvent.PERMISSION_REQUEST: PermissionRequestPayload,
    }
    for event, cls in expected.items():
        assert event_payload_type(event) is cls


@pytest.mark.parametrize(
    "cls",
    [
        SessionStartPayload,
        StopPayload,
        UserPromptSubmitPayload,
        PreToolUsePayload,
        PostToolUsePayload,
        PreCompactPayload,
        PostCompactPayload,
        SubagentStartPayload,
        SubagentStopPayload,
        PermissionRequestPayload,
    ],
)
def test_every_payload_inherits_base_fields(cls):
    """Each payload carries event/run_id/agent_name/ts via inheritance."""
    fields = {f.name for f in dataclasses.fields(cls)}
    assert {"event", "run_id", "agent_name", "ts"}.issubset(fields)


@pytest.mark.parametrize(
    "cls",
    [
        SessionStartPayload,
        StopPayload,
        UserPromptSubmitPayload,
        PreToolUsePayload,
        PostToolUsePayload,
        PreCompactPayload,
        PostCompactPayload,
        SubagentStartPayload,
        SubagentStopPayload,
        PermissionRequestPayload,
    ],
)
def test_every_payload_is_frozen(cls):
    """Frozen payloads are safe to fan out across hooks."""
    assert cls.__dataclass_params__.frozen is True  # type: ignore[attr-defined]


def test_payload_ts_defaults_to_utc_iso():
    p = SessionStartPayload(
        event=HookEvent.SESSION_START,
        run_id="r",
        agent_name="a",
    )
    parsed = datetime.fromisoformat(p.ts)
    assert parsed.tzinfo is not None
    # default should be very recent (< 5s)
    delta = (datetime.now(timezone.utc) - parsed).total_seconds()
    assert 0 <= delta < 5


def test_pre_compact_payload_carries_seq_range_and_tokens_before():
    p = PreCompactPayload(
        event=HookEvent.PRE_COMPACT,
        run_id="r",
        agent_name="a",
        reason="context_overflow",
        seq_start=3,
        seq_end=10,
        tokens_before=4321,
    )
    assert p.reason == "context_overflow"
    assert (p.seq_start, p.seq_end) == (3, 10)
    assert p.tokens_before == 4321


def test_post_compact_payload_carries_tokens_after_and_summary():
    p = PostCompactPayload(
        event=HookEvent.POST_COMPACT,
        run_id="r",
        agent_name="a",
        reason="manual",
        seq_start=1,
        seq_end=20,
        tokens_before=10_000,
        tokens_after=1_200,
        summary_message="we resolved X, Y is pending",
    )
    assert p.tokens_after == 1_200
    assert "resolved X" in p.summary_message


def test_user_prompt_submit_payload_carries_prompt_text():
    p = UserPromptSubmitPayload(
        event=HookEvent.USER_PROMPT_SUBMIT,
        run_id="r",
        agent_name="a",
        prompt="What is 2 + 2?",
    )
    assert p.prompt == "What is 2 + 2?"


def test_subagent_start_payload_mirrors_subagent_start_item_fields():
    p = SubagentStartPayload(
        event=HookEvent.SUBAGENT_START,
        run_id="r",
        agent_name="parent",
        subagent_name="worker",
        subagent_session_id="child-session-123",
        parent_call_id="call_abc",
    )
    assert p.subagent_name == "worker"
    assert p.subagent_session_id == "child-session-123"
    assert p.parent_call_id == "call_abc"


def test_subagent_stop_payload_carries_success_and_output():
    p = SubagentStopPayload(
        event=HookEvent.SUBAGENT_STOP,
        run_id="r",
        agent_name="parent",
        subagent_name="worker",
        subagent_session_id="child-session-123",
        success=False,
        final_output="errored at step 3",
    )
    assert p.success is False
    assert p.final_output == "errored at step 3"


def test_permission_request_payload_mirrors_approval_request_item_fields():
    p = PermissionRequestPayload(
        event=HookEvent.PERMISSION_REQUEST,
        run_id="r",
        agent_name="a",
        tool_name="shell.exec",
        call_id="call_xyz",
        arguments={"cmd": "rm -rf /tmp/x"},
        justification="user asked for cleanup",
    )
    assert p.tool_name == "shell.exec"
    assert p.call_id == "call_xyz"
    assert p.arguments == {"cmd": "rm -rf /tmp/x"}
    assert p.justification == "user asked for cleanup"


def test_stop_payload_supports_both_success_and_error_paths():
    ok = StopPayload(
        event=HookEvent.STOP,
        run_id="r",
        agent_name="a",
        success=True,
        final_output="done",
        turn_count=4,
    )
    err = StopPayload(
        event=HookEvent.STOP,
        run_id="r",
        agent_name="a",
        success=False,
        error="MaxTurnsExceeded",
        turn_count=10,
    )
    assert ok.success is True and ok.final_output == "done"
    assert err.success is False and err.error == "MaxTurnsExceeded"


def test_payload_base_is_a_dataclass_with_required_fields():
    """Direct ctor: event/run_id/agent_name are required; ts is defaulted."""
    p = HookPayloadBase(event=HookEvent.STOP, run_id="r", agent_name="a")
    assert p.event is HookEvent.STOP
    assert isinstance(p.ts, str) and p.ts


def test_coerce_hook_return_handles_none_legacy():
    """Legacy hooks that return None must coerce to CONTINUE."""
    o = coerce_hook_return(None, elapsed_s=0.1)
    assert o.result is HookResult.CONTINUE
    assert o.elapsed_s == 0.1


def test_coerce_hook_return_handles_bare_hookresult():
    o = coerce_hook_return(HookResult.FAILED_ABORT, elapsed_s=0.5)
    assert o.result is HookResult.FAILED_ABORT
    assert o.elapsed_s == 0.5


def test_coerce_hook_return_preserves_existing_outcome_metadata():
    inbound = HookOutcome(
        result=HookResult.FAILED_CONTINUE,
        error="boom",
        metadata={"k": 1},
        elapsed_s=1.5,  # caller set their own timing
    )
    o = coerce_hook_return(inbound, elapsed_s=99.0)
    # When the inbound already has non-zero elapsed_s, that wins.
    assert o.elapsed_s == 1.5
    assert o.error == "boom"
    assert o.metadata == {"k": 1}


def test_coerce_hook_return_fills_elapsed_when_outcome_unset():
    inbound = HookOutcome(result=HookResult.CONTINUE)  # elapsed_s defaults to 0.0
    o = coerce_hook_return(inbound, elapsed_s=2.5)
    assert o.elapsed_s == 2.5
