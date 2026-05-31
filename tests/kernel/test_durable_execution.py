"""Tests for durable workflow execution (audit #25)."""

from __future__ import annotations

from brain.kernel.durable_execution import WorkflowJournal


def test_record_and_resume_point():
    j = WorkflowJournal("w")
    assert j.resume_point() == 0  # nothing done yet
    j.record_step("s0")
    j.record_step("s1")
    assert j.resume_point() == 2
    assert j.last_completed().step_id == "s1"


def test_is_resumable_only_with_progress_and_remaining_work():
    j = WorkflowJournal("w")
    assert j.is_resumable is False  # empty
    j.record_step("s0")
    assert j.is_resumable is False  # all done
    j.record_step("s1", status="failed")
    assert j.is_resumable is True  # progress + a failed step to resume


def test_failed_step_does_not_advance_resume_point():
    j = WorkflowJournal("w")
    j.record_step("s0")
    j.record_step("s1", status="failed")
    assert j.resume_point() == 1  # resume at the failed step, not past it


def test_completed_steps_filter():
    j = WorkflowJournal("w")
    j.record_step("s0")
    j.record_step("s1", status="failed")
    j.record_step("s2")
    assert [s.step_id for s in j.completed_steps()] == ["s0", "s2"]


def test_serialization_round_trip():
    j = WorkflowJournal("w")
    j.record_step("s0", state={"x": 1})
    j.record_step("s1", status="running", state={"y": 2})
    j2 = WorkflowJournal.from_dict(j.to_dict())
    assert j2.workflow_id == "w"
    assert j2.steps[0].state == {"x": 1}
    assert j2.steps[1].status == "running"
    assert j2.resume_point() == j.resume_point()
