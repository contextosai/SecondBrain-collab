"""Operating-harness audits and advisory review helpers."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Sequence

from brain.agent.instructions import find_repo_root
from brain.skills.discovery import resolve_skill_roots

from .harness_docs import docs_hygiene_findings
from .harness_gc import (
    docs_hygiene_gc_proposals,
    fix_hint_gc_proposals,
    regression_gc_proposals,
    replay_gc_proposals,
    skill_gc_proposals,
)
from .harness_models import (
    REVIEW_ROLES,
    HarnessAuditReport,
    HarnessFinding,
    HarnessGcProposal,
    HarnessGcReport,
    HarnessReviewRole,
    utc_now,
)
from .harness_pipeline import HarnessPipelineService
from .harness_repo import HarnessRepoSignals
from .harness_roles import HarnessRoleReviewer
from .harness_utils import severity_rank, stable_id
from .models import GateValue


class HarnessQualityService:
    """Build operating-harness reports from local repo and quality signals."""

    def __init__(
        self,
        *,
        repo_root: Path,
        skill_roots: Sequence[Path] = (),
        rules_path: Path | None = None,
        quality_service: Any | None = None,
        work_db_path: Path | None = None,
    ) -> None:
        resolved = Path(repo_root).resolve()
        self.repo_root = find_repo_root(resolved) or resolved
        self.quality_service = quality_service
        self.work_db_path = Path(
            work_db_path
            or getattr(quality_service, "work_db_path", None)
            or (self.repo_root / ".secondbrain" / "work.db")
        )
        self.repo = HarnessRepoSignals(
            repo_root=self.repo_root,
            skill_roots=skill_roots,
            rules_path=rules_path,
        )
        self.roles = HarnessRoleReviewer(repo=self.repo)
        self.pipeline = HarnessPipelineService(repo=self.repo, db_path=self.work_db_path)

    @classmethod
    def from_settings(
        cls,
        *,
        settings: Any,
        cwd: Path | None = None,
        quality_service: Any | None = None,
    ) -> "HarnessQualityService":
        repo_root = find_repo_root(cwd or Path.cwd()) or Path(cwd or Path.cwd())
        try:
            skill_roots = resolve_skill_roots(
                list(settings.skills.roots),
                include_codex_home=bool(settings.skills.include_codex_home),
                cwd=repo_root,
            )
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            skill_roots = [repo_root / "skills"]
        return cls(
            repo_root=repo_root,
            skill_roots=skill_roots,
            quality_service=quality_service,
            work_db_path=getattr(quality_service, "work_db_path", None),
        )

    def audit(
        self,
        *,
        max_file_lines: int = 600,
        changed_only: bool = False,
        include_quality: bool = True,
        changed_files: Sequence[Path | str] | None = None,
    ) -> HarnessAuditReport:
        changed = self.repo.changed_files(changed_files)
        target_files = self.repo.target_files(changed_only=changed_only, changed_files=changed)
        coverage_gaps = self.repo.coverage_gaps()
        oversized = self.repo.oversized_files(target_files, max_file_lines=max_file_lines)
        remediation = self.repo.missing_remediation_hints()
        stale_rules = self.repo.stale_rule_signals()
        docs_hygiene = self.repo.docs_hygiene()
        replay_gaps = self._missing_replay_eval_coverage(include_quality=include_quality)

        findings: list[HarnessFinding] = []
        findings.extend(_coverage_findings(coverage_gaps))
        findings.extend(_oversized_findings(oversized, changed_files=changed))
        findings.extend(_remediation_findings(remediation))
        findings.extend(_stale_rule_findings(stale_rules))
        findings.extend(docs_hygiene_findings(docs_hygiene))
        findings.extend(_replay_findings(replay_gaps))
        return self._report(
            role=None,
            changed_only=changed_only,
            changed_files=changed,
            findings=findings,
            coverage_gaps=coverage_gaps,
            oversized_agent_hostile_files=oversized,
            missing_remediation_hints=remediation,
            stale_rules=stale_rules,
            docs_hygiene=docs_hygiene,
            missing_replay_eval_coverage=replay_gaps,
        )

    def review(
        self,
        *,
        role: HarnessReviewRole,
        changed_only: bool = False,
        max_file_lines: int = 600,
        changed_files: Sequence[Path | str] | None = None,
    ) -> HarnessAuditReport:
        if role not in REVIEW_ROLES:
            raise ValueError(f"Unknown harness review role: {role}")
        changed = self.repo.changed_files(changed_files)
        target_files = self.repo.target_files(changed_only=changed_only, changed_files=changed)
        findings = self.roles.review(
            role=role,
            target_files=target_files,
            changed_files=changed,
            max_file_lines=max_file_lines,
        )
        return self._report(
            role=role,
            changed_only=changed_only,
            changed_files=changed,
            findings=findings,
            coverage_gaps=[],
            oversized_agent_hostile_files=[
                item
                for item in (finding.evidence for finding in findings)
                if item.get("category") == "oversized_file"
            ],
            missing_remediation_hints=[
                item
                for item in (finding.evidence for finding in findings)
                if item.get("category") == "missing_remediation_hint"
            ],
            stale_rules=[],
            docs_hygiene=[],
            missing_replay_eval_coverage=[],
        )

    def gc(self, *, last: str = "7d") -> HarnessGcReport:
        audit = self.audit(include_quality=False)
        quality_summary = self._quality_summary()
        replay_backlog = list(quality_summary.get("replay_backlog") or [])
        top_regressions = list(quality_summary.get("top_regressions") or [])
        proposals = []
        proposals.extend(replay_gc_proposals(replay_backlog))
        proposals.extend(regression_gc_proposals(top_regressions))
        proposals.extend(skill_gc_proposals(audit.stale_rules))
        proposals.extend(docs_hygiene_gc_proposals(audit.docs_hygiene))
        proposals.extend(
            fix_hint_gc_proposals(audit.missing_remediation_hints, self.repo.rules_path)
        )
        proposals.extend(self._pipeline_gc_proposals())
        proposals.sort(key=lambda item: (item.priority, item.proposal_id), reverse=True)
        return HarnessGcReport(
            report_id=stable_id("harness:gc", self.repo_root.as_posix(), last, utc_now()[:10]),
            repo_root=str(self.repo_root),
            lookback=last,
            proposals=proposals,
            source_summary={
                "proposal_count": len(proposals),
                "audit_findings": len(audit.findings),
                "quality_counts": quality_summary.get("counts", {}),
                "docs_hygiene": len(audit.docs_hygiene),
                "replay_backlog": len(replay_backlog),
                "top_regressions": len(top_regressions),
            },
        )

    def scan_pipeline(
        self,
        *,
        changed_only: bool = False,
        matcher_ids: Sequence[str] | None = None,
        limit: int | None = None,
        path_filter: str = "",
    ) -> dict[str, Any]:
        return self.pipeline.scan(
            changed_only=changed_only,
            matcher_ids=matcher_ids,
            limit=limit,
            path_filter=path_filter,
        )

    def process_pipeline(
        self,
        *,
        run_id: str | None = None,
        changed_only: bool = False,
        matcher_ids: Sequence[str] | None = None,
        limit: int | None = None,
        path_filter: str = "",
    ) -> dict[str, Any]:
        return self.pipeline.process(
            run_id=run_id,
            changed_only=changed_only,
            matcher_ids=matcher_ids,
            limit=limit,
            path_filter=path_filter,
        )

    def revalidate_pipeline(
        self,
        *,
        force: bool = False,
        matcher_ids: Sequence[str] | None = None,
        limit: int | None = None,
        path_filter: str = "",
    ) -> dict[str, Any]:
        return self.pipeline.revalidate(
            force=force,
            matcher_ids=matcher_ids,
            limit=limit,
            path_filter=path_filter,
        )

    def enrich_pipeline(self, *, limit: int | None = None, path_filter: str = "") -> dict[str, Any]:
        return self.pipeline.enrich(limit=limit, path_filter=path_filter)

    def status_pipeline(self) -> dict[str, Any]:
        return self.pipeline.status()

    def export_pipeline(self, *, fmt: str, output_dir: Path | None = None) -> dict[str, Any]:
        return self.pipeline.export(fmt=fmt, output_dir=output_dir)

    def _quality_summary(self) -> dict[str, Any]:
        if self.quality_service is None:
            return {}
        try:
            return self.quality_service.summary(run_limit=100)
        except Exception as exc:  # noqa: BLE001 - advisory surface  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"error": str(exc)}

    def _pipeline_gc_proposals(self) -> list[HarnessGcProposal]:
        proposals: list[HarnessGcProposal] = []
        try:
            repeated = self.pipeline.repeated_finding_proposals()
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return proposals
        for item in repeated[:20]:
            proposals.append(
                HarnessGcProposal(
                    proposal_id=stable_id("harness:pipeline:replay", str(item.get("key"))),
                    kind="replay_case",
                    priority=3.0 + min(3.0, float(item.get("count") or 0) * 0.25),
                    title=f"Add replay coverage for repeated harness finding: {item.get('title')}",
                    rationale=(
                        "The persisted harness pipeline has seen this finding more than once; "
                        "a focused replay or deterministic fixture will keep the regression visible."  # noqa: E501
                    ),
                    target=str(item.get("key") or ""),
                    source_finding_ids=[str(value) for value in item.get("finding_ids", [])],
                    suggested_action="Create or promote a replay case that exercises the affected surface.",  # noqa: E501
                )
            )
        return proposals

    def _missing_replay_eval_coverage(self, *, include_quality: bool) -> list[dict[str, Any]]:
        if not include_quality or self.quality_service is None:
            return []
        summary = self._quality_summary()
        if summary.get("error"):
            return [{"reason": "quality summary unavailable", "error": summary["error"]}]
        out: list[dict[str, Any]] = []
        for row in summary.get("replay_backlog") or []:
            if str(row.get("status") or "proposed") not in {"proposed", "accepted"}:
                continue
            if _is_recursive_internal_replay_case(row):
                continue
            out.append(
                {
                    "category": "replay_backlog",
                    "case_id": row.get("case_id"),
                    "target_suite": row.get("target_suite"),
                    "priority": row.get("priority"),
                    "failure_signatures": row.get("failure_signatures", []),
                    "reason": "failure has not yet been promoted or resolved as replay pressure",
                }
            )
        return out

    def _report(
        self,
        *,
        role: str | None,
        changed_only: bool,
        changed_files: list[str],
        findings: list[HarnessFinding],
        coverage_gaps: list[dict[str, Any]],
        oversized_agent_hostile_files: list[dict[str, Any]],
        missing_remediation_hints: list[dict[str, Any]],
        stale_rules: list[dict[str, Any]],
        docs_hygiene: list[dict[str, Any]],
        missing_replay_eval_coverage: list[dict[str, Any]],
    ) -> HarnessAuditReport:
        severity_counts = Counter(finding.severity for finding in findings)
        return HarnessAuditReport(
            report_id=stable_id(
                "harness:audit",
                self.repo_root.as_posix(),
                role or "all",
                str(changed_only),
                utc_now()[:10],
            ),
            repo_root=str(self.repo_root),
            role=role,
            changed_only=changed_only,
            changed_files=changed_files,
            findings=sorted(findings, key=lambda item: (severity_rank(item.severity), item.id)),
            coverage_gaps=coverage_gaps,
            stale_rules=stale_rules,
            docs_hygiene=docs_hygiene,
            oversized_agent_hostile_files=oversized_agent_hostile_files,
            missing_remediation_hints=missing_remediation_hints,
            missing_replay_eval_coverage=missing_replay_eval_coverage,
            summary={
                "finding_count": len(findings),
                "severity_counts": dict(sorted(severity_counts.items())),
                "gate": _worst_gate(findings),
                "coverage_gap_count": len(coverage_gaps),
                "oversized_file_count": len(oversized_agent_hostile_files),
                "missing_remediation_hint_count": len(missing_remediation_hints),
                "stale_rule_count": len(stale_rules),
                "docs_hygiene_count": len(docs_hygiene),
                "missing_replay_eval_coverage_count": len(missing_replay_eval_coverage),
            },
        )


def _coverage_findings(gaps: list[dict[str, Any]]) -> list[HarnessFinding]:
    return [
        HarnessFinding(
            id=stable_id(
                "harness:coverage", str(item.get("surface")), str(item.get("route_or_lane"))
            ),
            severity="error",
            surface=str(item.get("surface") or "quality"),
            role="test-strategy",
            title=f"Coverage gap for {item.get('surface')}:{item.get('route_or_lane')}",
            evidence=item,
            fix_hint="Add a deterministic check, scenario replay, or release-gate input for this surface.",  # noqa: E501
            gate="HITL",
        )
        for item in gaps
    ]


def _is_recursive_internal_replay_case(row: dict[str, Any]) -> bool:
    source_quality_run_id = str(row.get("source_quality_run_id") or "")
    target_suite = str(row.get("target_suite") or "")
    signatures = [str(item or "") for item in row.get("failure_signatures") or []]
    if not source_quality_run_id.startswith("suite:eval:"):
        return False
    if not target_suite.startswith("internal_replay:"):
        return False
    return any(signature.startswith("suite_failed:internal_replay") for signature in signatures)


def _oversized_findings(
    oversized: list[dict[str, Any]],
    *,
    changed_files: Sequence[str] = (),
) -> list[HarnessFinding]:
    changed = set(changed_files)
    oversized = [item for item in oversized if str(item.get("path") or "") in changed]
    return [
        HarnessFinding(
            id=stable_id("harness:oversized", str(item.get("path"))),
            severity="warning",
            surface="codebase",
            role="runtime-contract",
            title=f"Agent-hostile file size: {item.get('path')}",
            evidence=item,
            fix_hint=(
                "Split the file around stable ownership boundaries or add focused local rules/tests "  # noqa: E501
                "so agents can work in smaller contexts."
            ),
            gate="HITL",
        )
        for item in oversized[:50]
    ]


def _remediation_findings(items: list[dict[str, Any]]) -> list[HarnessFinding]:
    return [
        HarnessFinding(
            id=stable_id("harness:fix-hint", str(item.get("rule_id"))),
            severity="error",
            surface="deterministic_checks",
            role="runtime-contract",
            title=f"Missing remediation hint for {item.get('rule_id')}",
            evidence=item,
            fix_hint="Add a concrete `fix_hint` that tells an agent where to move code or which command to run.",  # noqa: E501
            gate="HITL",
        )
        for item in items
    ]


def _stale_rule_findings(items: list[dict[str, Any]]) -> list[HarnessFinding]:
    return [
        HarnessFinding(
            id=stable_id("harness:skill-validation", str(item.get("skill"))),
            severity="info",
            surface="skills",
            role="test-strategy",
            title=f"Skill lacks validation metadata: {item.get('skill')}",
            evidence=item,
            fix_hint="Add `tests` frontmatter or a linked rules file that names the smallest verification loop.",  # noqa: E501
            gate="ALLOW",
        )
        for item in items[:50]
    ]


def _replay_findings(items: list[dict[str, Any]]) -> list[HarnessFinding]:
    return [
        HarnessFinding(
            id=stable_id("harness:replay", str(item.get("case_id"))),
            severity="warning",
            surface="quality",
            role="test-strategy",
            title=f"Replay coverage still pending: {item.get('case_id')}",
            evidence=item,
            fix_hint="Promote, execute, or explicitly resolve the replay case before related changes ship.",  # noqa: E501
            gate="HITL",
        )
        for item in items
    ]


def _worst_gate(findings: Sequence[HarnessFinding]) -> GateValue:
    if any(finding.gate == "BLOCK" for finding in findings):
        return "BLOCK"
    if any(finding.gate == "HITL" for finding in findings):
        return "HITL"
    if any(finding.gate == "DEGRADE" for finding in findings):
        return "DEGRADE"
    return "ALLOW"
