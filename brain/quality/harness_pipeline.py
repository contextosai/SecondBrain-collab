"""Persisted quality-harness pipeline stages."""

from __future__ import annotations

import hashlib
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any, Sequence

from .harness_matchers import (
    HarnessMatcherRegistry,
    built_in_matcher_registry,
    candidates_to_findings,
)
from .harness_models import (
    HarnessAnalysisEntry,
    HarnessCandidate,
    HarnessFileRecord,
    HarnessFinding,
    HarnessVerdict,
    utc_now,
)
from .harness_pipeline_store import HarnessPipelineStore
from .harness_repo import HarnessRepoSignals
from .harness_utils import stable_id


def _file_hash(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(data).hexdigest()


def _normalize_title(value: str) -> str:
    return " ".join(str(value or "").lower().split())


def _finding_key(finding: HarnessFinding) -> str:
    metadata = dict(finding.metadata or {})
    if metadata.get("finding_key"):
        return str(metadata["finding_key"])
    matcher_id = str(metadata.get("matcher_id") or finding.evidence.get("matcher_id") or "")
    path = str(finding.evidence.get("path") or "")
    return f"{matcher_id}:{_normalize_title(finding.title)}:{path}"


class HarnessPipelineService:
    """Stage-separated scan, process, revalidate, enrich, and export workflow."""

    def __init__(
        self,
        *,
        repo: HarnessRepoSignals,
        db_path: Path,
        registry: HarnessMatcherRegistry | None = None,
    ) -> None:
        self.repo = repo
        self.store = HarnessPipelineStore(db_path)
        self.registry = registry or built_in_matcher_registry()

    def scan(
        self,
        *,
        changed_only: bool = False,
        matcher_ids: Sequence[str] | None = None,
        limit: int | None = None,
        path_filter: str = "",
    ) -> dict[str, Any]:
        run = self.store.start_run(
            "scan",
            config={
                "changed_only": changed_only,
                "matchers": list(matcher_ids or []),
                "limit": limit,
                "filter": path_filter,
            },
        )
        try:
            changed = self.repo.changed_files()
            target_files = self.repo.target_files(changed_only=changed_only, changed_files=changed)
            if path_filter:
                target_files = [
                    path for path in target_files if path_filter in self.repo.rel_path(path)
                ]
            if limit is not None:
                target_files = target_files[: max(1, int(limit))]
            candidate_count = 0
            for path in target_files:
                if not self.repo.is_source_file(path):
                    continue
                rel_path = self.repo.rel_path(path)
                previous = self.store.get_record(rel_path)
                candidates = self.registry.scan_file(path, rel_path, matcher_ids=matcher_ids)
                candidate_count += len(candidates)
                history = list(previous.analysis_history) if previous else []
                history.append(
                    HarnessAnalysisEntry(
                        entry_id=stable_id("harness:scan", run.run_id, rel_path),
                        run_id=run.run_id,
                        stage="scan",
                        status="completed",
                        evidence={"candidate_count": len(candidates)},
                    )
                )
                self.store.upsert_record(
                    HarnessFileRecord(
                        path=rel_path,
                        file_hash=_file_hash(path),
                        status="pending" if candidates else "processed",
                        candidates=candidates,
                        findings=list(previous.findings) if previous else [],
                        analysis_history=history,
                        git_info=dict(previous.git_info) if previous else {},
                    )
                )
            stats = {
                "files_scanned": len(target_files),
                "candidates_found": candidate_count,
                "records_written": len(target_files),
            }
            finished = self.store.finish_run(run, status="completed", stats=stats)
            return {"run": finished.model_dump(mode="json"), "stats": stats}
        except Exception as exc:
            self.store.finish_run(run, status="failed", stats={"error": str(exc)})
            raise

    def process(
        self,
        *,
        run_id: str | None = None,
        changed_only: bool = False,
        matcher_ids: Sequence[str] | None = None,
        limit: int | None = None,
        path_filter: str = "",
    ) -> dict[str, Any]:
        run = self.store.start_run(
            "process",
            config={
                "source_run_id": run_id,
                "changed_only": changed_only,
                "matchers": list(matcher_ids or []),
                "limit": limit,
                "filter": path_filter,
            },
        )
        try:
            records = self._records_for_stage(
                limit=limit,
                path_filter=path_filter,
                changed_only=changed_only,
            )
            finding_count = 0
            for record in records:
                selected = _select_candidates(record.candidates, matcher_ids)
                if not selected:
                    continue
                findings = _dedupe_findings([*record.findings, *candidates_to_findings(selected)])
                new_ids = {finding.id for finding in findings}
                history = [
                    *record.analysis_history,
                    HarnessAnalysisEntry(
                        entry_id=stable_id("harness:process", run.run_id, record.path),
                        run_id=run.run_id,
                        stage="process",
                        status="completed",
                        evidence={
                            "candidate_count": len(selected),
                            "finding_count": len(findings),
                        },
                    ),
                ]
                finding_count += len(new_ids)
                self.store.upsert_record(
                    record.model_copy(
                        update={
                            "status": "processed",
                            "findings": findings,
                            "analysis_history": history,
                            "locked_by_run_id": None,
                        }
                    )
                )
            stats = {"records_processed": len(records), "findings": finding_count}
            finished = self.store.finish_run(run, status="completed", stats=stats)
            return {"run": finished.model_dump(mode="json"), "stats": stats}
        except Exception as exc:
            self.store.finish_run(run, status="failed", stats={"error": str(exc)})
            raise

    def revalidate(
        self,
        *,
        force: bool = False,
        matcher_ids: Sequence[str] | None = None,
        limit: int | None = None,
        path_filter: str = "",
    ) -> dict[str, Any]:
        run = self.store.start_run(
            "revalidate",
            config={"force": force, "matchers": list(matcher_ids or []), "limit": limit},
        )
        try:
            records = self._records_for_stage(
                limit=limit,
                path_filter=path_filter,
                changed_only=False,
            )
            verdict_counts: Counter[str] = Counter()
            for record in records:
                if not record.findings:
                    continue
                abs_path = self.repo.repo_root / record.path
                current: dict[str, HarnessCandidate] = {}
                if abs_path.is_file() and self.repo.is_source_file(abs_path):
                    current_candidates = self.registry.scan_file(
                        abs_path,
                        record.path,
                        matcher_ids=_matcher_ids_for_findings(record.findings, matcher_ids),
                    )
                    current = {
                        candidate.finding_key(): candidate for candidate in current_candidates
                    }
                updated_findings: list[HarnessFinding] = []
                history = list(record.analysis_history)
                for finding in record.findings:
                    if _has_verdict(finding) and not force:
                        updated_findings.append(finding)
                        continue
                    verdict: HarnessVerdict = (
                        "uncertain"
                        if not abs_path.exists()
                        else "true-positive"
                        if _finding_key(finding) in current
                        else "fixed"
                    )
                    verdict_counts[verdict] += 1
                    evidence = {
                        **finding.evidence,
                        "revalidation": {
                            "verdict": verdict,
                            "run_id": run.run_id,
                            "checked_at": utc_now(),
                            "file_hash": _file_hash(abs_path),
                        },
                    }
                    updated = finding.model_copy(update={"evidence": evidence})
                    updated_findings.append(updated)
                    history.append(
                        HarnessAnalysisEntry(
                            entry_id=stable_id("harness:revalidate", run.run_id, finding.id),
                            run_id=run.run_id,
                            stage="revalidate",
                            status="completed",
                            finding_id=finding.id,
                            matcher_id=str(
                                finding.metadata.get("matcher_id")
                                or finding.evidence.get("matcher_id")
                                or ""
                            )
                            or None,
                            verdict=verdict,
                            evidence={"path": record.path},
                        )
                    )
                self.store.upsert_record(
                    record.model_copy(
                        update={
                            "status": "revalidated",
                            "file_hash": _file_hash(abs_path),
                            "findings": updated_findings,
                            "analysis_history": history,
                        }
                    )
                )
            stats = {"records_revalidated": len(records), "verdict_counts": dict(verdict_counts)}
            finished = self.store.finish_run(run, status="completed", stats=stats)
            return {"run": finished.model_dump(mode="json"), "stats": stats}
        except Exception as exc:
            self.store.finish_run(run, status="failed", stats={"error": str(exc)})
            raise

    def enrich(self, *, limit: int | None = None, path_filter: str = "") -> dict[str, Any]:
        run = self.store.start_run("enrich", config={"limit": limit, "filter": path_filter})
        try:
            records = self._records_for_stage(
                limit=limit,
                path_filter=path_filter,
                changed_only=False,
            )
            enriched = 0
            for record in records:
                git_info = self._git_info(record.path)
                history = [
                    *record.analysis_history,
                    HarnessAnalysisEntry(
                        entry_id=stable_id("harness:enrich", run.run_id, record.path),
                        run_id=run.run_id,
                        stage="enrich",
                        status="completed",
                        evidence={"commit_count": len(git_info.get("recent_commits", []))},
                    ),
                ]
                self.store.upsert_record(
                    record.model_copy(
                        update={
                            "status": "enriched",
                            "git_info": git_info,
                            "analysis_history": history,
                        }
                    )
                )
                enriched += 1
            stats = {"records_enriched": enriched}
            finished = self.store.finish_run(run, status="completed", stats=stats)
            return {"run": finished.model_dump(mode="json"), "stats": stats}
        except Exception as exc:
            self.store.finish_run(run, status="failed", stats={"error": str(exc)})
            raise

    def status(self) -> dict[str, Any]:
        records = self.store.list_records()
        runs = self.store.list_runs(limit=12)
        findings = [finding for record in records for finding in record.findings]
        verdict_counts: Counter[str] = Counter()
        for finding in findings:
            verdict = ((finding.evidence.get("revalidation") or {}).get("verdict") or "").strip()
            if verdict:
                verdict_counts[verdict] += 1
        return {
            "records": {
                "tracked": len(records),
                "by_status": dict(Counter(record.status for record in records)),
            },
            "findings": {
                "total": len(findings),
                "by_severity": dict(Counter(finding.severity for finding in findings)),
                "by_gate": dict(Counter(finding.gate for finding in findings)),
            },
            "revalidation": dict(verdict_counts),
            "recent_runs": [run.model_dump(mode="json") for run in runs],
        }

    def export(self, *, fmt: str, output_dir: Path | None = None) -> dict[str, Any]:
        run = self.store.start_run(
            "export", config={"format": fmt, "output_dir": str(output_dir or "")}
        )
        records = self.store.list_records()
        payload = {
            "records": [record.model_dump(mode="json") for record in records],
            "status": self.status(),
        }
        if fmt == "json":
            finished = self.store.finish_run(
                run,
                status="completed",
                stats={"records_exported": len(records), "format": fmt},
            )
            return {"run": finished.model_dump(mode="json"), **payload}
        if fmt != "md-dir":
            self.store.finish_run(run, status="failed", stats={"error": f"unknown format: {fmt}"})
            raise ValueError(f"Unknown harness export format: {fmt}")
        target = output_dir or (self.repo.repo_root / ".secondbrain" / "quality-harness-export")
        target.mkdir(parents=True, exist_ok=True)
        written = 0
        for record in records:
            for finding in record.findings:
                name = finding.id.replace(":", "_").replace("/", "_") + ".md"
                (target / name).write_text(_finding_markdown(record, finding), encoding="utf-8")
                written += 1
        finished = self.store.finish_run(
            run,
            status="completed",
            stats={"records_exported": len(records), "files_written": written, "format": fmt},
        )
        return {
            "run": finished.model_dump(mode="json"),
            "output_dir": str(target),
            "files_written": written,
            "records": len(records),
        }

    def repeated_finding_proposals(self) -> list[dict[str, Any]]:
        groups: dict[str, list[HarnessFinding]] = {}
        for record in self.store.list_records():
            for finding in record.findings:
                groups.setdefault(_finding_key(finding), []).append(finding)
        out = []
        for key, findings in groups.items():
            if len(findings) < 2:
                continue
            out.append(
                {
                    "key": key,
                    "count": len(findings),
                    "title": findings[0].title,
                    "finding_ids": [finding.id for finding in findings],
                }
            )
        return sorted(out, key=lambda item: (int(item["count"]), str(item["key"])), reverse=True)

    def _records_for_stage(
        self,
        *,
        limit: int | None,
        path_filter: str,
        changed_only: bool,
    ) -> list[HarnessFileRecord]:
        records = self.store.list_records(limit=limit)
        if changed_only:
            changed = set(self.repo.changed_files())
            records = [record for record in records if record.path in changed]
        if path_filter:
            records = [record for record in records if path_filter in record.path]
        return records

    def _git_info(self, path: str) -> dict[str, Any]:
        try:
            proc = subprocess.run(
                ["git", "log", "-n", "3", "--format=%H%x09%an%x09%ae%x09%aI", "--", path],
                cwd=self.repo.repo_root,
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"error": str(exc), "recent_commits": []}
        commits = []
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) != 4:
                continue
            commits.append(
                {"commit": parts[0], "author": parts[1], "email": parts[2], "at": parts[3]}
            )
        return {"recent_commits": commits, "returncode": proc.returncode}


def _select_candidates(
    candidates: Sequence[HarnessCandidate],
    matcher_ids: Sequence[str] | None,
) -> list[HarnessCandidate]:
    wanted = {item.strip() for item in matcher_ids or () if item.strip()}
    if not wanted:
        return list(candidates)
    return [candidate for candidate in candidates if candidate.matcher_id in wanted]


def _dedupe_findings(findings: Sequence[HarnessFinding]) -> list[HarnessFinding]:
    out: dict[str, HarnessFinding] = {}
    for finding in findings:
        out.setdefault(_finding_key(finding), finding)
    return sorted(out.values(), key=lambda item: (item.severity, item.role, item.id))


def _matcher_ids_for_findings(
    findings: Sequence[HarnessFinding],
    matcher_ids: Sequence[str] | None,
) -> list[str]:
    wanted = {item.strip() for item in matcher_ids or () if item.strip()}
    if wanted:
        return sorted(wanted)
    out = {
        str(finding.metadata.get("matcher_id") or finding.evidence.get("matcher_id") or "")
        for finding in findings
    }
    return sorted(item for item in out if item)


def _has_verdict(finding: HarnessFinding) -> bool:
    return bool((finding.evidence.get("revalidation") or {}).get("verdict"))


def _finding_markdown(record: HarnessFileRecord, finding: HarnessFinding) -> str:
    revalidation = finding.evidence.get("revalidation") or {}
    lines = [
        f"# {finding.title}",
        "",
        f"- Severity: `{finding.severity}`",
        f"- Gate: `{finding.gate}`",
        f"- Role: `{finding.role}`",
        f"- Path: `{record.path}`",
    ]
    if finding.evidence.get("line"):
        lines.append(f"- Line: `{finding.evidence['line']}`")
    if revalidation.get("verdict"):
        lines.append(f"- Revalidation: `{revalidation['verdict']}`")
    lines.extend(["", "## Fix Hint", "", finding.fix_hint or "No fix hint recorded.", ""])
    return "\n".join(lines)
