"""Bounded patch operations for SkillOpt-style skill edits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Literal

import yaml

from brain.skills.optimizer_plan import SLOW_UPDATE_END, SLOW_UPDATE_START

SkillEditOp = Literal["append", "insert_after", "replace", "delete"]
_VALID_OPS = {"append", "insert_after", "replace", "delete"}


@dataclass(frozen=True)
class SkillEdit:
    """One atomic text edit for a skill document."""

    op: SkillEditOp
    content: str = ""
    target: str = ""
    support_count: int | None = None
    source_type: str = ""

    @classmethod
    def from_mapping(cls, payload: dict[str, Any]) -> "SkillEdit":
        op = str(payload.get("op") or "").strip()
        if op not in _VALID_OPS:
            raise ValueError(f"unsupported edit op: {op or '<missing>'}")
        return cls(
            op=op,  # type: ignore[arg-type]
            target=str(payload.get("target") or ""),
            content=str(payload.get("content") or ""),
            support_count=_optional_int(payload.get("support_count")),
            source_type=str(payload.get("source_type") or ""),
        )


@dataclass(frozen=True)
class SkillEditReport:
    """Per-edit apply status."""

    index: int
    op: str
    status: Literal["applied", "skipped"]
    reason: str = ""
    target: str = ""
    source_type: str = ""
    support_count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "index": self.index,
            "op": self.op,
            "status": self.status,
            "reason": self.reason,
        }
        if self.target:
            payload["target"] = self.target
        if self.source_type:
            payload["source_type"] = self.source_type
        if self.support_count is not None:
            payload["support_count"] = self.support_count
        return payload


@dataclass(frozen=True)
class SkillPatchResult:
    """Result of applying a bounded edit patch."""

    content: str
    reports: list[SkillEditReport]
    applied_count: int
    skipped_count: int
    changed: bool

    def to_dict(self, *, include_content: bool = False) -> dict[str, Any]:
        payload = {
            "applied_count": self.applied_count,
            "skipped_count": self.skipped_count,
            "changed": self.changed,
            "reports": [report.to_dict() for report in self.reports],
        }
        if include_content:
            payload["content"] = self.content
        return payload


def load_skill_edits(text: str) -> list[SkillEdit]:
    """Parse JSON/YAML edit payload text into SkillEdit objects."""
    raw = yaml.safe_load(text)
    if isinstance(raw, dict):
        if isinstance(raw.get("patch"), dict) and "edits" in raw["patch"]:
            raw = raw["patch"]["edits"]
        else:
            raw = raw.get("edits")
    if not isinstance(raw, list):
        raise ValueError("edit payload must be a list or mapping with an 'edits' list")
    edits: list[SkillEdit] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("each edit must be a mapping")
        edits.append(SkillEdit.from_mapping(item))
    return edits


def apply_skill_edits(
    text: str,
    edits: Iterable[SkillEdit],
    *,
    edit_budget: int | None = None,
    allow_slow_update: bool = False,
) -> SkillPatchResult:
    """Apply at most *edit_budget* atomic edits to *text*.

    Edits are intentionally conservative: replace/delete/insert targets must
    match exactly once, and step-level edits cannot touch the protected slow
    update region.
    """
    current = text
    reports: list[SkillEditReport] = []
    applied_count = 0
    budget = edit_budget if edit_budget is not None else None
    for index, edit in enumerate(edits):
        if budget is not None and applied_count >= budget:
            reports.append(_report(index, edit, "skipped", "edit_budget_exhausted"))
            continue
        current, report = _apply_one(
            current,
            edit,
            index=index,
            allow_slow_update=allow_slow_update,
        )
        reports.append(report)
        if report.status == "applied":
            applied_count += 1
    skipped_count = sum(1 for report in reports if report.status == "skipped")
    return SkillPatchResult(
        content=current,
        reports=reports,
        applied_count=applied_count,
        skipped_count=skipped_count,
        changed=current != text,
    )


def _apply_one(
    text: str,
    edit: SkillEdit,
    *,
    index: int,
    allow_slow_update: bool,
) -> tuple[str, SkillEditReport]:
    if not allow_slow_update and _contains_slow_update_marker(edit.content):
        return text, _report(index, edit, "skipped", "content_contains_protected_marker")
    if edit.op == "append":
        if not edit.content.strip():
            return text, _report(index, edit, "skipped", "append_content_empty")
        return _append_content(text, edit.content), _report(index, edit, "applied", "appended")
    if not edit.target:
        return text, _report(index, edit, "skipped", "target_required")
    matches = _find_matches(text, edit.target)
    if len(matches) == 0:
        return text, _report(index, edit, "skipped", "target_not_found")
    if len(matches) > 1:
        return text, _report(index, edit, "skipped", "target_not_unique")
    start, end = matches[0]
    if not allow_slow_update and _overlaps_protected_region(text, start, end):
        return text, _report(index, edit, "skipped", "target_overlaps_protected_region")
    if edit.op == "delete":
        return text[:start] + text[end:], _report(index, edit, "applied", "deleted")
    if edit.op == "replace":
        if not edit.content.strip():
            return text, _report(index, edit, "skipped", "replace_content_empty")
        return (
            text[:start] + edit.content + text[end:],
            _report(index, edit, "applied", "replaced"),
        )
    if edit.op == "insert_after":
        if not edit.content.strip():
            return text, _report(index, edit, "skipped", "insert_content_empty")
        return (
            text[:end] + _insert_separator(text, end) + edit.content + text[end:],
            _report(index, edit, "applied", "inserted_after"),
        )
    return text, _report(index, edit, "skipped", "unsupported_op")


def _report(
    index: int,
    edit: SkillEdit,
    status: Literal["applied", "skipped"],
    reason: str,
) -> SkillEditReport:
    return SkillEditReport(
        index=index,
        op=edit.op,
        status=status,
        reason=reason,
        target=edit.target,
        source_type=edit.source_type,
        support_count=edit.support_count,
    )


def _find_matches(text: str, target: str) -> list[tuple[int, int]]:
    matches: list[tuple[int, int]] = []
    start = 0
    while True:
        index = text.find(target, start)
        if index < 0:
            return matches
        end = index + len(target)
        matches.append((index, end))
        start = end


def _append_content(text: str, content: str) -> str:
    separator = "" if text.endswith("\n") else "\n"
    return f"{text}{separator}{content.rstrip()}\n"


def _insert_separator(text: str, end: int) -> str:
    return "\n" if end >= len(text) or text[end] != "\n" else ""


def _protected_region(text: str) -> tuple[int, int] | None:
    start = text.find(SLOW_UPDATE_START)
    if start < 0:
        return None
    end = text.find(SLOW_UPDATE_END, start + len(SLOW_UPDATE_START))
    if end < 0:
        return (start, len(text))
    return (start, end + len(SLOW_UPDATE_END))


def _overlaps_protected_region(text: str, start: int, end: int) -> bool:
    region = _protected_region(text)
    if region is None:
        return False
    protected_start, protected_end = region
    return start < protected_end and end > protected_start


def _contains_slow_update_marker(value: str) -> bool:
    return SLOW_UPDATE_START in value or SLOW_UPDATE_END in value


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


__all__ = [
    "SkillEdit",
    "SkillEditReport",
    "SkillPatchResult",
    "apply_skill_edits",
    "load_skill_edits",
]
