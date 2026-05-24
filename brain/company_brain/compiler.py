"""Deterministic Company Brain compiler.

The compiler turns local Markdown artifacts into cited operating knowledge and
agent-facing skill drafts. It is intentionally provider-free: live connector and
LLM extraction can feed Markdown into this path later without changing the
output contract.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from brain.capabilities import (
    CapabilityBundle,
    EvalSuiteContribution,
    PromptPackContribution,
    QualityDeclaration,
)
from brain.contracts.envelopes import Citation, compute_chunk_hash, now_iso

from .models import (
    CompanyBrainDiffChange,
    CompanyBrainDiffReport,
    CompanyBrainDiffSummary,
    CompanyBrainEntry,
    CompanyBrainReport,
    CompanyBrainSkillDraft,
    CompanyBrainSkillFile,
    CompanyBrainSkillWriteResult,
    CompanyBrainSummary,
)

_HEADING_RE = re.compile(r"^(?P<marks>#{1,6})\s+(?P<title>.+?)\s*#*\s*$")
_OWNER_RE = re.compile(r"\bowner\s*:\s*(?P<owner>[^;\n]+)", re.IGNORECASE)
_TAG_RE = re.compile(r"(?:^|\s)#(?P<tag>[A-Za-z][A-Za-z0-9_/-]{1,48})")
_LEGACY_LOOP_RE = re.compile(
    r"^\s*(?:[-*#]\s+)?(?P<kind>TODO|OPENLOOP)\b:?\s*(?P<body>.+)$",
    re.IGNORECASE,
)
_COMPANY_DECISION_RE = re.compile(
    r"^(?:[-*+]\s+)?(?:\*\*)?DECISION(?:\s*\[[^\]]+\])?(?:\*\*)?\s*:\s*(?P<title>.+)$",
    re.IGNORECASE,
)
_GFM_TASK_RE = re.compile(r"^\s*[-*]\s\[(?P<state>[ /!])\]\s+(?P<body>.+)$")
_ORDERED_LIST_RE = re.compile(r"^\s*\d+[.)]\s+")

_PROCESS_TITLE_KEYWORDS = (
    "process",
    "procedure",
    "runbook",
    "playbook",
    "workflow",
    "sop",
    "how to",
    "incident",
    "escalation",
    "refund",
    "support",
    "on-call",
    "oncall",
)
_PROCESS_BODY_KEYWORDS = (
    "step",
    "checklist",
    "handoff",
    "triage",
    "escalate",
    "resolve",
    "respond",
    "review",
    "ship",
    "deploy",
)
_POLICY_TITLE_KEYWORDS = (
    "policy",
    "approval",
    "permission",
    "security",
    "privacy",
    "compliance",
    "exception",
    "guardrail",
)
_POLICY_BODY_KEYWORDS = (
    "must",
    "never",
    "requires",
    "approval",
    "allowed",
    "forbidden",
    "sensitive",
    "secret",
    "pii",
    "audit",
)


@dataclass(frozen=True)
class _Section:
    title: str
    body: str
    source_path: Path
    start_line: int
    level: int


def compile_company_brain(
    target: Path,
    *,
    company: str | None = None,
    glob: str = "*.md",
    recursive: bool = True,
    max_files: int = 200,
    max_entries: int = 200,
) -> CompanyBrainReport:
    """Compile local Markdown into a Company Brain report."""
    root = Path(target).expanduser()
    files = _iter_markdown_files(root, glob=glob, recursive=recursive, max_files=max_files)
    generated_at = now_iso()
    entries: list[CompanyBrainEntry] = []

    for md_file in files:
        text = _read_text(md_file)
        if not text.strip():
            continue
        entries.extend(_decision_entries(md_file, text, generated_at=generated_at))
        entries.extend(_open_loop_entries(md_file, text, generated_at=generated_at))
        for section in _sections_for_file(md_file, text):
            kind, signals = _classify_section(section)
            if kind is None:
                continue
            entries.append(
                _entry_from_section(section, kind=kind, signals=signals, generated_at=generated_at)
            )
            if len(entries) >= max_entries:
                break
        if len(entries) >= max_entries:
            entries = entries[:max_entries]
            break

    entries = _dedupe_entries(entries)
    skills = _skill_drafts(entries)
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry.kind] = counts.get(entry.kind, 0) + 1

    warnings: list[str] = []
    if not entries:
        warnings.append("no_company_operating_knowledge_detected")
    if not skills:
        warnings.append("no_agent_skill_drafts_compiled")
    if len(files) >= max_files:
        warnings.append("source_file_limit_reached")

    return CompanyBrainReport(
        company=company or _company_name(root),
        generated_at=generated_at,
        summary=CompanyBrainSummary(
            source_root=str(root),
            source_count=len(files),
            entry_counts=counts,
            skill_count=len(skills),
            warnings=warnings,
        ),
        operating_map=entries,
        skills=skills,
    )


def build_company_brain_capability_bundle(report: CompanyBrainReport) -> CapabilityBundle:
    """Project compiled skill drafts into a read-only CapabilityBundle."""
    prompt_packs = [
        PromptPackContribution(
            id=skill.skill_id,
            pack_id=skill.skill_id,
            title=skill.title,
            description=skill.trigger,
            tags=sorted({"company-brain", *skill.tags}),
            metadata={
                "source_entry_ids": skill.source_entry_ids,
                "citation_hashes": [citation.chunk_hash for citation in skill.citations],
                "instructions": skill.instructions,
                "safety_notes": skill.safety_notes,
            },
        )
        for skill in report.skills
    ]
    coverage_targets = [f"prompt_pack:{item.id}" for item in prompt_packs]
    eval_suites = []
    if coverage_targets:
        eval_suites.append(
            EvalSuiteContribution(
                id="company-brain-smoke",
                suite_id="company_brain.smoke",
                title="Company Brain smoke coverage",
                description="Placeholder smoke suite target for compiled company skill drafts.",
                coverage_targets=coverage_targets,
                gate_required=False,
                metadata={"generated_from": report.schema_version},
            )
        )
    return CapabilityBundle(
        id=f"company-brain.{_slugify(report.company, max_len=64)}",
        version="0.1.0",
        title=f"{report.company} Company Brain",
        description="Cited operating-knowledge skill drafts compiled from local artifacts.",
        tags=["company-brain", "compiled", "local-first"],
        prompt_packs=prompt_packs,
        eval_suites=eval_suites,
        quality=QualityDeclaration(
            smoke_required=False,
            release_gate=False,
            notes="Generated Company Brain bundle; add gate_required evals before release.",
        ),
        metadata={
            "schema_version": report.schema_version,
            "generated_at": report.generated_at,
            "source_root": report.summary.source_root,
            "entry_counts": report.summary.entry_counts,
        },
    )


def render_company_brain_markdown(report: CompanyBrainReport) -> str:
    """Render a human-readable Company Brain report."""
    lines = [
        f"# {report.company} Company Brain",
        "",
        f"- Generated: {report.generated_at}",
        f"- Sources: {report.summary.source_count}",
        f"- Entries: {sum(report.summary.entry_counts.values())}",
        f"- Skill drafts: {report.summary.skill_count}",
    ]
    if report.summary.warnings:
        lines.append(f"- Warnings: {', '.join(report.summary.warnings)}")
    lines.extend(["", "## Operating Map", ""])
    for entry in report.operating_map:
        cite = entry.citations[0] if entry.citations else None
        source = f"{entry.source_path}:{entry.line}"
        lines.extend(
            [
                f"### {entry.title}",
                "",
                f"- Kind: `{entry.kind}`",
                f"- Source: `{source}`",
                f"- Summary: {entry.summary}",
            ]
        )
        if entry.owner:
            lines.append(f"- Owner: {entry.owner}")
        if entry.signals:
            lines.append(f"- Signals: {', '.join(entry.signals)}")
        if cite:
            lines.append(f"- Citation: `{cite.chunk_hash}`")
        lines.append("")
    lines.extend(["## Agent Skill Drafts", ""])
    for skill in report.skills:
        lines.extend([f"### {skill.title}", "", f"- Skill id: `{skill.skill_id}`"])
        lines.append(f"- Trigger: {skill.trigger}")
        if skill.safety_notes:
            lines.append(f"- Safety: {'; '.join(skill.safety_notes)}")
        lines.append("")
        lines.append("Instructions:")
        for instruction in skill.instructions:
            lines.append(f"- {instruction}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def diff_company_brain_reports(
    baseline: CompanyBrainReport,
    current: CompanyBrainReport,
) -> CompanyBrainDiffReport:
    """Compare two Company Brain reports while ignoring volatile compile timestamps."""
    changes: list[CompanyBrainDiffChange] = []
    changes.extend(
        _diff_report_items(
            subject="entry",
            before_items={entry.entry_id: entry for entry in baseline.operating_map},
            after_items={entry.entry_id: entry for entry in current.operating_map},
            normalizer=_normalized_entry,
            title_getter=lambda entry: entry.title,
            source_getter=lambda entry: f"{entry.source_path}:{entry.line}",
        )
    )
    changes.extend(
        _diff_report_items(
            subject="skill",
            before_items={skill.skill_id: skill for skill in baseline.skills},
            after_items={skill.skill_id: skill for skill in current.skills},
            normalizer=_normalized_skill,
            title_getter=lambda skill: skill.title,
            source_getter=lambda skill: ", ".join(skill.source_entry_ids),
        )
    )
    return CompanyBrainDiffReport(
        baseline_company=baseline.company,
        current_company=current.company,
        baseline_generated_at=baseline.generated_at,
        current_generated_at=current.generated_at,
        summary=_diff_summary(changes),
        changes=changes,
    )


def render_company_brain_diff_markdown(diff: CompanyBrainDiffReport) -> str:
    """Render a human-readable Company Brain diff."""
    lines = [
        "# Company Brain Diff",
        "",
        f"- Baseline: {diff.baseline_company} ({diff.baseline_generated_at})",
        f"- Current: {diff.current_company} ({diff.current_generated_at})",
        f"- Changed: {str(diff.summary.changed).lower()}",
        f"- Total changes: {diff.summary.total_changes}",
        "",
        "## Summary",
        "",
        f"- Entries added: {diff.summary.entry_added}",
        f"- Entries removed: {diff.summary.entry_removed}",
        f"- Entries changed: {diff.summary.entry_changed}",
        f"- Skills added: {diff.summary.skill_added}",
        f"- Skills removed: {diff.summary.skill_removed}",
        f"- Skills changed: {diff.summary.skill_changed}",
    ]
    if not diff.changes:
        lines.extend(["", "No Company Brain drift detected."])
        return "\n".join(lines).rstrip() + "\n"

    lines.extend(["", "## Changes", ""])
    for change in diff.changes:
        lines.extend(
            [
                f"### {change.operation.title()} {change.subject}: {change.title}",
                "",
                f"- ID: `{change.item_id}`",
            ]
        )
        if change.fields:
            lines.append(f"- Fields: {', '.join(change.fields)}")
        if change.before_source:
            lines.append(f"- Before source: `{change.before_source}`")
        if change.after_source:
            lines.append(f"- After source: `{change.after_source}`")
        if change.before_hash:
            lines.append(f"- Before hash: `{change.before_hash}`")
        if change.after_hash:
            lines.append(f"- After hash: `{change.after_hash}`")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_company_brain_skill_files(report: CompanyBrainReport) -> list[CompanyBrainSkillFile]:
    """Render compiled skill drafts as valid SecondBrain SKILL.md artifacts."""
    files: list[CompanyBrainSkillFile] = []
    used_names: set[str] = set()
    for skill in report.skills:
        skill_name = _unique_id(_slugify(skill.skill_id.replace(".", "-"), max_len=72), used_names)
        content = _render_skill_md(report, skill=skill, skill_name=skill_name)
        files.append(
            CompanyBrainSkillFile(
                skill_name=skill_name,
                relative_path=f"{skill_name}/SKILL.md",
                source_skill_id=skill.skill_id,
                content=content,
            )
        )
    return files


def write_company_brain_skill_files(
    report: CompanyBrainReport,
    output_dir: Path,
    *,
    force: bool = False,
) -> CompanyBrainSkillWriteResult:
    """Write compiled skill drafts into ``output_dir`` as SKILL.md folders."""
    root = Path(output_dir).expanduser()
    written: list[CompanyBrainSkillFile] = []
    skipped: list[dict[str, str]] = []
    for skill_file in render_company_brain_skill_files(report):
        destination = root / skill_file.relative_path
        if destination.exists() and not force:
            skipped.append(
                {
                    "skill_name": skill_file.skill_name,
                    "path": str(destination),
                    "reason": "exists",
                }
            )
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(skill_file.content, encoding="utf-8")
        written.append(skill_file)
    return CompanyBrainSkillWriteResult(
        output_dir=str(root),
        written=written,
        skipped=skipped,
    )


def _diff_report_items(
    *,
    subject: str,
    before_items: Mapping[str, Any],
    after_items: Mapping[str, Any],
    normalizer: Callable[[Any], dict[str, Any]],
    title_getter: Callable[[Any], str],
    source_getter: Callable[[Any], str],
) -> list[CompanyBrainDiffChange]:
    changes: list[CompanyBrainDiffChange] = []
    for item_id in sorted(set(before_items) | set(after_items)):
        before = before_items.get(item_id)
        after = after_items.get(item_id)
        if before is None and after is not None:
            normalized = normalizer(after)
            changes.append(
                CompanyBrainDiffChange(
                    subject=subject,
                    operation="added",
                    item_id=item_id,
                    title=title_getter(after),
                    fields=sorted(normalized),
                    after_hash=_semantic_hash(normalized),
                    after_source=source_getter(after),
                )
            )
            continue
        if after is None and before is not None:
            normalized = normalizer(before)
            changes.append(
                CompanyBrainDiffChange(
                    subject=subject,
                    operation="removed",
                    item_id=item_id,
                    title=title_getter(before),
                    fields=sorted(normalized),
                    before_hash=_semantic_hash(normalized),
                    before_source=source_getter(before),
                )
            )
            continue
        if before is None or after is None:
            continue
        before_normalized = normalizer(before)
        after_normalized = normalizer(after)
        before_hash = _semantic_hash(before_normalized)
        after_hash = _semantic_hash(after_normalized)
        if before_hash == after_hash:
            continue
        changes.append(
            CompanyBrainDiffChange(
                subject=subject,
                operation="changed",
                item_id=item_id,
                title=title_getter(after),
                fields=_changed_fields(before_normalized, after_normalized),
                before_hash=before_hash,
                after_hash=after_hash,
                before_source=source_getter(before),
                after_source=source_getter(after),
            )
        )
    return changes


def _diff_summary(changes: list[CompanyBrainDiffChange]) -> CompanyBrainDiffSummary:
    summary = CompanyBrainDiffSummary(changed=bool(changes), total_changes=len(changes))
    for change in changes:
        attr = f"{change.subject}_{change.operation}"
        setattr(summary, attr, int(getattr(summary, attr)) + 1)
    return summary


def _normalized_entry(entry: CompanyBrainEntry) -> dict[str, Any]:
    return {
        "kind": entry.kind,
        "title": entry.title,
        "summary": entry.summary,
        "body": entry.body,
        "owner": entry.owner,
        "source_path": entry.source_path,
        "line": entry.line,
        "anchor": entry.anchor,
        "tags": sorted(entry.tags),
        "signals": sorted(entry.signals),
        "citations": [_normalized_citation(citation) for citation in entry.citations],
    }


def _normalized_skill(skill: CompanyBrainSkillDraft) -> dict[str, Any]:
    return {
        "title": skill.title,
        "trigger": skill.trigger,
        "instructions": skill.instructions,
        "source_entry_ids": skill.source_entry_ids,
        "tags": sorted(skill.tags),
        "safety_notes": skill.safety_notes,
        "citations": [_normalized_citation(citation) for citation in skill.citations],
    }


def _normalized_citation(citation: Citation) -> dict[str, Any]:
    return {
        "chunk_hash": citation.chunk_hash,
        "source_path": citation.source_path,
        "anchor": citation.anchor,
        "text_span": citation.text_span,
        "score": citation.score,
    }


def _changed_fields(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    return [key for key in sorted(set(before) | set(after)) if before.get(key) != after.get(key)]


def _semantic_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def _render_skill_md(
    report: CompanyBrainReport,
    *,
    skill: CompanyBrainSkillDraft,
    skill_name: str,
) -> str:
    description = (
        f"{skill.trigger} Generated from the {report.company} Company Brain with cited "
        "operating knowledge."
    )
    frontmatter = {
        "name": skill_name,
        "description": description[:1024],
        "version": "0.1.0",
        "triggers": _skill_triggers(skill),
        "required_tools": [],
        "trust_level": "local",
        "safety_class": "standard",
        "examples": [
            {
                "description": f"Use {skill.title} to guide a grounded company workflow.",
            }
        ],
        "tests": [
            {
                "description": "Validate generated skill folder.",
                "command": "sb skills validate --strict",
            }
        ],
        "performance": {
            "source": "company_brain_compile",
            "generated_at": report.generated_at,
        },
        "metadata": {
            "company": report.company,
            "source_skill_id": skill.skill_id,
            "source_entry_ids": skill.source_entry_ids,
            "citation_hashes": [citation.chunk_hash for citation in skill.citations],
        },
    }
    body = [
        f"# {skill.title}",
        "",
        "## When To Use",
        "",
        skill.trigger,
        "",
        "## Instructions",
        "",
    ]
    for instruction in skill.instructions:
        body.append(f"- {instruction}")
    body.extend(["", "## Guardrails", ""])
    for note in skill.safety_notes:
        body.append(f"- {note}")
    body.append("- Check the cited source before using this skill for automation.")
    body.extend(["", "## Evidence", ""])
    for citation in skill.citations:
        body.append(f"- `{citation.source_path}` - `{citation.chunk_hash}`")
    return (
        "---\n"
        + yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=False).strip()
        + "\n---\n\n"
        + "\n".join(body).rstrip()
        + "\n"
    )


def _iter_markdown_files(
    root: Path,
    *,
    glob: str,
    recursive: bool,
    max_files: int,
) -> list[Path]:
    if root.is_file():
        return [root] if root.suffix.lower() in {".md", ".markdown"} else []
    if not root.exists():
        return []
    iterator = root.rglob(glob) if recursive else root.glob(glob)
    files = []
    for path in sorted(iterator):
        if not path.is_file() or path.suffix.lower() not in {".md", ".markdown"}:
            continue
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        files.append(path)
        if len(files) >= max_files:
            break
    return files


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="utf-8", errors="replace")


def _sections_for_file(path: Path, text: str) -> list[_Section]:
    lines = text.splitlines()
    headings: list[tuple[int, int, str]] = []
    for line_no, line in enumerate(lines, 1):
        match = _HEADING_RE.match(line)
        if match:
            headings.append((line_no, len(match.group("marks")), _clean_text(match.group("title"))))
    if not headings:
        return [_Section(title=path.stem, body=text, source_path=path, start_line=1, level=1)]

    sections: list[_Section] = []
    for idx, (line_no, level, title) in enumerate(headings):
        end_line = headings[idx + 1][0] - 1 if idx + 1 < len(headings) else len(lines)
        body = "\n".join(lines[line_no:end_line]).strip()
        sections.append(
            _Section(title=title, body=body, source_path=path, start_line=line_no, level=level)
        )
    return sections


def _decision_entries(path: Path, text: str, *, generated_at: str) -> list[CompanyBrainEntry]:
    lines = text.splitlines()
    headings = _heading_by_line(lines)
    entries: list[CompanyBrainEntry] = []
    for line_no, line in enumerate(lines, 1):
        match = _COMPANY_DECISION_RE.search(line.strip())
        if not match:
            continue
        title = _clean_text(match.group("title")) or f"Decision at line {line_no}"
        context = "\n".join(lines[line_no - 1 : min(line_no + 5, len(lines))])
        entry_id = _entry_id("decision", path, line_no, title)
        entries.append(
            CompanyBrainEntry(
                entry_id=entry_id,
                kind="decision",
                title=title,
                summary=_summary(context),
                body=context,
                source_path=str(path.resolve()),
                line=line_no,
                anchor=headings.get(line_no),
                tags=_tags(context),
                signals=["decision_marker"],
                citations=[_citation(path, line_no, headings.get(line_no), context, generated_at)],
            )
        )
    return entries


def _open_loop_entries(path: Path, text: str, *, generated_at: str) -> list[CompanyBrainEntry]:
    lines = text.splitlines()
    headings = _heading_by_line(lines)
    entries: list[CompanyBrainEntry] = []
    for line_no, line in enumerate(lines, 1):
        legacy = _LEGACY_LOOP_RE.match(line)
        task = _GFM_TASK_RE.match(line)
        body = ""
        signal = ""
        if legacy:
            body = legacy.group("body").strip()
            signal = legacy.group("kind").upper().lower()
        elif task:
            body = task.group("body").strip()
            signal = "task"
        if not body or len(body) > 280:
            continue
        title = _clean_text(body)[:100]
        entry_id = _entry_id("open_loop", path, line_no, title)
        entries.append(
            CompanyBrainEntry(
                entry_id=entry_id,
                kind="open_loop",
                title=title,
                summary=title,
                body=line.strip(),
                source_path=str(path.resolve()),
                line=line_no,
                anchor=headings.get(line_no),
                tags=_tags(line),
                signals=[signal],
                citations=[
                    _citation(path, line_no, headings.get(line_no), line.strip(), generated_at)
                ],
            )
        )
    return entries


def _heading_by_line(lines: list[str]) -> dict[int, str]:
    current: str | None = None
    by_line: dict[int, str] = {}
    for line_no, line in enumerate(lines, 1):
        match = _HEADING_RE.match(line)
        if match:
            current = _clean_text(match.group("title"))
        by_line[line_no] = current or ""
    return by_line


def _classify_section(section: _Section) -> tuple[str | None, list[str]]:
    title_lower = section.title.lower()
    body_lower = section.body.lower()
    process_title_hits = [kw for kw in _PROCESS_TITLE_KEYWORDS if kw in title_lower]
    policy_title_hits = [kw for kw in _POLICY_TITLE_KEYWORDS if kw in title_lower]
    process_body_hits = [kw for kw in _PROCESS_BODY_KEYWORDS if kw in body_lower]
    policy_body_hits = [kw for kw in _POLICY_BODY_KEYWORDS if kw in body_lower]

    if policy_title_hits:
        return "policy", [f"title:{kw}" for kw in policy_title_hits[:3]]
    if process_title_hits:
        return "process", [f"title:{kw}" for kw in process_title_hits[:3]]
    if len(policy_body_hits) >= 2:
        return "policy", [f"body:{kw}" for kw in policy_body_hits[:4]]
    if len(process_body_hits) >= 2:
        return "process", [f"body:{kw}" for kw in process_body_hits[:4]]
    return None, []


def _entry_from_section(
    section: _Section,
    *,
    kind: str,
    signals: list[str],
    generated_at: str,
) -> CompanyBrainEntry:
    text = section.body or section.title
    return CompanyBrainEntry(
        entry_id=_entry_id(kind, section.source_path, section.start_line, section.title),
        kind=kind,  # type: ignore[arg-type]
        title=section.title,
        summary=_summary(text),
        body=section.body,
        owner=_owner(text),
        source_path=str(section.source_path.resolve()),
        line=section.start_line,
        anchor=section.title,
        tags=_tags(text),
        signals=signals,
        citations=[
            _citation(section.source_path, section.start_line, section.title, text, generated_at)
        ],
    )


def _dedupe_entries(entries: list[CompanyBrainEntry]) -> list[CompanyBrainEntry]:
    seen: set[tuple[str, str, int]] = set()
    deduped: list[CompanyBrainEntry] = []
    for entry in entries:
        key = (entry.kind, entry.source_path, entry.line)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(entry)
    return deduped


def _skill_drafts(entries: list[CompanyBrainEntry]) -> list[CompanyBrainSkillDraft]:
    skills: list[CompanyBrainSkillDraft] = []
    used_ids: set[str] = set()
    for entry in entries:
        if entry.kind not in {"process", "policy"}:
            continue
        base_id = f"company.{_slugify(entry.title)}"
        skill_id = _unique_id(base_id, used_ids)
        instructions = _instructions(entry.body or entry.summary)
        if entry.kind == "policy":
            safety_notes = ["Apply this policy before side-effecting agent actions."]
            trigger = f"Use when work may be constrained by {entry.title}."
        else:
            safety_notes = ["Use citations to confirm the workflow is still current."]
            trigger = f"Use when an agent needs to run or explain {entry.title}."
        skills.append(
            CompanyBrainSkillDraft(
                skill_id=skill_id,
                title=entry.title,
                trigger=trigger,
                instructions=instructions,
                source_entry_ids=[entry.entry_id],
                tags=sorted({"company-brain", entry.kind, *entry.tags}),
                safety_notes=safety_notes,
                citations=entry.citations,
            )
        )
    return skills


def _instructions(text: str) -> list[str]:
    candidates: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        cleaned = _strip_list_marker(line)
        lower = cleaned.lower()
        is_list = line.startswith(("-", "*")) or bool(_ORDERED_LIST_RE.match(line))
        is_directive = lower.startswith(("must ", "never ", "check ", "verify ", "run ", "use "))
        if is_list or is_directive:
            candidates.append(_clean_text(cleaned))
        if len(candidates) >= 8:
            break
    if not candidates:
        candidates = [_summary(text)]
    return [item for item in candidates if item][:8]


def _strip_list_marker(line: str) -> str:
    line = re.sub(r"^\s*[-*]\s\[[ /!xX]\]\s+", "", line)
    line = re.sub(r"^\s*[-*]\s+", "", line)
    line = _ORDERED_LIST_RE.sub("", line)
    return line.strip()


def _skill_triggers(skill: CompanyBrainSkillDraft) -> list[str]:
    title = _clean_text(skill.title)
    tags = [tag for tag in skill.tags if tag not in {"company-brain", "process", "policy"}]
    triggers = [
        skill.trigger,
        f"use {title}",
        f"apply {title}",
    ]
    if tags:
        triggers.append(f"company brain {tags[0]}")
    return _dedupe_text(triggers)[:4]


def _citation(path: Path, line: int, anchor: str | None, text: str, retrieved_at: str) -> Citation:
    span = _clean_text(text)[:500]
    source = str(path.resolve())
    return Citation(
        chunk_hash=compute_chunk_hash(source, span, anchor),
        source_path=source,
        anchor=anchor,
        text_span=span,
        score=1.0,
        retrieved_at=retrieved_at,
    )


def _entry_id(kind: str, path: Path, line: int, title: str) -> str:
    digest = hashlib.sha1(f"{kind}:{path.resolve()}:{line}:{title}".encode("utf-8")).hexdigest()[
        :12
    ]
    return f"cb_{kind}_{digest}"


def _summary(text: str) -> str:
    cleaned = _clean_text(text)
    if not cleaned:
        return "No summary available."
    match = re.search(r"(.+?[.!?])(?:\s|$)", cleaned)
    summary = match.group(1) if match else cleaned
    return summary[:240].rstrip()


def _clean_text(text: str) -> str:
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip(" #\t\n\r")


def _owner(text: str) -> str | None:
    match = _OWNER_RE.search(text)
    if not match:
        return None
    return _clean_text(match.group("owner"))[:120]


def _tags(text: str) -> list[str]:
    return sorted({match.group("tag").replace("/", "-") for match in _TAG_RE.finditer(text)})


def _dedupe_text(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        cleaned = _clean_text(value)
        key = cleaned.lower()
        if not cleaned or key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def _slugify(value: str, *, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return (slug or "company-brain")[:max_len].strip("-") or "company-brain"


def _unique_id(base: str, used: set[str]) -> str:
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _company_name(root: Path) -> str:
    name = root.stem if root.is_file() else root.name
    return _clean_text(name.replace("_", " ").replace("-", " ")).title() or "Company"
