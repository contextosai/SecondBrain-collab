"""Advisory proposal builders for the harness GC loop."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .harness_models import HarnessGcProposal
from .harness_utils import stable_id


def replay_gc_proposals(rows: list[dict[str, Any]]) -> list[HarnessGcProposal]:
    out: list[HarnessGcProposal] = []
    for item in rows[:10]:
        case_id = str(item.get("case_id") or "")
        out.append(
            HarnessGcProposal(
                proposal_id=stable_id("gc:replay", case_id),
                kind="replay_case",
                priority=float(item.get("priority") or 1.0),
                title=f"Promote replay coverage for {case_id}",
                rationale="A real failure is still in the replay backlog.",
                target=str(item.get("target_suite") or "internal_replay"),
                suggested_action=f"Run `sb quality promote-replay {case_id}` after review.",
            )
        )
    return out


def regression_gc_proposals(rows: list[dict[str, Any]]) -> list[HarnessGcProposal]:
    out: list[HarnessGcProposal] = []
    for item in rows[:8]:
        title = str(item.get("title") or item.get("kind") or "quality regression")
        out.append(
            HarnessGcProposal(
                proposal_id=stable_id("gc:regression", json.dumps(item, sort_keys=True)),
                kind="lint",
                priority=float(item.get("score") or item.get("occurrences") or 1.0),
                title=f"Convert repeated regression into deterministic harness pressure: {title}",
                rationale="Repeated quality failures should become a check, replay case, or role review rule.",  # noqa: E501
                target=str(item.get("kind") or "quality"),
                suggested_action="Add a focused offline check or promote the matching replay case.",
            )
        )
    return out


def skill_gc_proposals(rows: list[dict[str, Any]]) -> list[HarnessGcProposal]:
    return [
        HarnessGcProposal(
            proposal_id=stable_id("gc:skill", str(item)),
            kind="skill",
            priority=1.0,
            title=f"Add validation metadata for skill {item.get('skill')}",
            rationale="Role-specific instructions need runnable tests or checks to remain useful.",
            target=str(item.get("path") or item.get("skill") or ""),
            source_finding_ids=["harness:skill-validation-metadata"],
            suggested_action="Add `tests` frontmatter or a rules file with a concrete check.",
        )
        for item in rows[:10]
    ]


def docs_hygiene_gc_proposals(rows: list[dict[str, Any]]) -> list[HarnessGcProposal]:
    return [
        HarnessGcProposal(
            proposal_id=stable_id("gc:docs_hygiene", str(item)),
            kind="docs",
            priority=2.5 if str(item.get("severity")) == "error" else 1.5,
            title=f"Repair docs hygiene: {item.get('category')}",
            rationale=str(item.get("reason") or "Agent-facing docs hygiene has drifted."),
            target=str(item.get("path") or "docs"),
            source_finding_ids=["harness:docs-hygiene"],
            suggested_action=str(
                item.get("fix_hint")
                or "Refresh the docs index, plan lifecycle metadata, or agent routing docs."
            ),
        )
        for item in rows[:12]
    ]


def fix_hint_gc_proposals(rows: list[dict[str, Any]], rules_path: Path) -> list[HarnessGcProposal]:
    return [
        HarnessGcProposal(
            proposal_id=stable_id("gc:fix_hint", str(item)),
            kind="lint",
            priority=2.0,
            title=f"Add model-readable fix hint for {item.get('rule_id')}",
            rationale="Checks should tell agents what to do next.",
            target=str(item.get("path") or rules_path),
            source_finding_ids=["harness:missing-remediation-hint"],
            suggested_action="Populate `fix_hint` with a specific remediation path.",
        )
        for item in rows
    ]
