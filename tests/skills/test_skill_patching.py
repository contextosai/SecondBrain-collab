from __future__ import annotations

import pytest

from brain.skills.optimizer_plan import SLOW_UPDATE_END, SLOW_UPDATE_START
from brain.skills.patching import SkillEdit, apply_skill_edits, load_skill_edits


def test_apply_skill_edits_supports_atomic_patch_ops() -> None:
    text = "# Skill\n\n## Instructions\n\n1. First\n"
    edits = [
        SkillEdit(op="insert_after", target="## Instructions", content="\nUse evidence."),
        SkillEdit(op="replace", target="1. First", content="1. Inspect evidence"),
        SkillEdit(op="append", content="## Checks\n\nValidate the result."),
    ]

    result = apply_skill_edits(text, edits, edit_budget=2)

    assert result.applied_count == 2
    assert result.skipped_count == 1
    assert "Use evidence." in result.content
    assert "1. Inspect evidence" in result.content
    assert "## Checks" not in result.content
    assert result.reports[-1].reason == "edit_budget_exhausted"


def test_apply_skill_edits_rejects_ambiguous_targets() -> None:
    text = "# Skill\n\nRepeat\nRepeat\n"

    result = apply_skill_edits(text, [SkillEdit(op="replace", target="Repeat", content="Once")])

    assert result.changed is False
    assert result.reports[0].status == "skipped"
    assert result.reports[0].reason == "target_not_unique"


def test_apply_skill_edits_protects_slow_update_region() -> None:
    text = (
        "# Skill\n\n"
        f"{SLOW_UPDATE_START}\n"
        "Do not edit this.\n"
        f"{SLOW_UPDATE_END}\n"
        "\n## Instructions\nKeep this.\n"
    )
    edits = [
        SkillEdit(op="replace", target="Do not edit this.", content="Changed."),
        SkillEdit(op="append", content=f"{SLOW_UPDATE_START}\nnew\n{SLOW_UPDATE_END}"),
    ]

    result = apply_skill_edits(text, edits)

    assert result.changed is False
    assert [report.reason for report in result.reports] == [
        "target_overlaps_protected_region",
        "content_contains_protected_marker",
    ]


def test_load_skill_edits_accepts_patch_payload() -> None:
    edits = load_skill_edits(
        """
patch:
  edits:
    - op: append
      content: "## Checks"
      support_count: 3
      source_type: failure
"""
    )

    assert edits == [
        SkillEdit(op="append", content="## Checks", support_count=3, source_type="failure")
    ]


def test_load_skill_edits_rejects_invalid_payload() -> None:
    with pytest.raises(ValueError, match="unsupported edit op"):
        load_skill_edits("edits:\n  - op: rewrite\n")
