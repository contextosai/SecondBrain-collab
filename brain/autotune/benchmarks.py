"""Benchmark growth, triage, and promotion helpers."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone

from brain.autotune.ingest import RealFailureIngestor
from brain.autotune.property_contracts import unsupported_properties
from brain.autotune.schemas import BenchmarkCandidate, BenchmarkCase, CandidateRun
from brain.autotune.store import AutotuneStore
from brain.state import EventLog

_BENCHMARK_CANDIDATE_STATUSES = {
    "proposed",
    "pending_triage",
    "triaged",
    "needs_enrichment",
    "accepted",
    "rejected",
    "promoted",
    "duplicate",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class BenchmarkManager:
    """Manage candidate benchmark growth and curated promoted cases."""

    def __init__(self, store: AutotuneStore, event_log: EventLog | None = None):
        self.store = store
        self._ingestor = RealFailureIngestor(
            event_log=event_log or EventLog(store.db_path),
            store=store,
        )

    def ingest_from_run(
        self, *, lane: str, run: CandidateRun, source: str = "failed_run"
    ) -> list[BenchmarkCandidate]:
        case_details = (
            list(run.metadata.get("case_details", [])) if isinstance(run.metadata, dict) else []
        )
        candidates: list[BenchmarkCandidate] = []
        for detail in case_details:
            error = detail.get("error")
            score = float(detail.get("score", 0.0) or 0.0)
            if not error and score >= 0.999:
                continue
            query = str(detail.get("query") or detail.get("case_id") or "").strip()
            if not query:
                continue
            expected_refs = [str(item) for item in detail.get("relevant_hits", []) if item]
            dedupe_key = self._dedupe_key(lane=lane, query=query, expected_refs=expected_refs)
            existing = self.store.find_benchmark_candidate_by_dedupe(
                lane=lane, dedupe_key=dedupe_key
            )
            if existing is not None:
                duplicate = existing.model_copy(
                    update={"status": "duplicate", "duplicate_of": existing.candidate_id}
                )
                candidates.append(duplicate)
                continue
            candidate = BenchmarkCandidate(
                candidate_id=f"bc-{uuid.uuid4().hex[:10]}",
                lane=lane,
                source=source,
                source_type="run_case",
                source_ref=run.run_id,
                query=query,
                user_input=query,
                normalized_input=query.strip().lower(),
                origin="derived",
                enrichment_status="partial" if not expected_refs else "complete",
                expected_refs=expected_refs,
                provenance=None,
                metadata={"detail": detail, "run_id": run.run_id},
                severity=self._severity(score=score, error=error),
                tags=["harvested", lane],
                status="pending_triage",
                difficulty_score=float(self._severity(score=score, error=error)),
                pack_suggestions=self._suggested_packs(
                    severity=self._severity(score=score, error=error),
                    failure_type="retrieval_miss" if not expected_refs else "other",
                    origin="derived",
                ),
                dedupe_key=dedupe_key,
                run_id=run.run_id,
            )
            self.store.save_benchmark_candidate(candidate)
            candidates.append(candidate)
        return candidates

    def ingest_from_repl(
        self,
        *,
        lane: str,
        session_id: str | None = None,
        limit: int = 25,
    ) -> list[BenchmarkCandidate]:
        return self._ingestor.ingest_from_repl(lane=lane, session_id=session_id, limit=limit)

    def ingest_from_events(
        self,
        *,
        lane: str,
        session_id: str | None = None,
        limit: int = 50,
    ) -> list[BenchmarkCandidate]:
        return self._ingestor.ingest_from_events(lane=lane, session_id=session_id, limit=limit)

    def triage(
        self,
        candidate_id: str,
        *,
        status: str,
        review_notes: str | None = None,
        decided_by: str = "manual",
    ) -> BenchmarkCandidate:
        if status not in _BENCHMARK_CANDIDATE_STATUSES:
            raise ValueError(f"Invalid benchmark candidate status: {status}")
        candidate = self.store.get_benchmark_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"Unknown benchmark candidate: {candidate_id}")
        updated = candidate.model_copy(
            update={
                "status": status,
                "review_notes": review_notes,
                "reviewed_by_human": True,
                "decided_at": _utc_now(),
                "decided_by": decided_by,
                "decision_notes": review_notes,
            }
        )
        return self.store.save_benchmark_candidate(updated)

    def enrich(
        self,
        candidate_id: str,
        *,
        expected_properties: list[str] | None = None,
        forbidden_properties: list[str] | None = None,
        expected_tools: list[str] | None = None,
        allowed_tools: list[str] | None = None,
        forbidden_tools: list[str] | None = None,
        expected_outputs: list[str] | None = None,
        expected_refs: list[str] | None = None,
        expected_route: str | None = None,
        output_schema: str | None = None,
        difficulty_score: float | None = None,
        review_notes: str | None = None,
        pack_suggestions: list[str] | None = None,
        decided_by: str = "manual",
    ) -> BenchmarkCandidate:
        candidate = self.show(candidate_id)
        updates: dict[str, object] = {
            "expected_properties": sorted(
                set(candidate.expected_properties + (expected_properties or []))
            ),
            "forbidden_properties": sorted(
                set(candidate.forbidden_properties + (forbidden_properties or []))
            ),
            "expected_tools": sorted(set(candidate.expected_tools + (expected_tools or []))),
            "allowed_tools": sorted(set(candidate.allowed_tools + (allowed_tools or []))),
            "forbidden_tools": sorted(set(candidate.forbidden_tools + (forbidden_tools or []))),
            "expected_outputs": sorted(set(candidate.expected_outputs + (expected_outputs or []))),
            "expected_refs": sorted(set(candidate.expected_refs + (expected_refs or []))),
            "expected_route": expected_route
            if expected_route is not None
            else candidate.expected_route,
            "output_schema": output_schema
            if output_schema is not None
            else candidate.output_schema,
            "difficulty_score": difficulty_score
            if difficulty_score is not None
            else candidate.difficulty_score,
            "review_notes": review_notes if review_notes is not None else candidate.review_notes,
            "reviewed_by_human": True,
            "decided_at": _utc_now(),
            "decided_by": decided_by,
            "decision_notes": review_notes
            if review_notes is not None
            else candidate.decision_notes,
        }
        merged_pack_suggestions = sorted(set(candidate.pack_suggestions + (pack_suggestions or [])))
        if merged_pack_suggestions:
            updates["pack_suggestions"] = merged_pack_suggestions
        merged_expected = list(updates["expected_properties"])
        merged_forbidden = list(updates["forbidden_properties"])
        unsupported = unsupported_properties(candidate.lane, [*merged_expected, *merged_forbidden])
        complete = not unsupported and any(
            [
                updates["expected_properties"],
                updates["forbidden_properties"],
                updates["expected_tools"],
                updates["allowed_tools"],
                updates["forbidden_tools"],
                updates["expected_outputs"],
                updates["expected_refs"],
                updates["expected_route"],
                updates["output_schema"],
            ]
        )
        updates["enrichment_status"] = "complete" if complete else "partial"
        if candidate.status in {"pending_triage", "needs_enrichment", "proposed"}:
            updates["status"] = "triaged" if complete else "needs_enrichment"
        return self.store.save_benchmark_candidate(candidate.model_copy(update=updates))

    def reject(
        self, candidate_id: str, *, review_notes: str | None = None, decided_by: str = "manual"
    ) -> BenchmarkCandidate:
        return self.triage(
            candidate_id, status="rejected", review_notes=review_notes, decided_by=decided_by
        )

    def mark_duplicate(
        self,
        candidate_id: str,
        *,
        duplicate_of: str,
        review_notes: str | None = None,
        decided_by: str = "manual",
    ) -> BenchmarkCandidate:
        candidate = self.show(candidate_id)
        updated = candidate.model_copy(
            update={
                "status": "duplicate",
                "duplicate_of": duplicate_of,
                "review_notes": review_notes,
                "reviewed_by_human": True,
                "decided_at": _utc_now(),
                "decided_by": decided_by,
                "decision_notes": review_notes,
            }
        )
        return self.store.save_benchmark_candidate(updated)

    def show(self, candidate_id: str) -> BenchmarkCandidate:
        candidate = self.store.get_benchmark_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"Unknown benchmark candidate: {candidate_id}")
        return candidate

    def promote(
        self,
        candidate_id: str,
        *,
        pack: str,
        force: bool = False,
        decided_by: str = "manual",
    ) -> BenchmarkCase:
        candidate = self.store.get_benchmark_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"Unknown benchmark candidate: {candidate_id}")
        if candidate.status in {"rejected", "duplicate"}:
            raise ValueError(
                f"candidate {candidate_id} cannot be promoted from status={candidate.status}"
            )
        issues = _promotion_issues(candidate)
        if issues and not force:
            raise ValueError(
                f"candidate {candidate_id} cannot be promoted until it is harness-grade: "
                + "; ".join(issues)
            )
        metadata = dict(candidate.metadata)
        if issues:
            metadata["promotion_force"] = {
                "forced_at": _utc_now().isoformat(),
                "decided_by": decided_by,
                "issues": issues,
            }
        promoted = BenchmarkCase(
            case_id=f"case-{uuid.uuid4().hex[:10]}",
            lane=candidate.lane,
            pack=pack,
            source=candidate.source,
            query=candidate.query,
            source_candidate_id=candidate.candidate_id,
            origin=candidate.origin,
            enrichment_status="complete"
            if candidate.enrichment_status == "complete"
            else candidate.enrichment_status,
            expected_outputs=candidate.expected_outputs,
            expected_refs=candidate.expected_refs,
            expected_properties=candidate.expected_properties,
            forbidden_properties=candidate.forbidden_properties,
            expected_tools=candidate.expected_tools,
            allowed_tools=candidate.allowed_tools,
            forbidden_tools=candidate.forbidden_tools,
            expected_route=candidate.expected_route,
            output_schema=candidate.output_schema,
            provenance=candidate.provenance,
            metadata=metadata,
            severity=candidate.severity,
            difficulty_score=max(candidate.difficulty_score, float(candidate.severity)),
            reviewed_by_human=candidate.reviewed_by_human,
            review_notes=candidate.review_notes,
            tags=sorted(set(candidate.tags + [pack])),
            promoted_at=_utc_now(),
            pack_history=[pack],
        )
        self.store.save_benchmark_case(promoted)
        self.store.save_benchmark_candidate(
            candidate.model_copy(
                update={
                    "status": "promoted",
                    "reviewed_by_human": True,
                    "decided_at": _utc_now(),
                    "decided_by": decided_by or candidate.decided_by or "manual",
                    "decision_notes": candidate.decision_notes or candidate.review_notes,
                    "review_notes": candidate.review_notes,
                    "metadata": metadata,
                }
            )
        )
        return promoted

    def report(self, lane: str) -> dict[str, object]:
        candidates = self.store.list_benchmark_candidates(lane=lane, limit=200)
        cases = self.store.list_benchmark_cases(lane=lane, active_only=True)
        return {
            "lane": lane,
            "candidate_counts": _count_by_status(candidates),
            "case_counts": self.store.benchmark_case_counts(lane),
            "source_counts": self.store.benchmark_candidate_source_counts(lane),
            "origin_counts": self.store.benchmark_candidate_origin_counts(lane),
            "case_origin_counts": self.store.benchmark_case_origin_counts(lane),
            "failure_type_counts": self.store.benchmark_candidate_failure_counts(lane),
            "triage_priority": [
                {
                    "candidate_id": candidate.candidate_id,
                    "status": candidate.status,
                    "severity": candidate.severity,
                    "failure_type": candidate.failure_type,
                    "origin": candidate.origin,
                    "score": self._triage_priority(candidate),
                    "pack_suggestions": candidate.pack_suggestions,
                }
                for candidate in sorted(candidates, key=self._triage_priority, reverse=True)[:10]
            ],
            "recent_candidates": [
                candidate.model_dump(mode="json") for candidate in candidates[:10]
            ],
            "active_cases": [case.model_dump(mode="json") for case in cases[:10]],
        }

    def unresolved(
        self,
        *,
        lane: str | None = None,
        limit: int = 100,
    ) -> list[BenchmarkCandidate]:
        """Return open benchmark pressure sources for operator triage."""
        candidates = self.store.list_benchmark_candidates(lane=lane, limit=max(limit, 1))
        actionable_statuses = {
            "proposed",
            "pending_triage",
            "triaged",
            "needs_enrichment",
            "accepted",
            "promoted",
        }
        return [
            candidate
            for candidate in candidates
            if candidate.status in actionable_statuses
            and candidate.resolution_status in {"open", "still_failing"}
        ][:limit]

    @staticmethod
    def _dedupe_key(*, lane: str, query: str, expected_refs: list[str]) -> str:
        digest = hashlib.sha256()
        digest.update(lane.encode("utf-8"))
        digest.update(b"\n")
        digest.update(query.strip().lower().encode("utf-8"))
        digest.update(b"\n")
        digest.update(",".join(sorted(expected_refs)).encode("utf-8"))
        return digest.hexdigest()

    @staticmethod
    def _severity(*, score: float, error: str | None) -> int:
        if error:
            return 5
        if score <= 0.25:
            return 4
        if score <= 0.5:
            return 3
        return 2

    @staticmethod
    def _suggested_packs(*, severity: int, failure_type: str, origin: str) -> list[str]:
        packs = ["recent_failures"] if origin == "real_failure" else []
        if severity >= 4:
            packs.append("hard")
        if failure_type in {
            "schema_violation",
            "wrong_tool",
            "missing_tool",
            "unnecessary_tooling",
        }:
            packs.append("operator_selected")
        if not packs:
            packs.append("regression")
        return sorted(set(packs))

    @classmethod
    def _triage_priority(cls, candidate: BenchmarkCandidate) -> float:
        status_bonus = {
            "pending_triage": 4.0,
            "needs_enrichment": 3.5,
            "proposed": 3.0,
            "triaged": 2.0,
            "promoted": 0.0,
            "rejected": 0.0,
            "duplicate": 0.0,
        }.get(candidate.status, 1.0)
        origin_bonus = 1.5 if candidate.origin == "real_failure" else 0.0
        duplicate_penalty = -2.0 if candidate.duplicate_of else 0.0
        return round(
            status_bonus
            + float(candidate.severity)
            + float(candidate.difficulty_score)
            + origin_bonus
            + duplicate_penalty,
            4,
        )


def _count_by_status(items: list[BenchmarkCandidate]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item.status] = counts.get(item.status, 0) + 1
    return counts


def _promotion_issues(candidate: BenchmarkCandidate) -> list[str]:
    issues: list[str] = []
    if candidate.status not in {"triaged", "accepted"}:
        issues.append(f"status must be triaged or accepted, got {candidate.status!r}")
    if candidate.enrichment_status not in {"complete", "not_needed"}:
        issues.append(
            f"enrichment_status must be complete or not_needed, got {candidate.enrichment_status!r}"
        )
    if not candidate.reviewed_by_human:
        issues.append("candidate must be reviewed before promotion")
    if not _has_source_link(candidate):
        issues.append("candidate must retain source provenance or source_ref")
    if not _has_executable_assertion(candidate):
        issues.append(
            "candidate must define at least one executable assertion "
            "(expected output/ref/property/tool/route/schema or forbidden tool/property)"
        )
    unsupported = unsupported_properties(
        candidate.lane,
        [
            *candidate.expected_properties,
            *candidate.forbidden_properties,
        ],
    )
    if unsupported:
        issues.append(
            f"unsupported properties for lane {candidate.lane!r}: {', '.join(sorted(unsupported))}"
        )
    return issues


def _has_source_link(candidate: BenchmarkCandidate) -> bool:
    return any(
        [
            bool(candidate.source_ref),
            bool(candidate.provenance),
            bool(candidate.run_id),
        ]
    )


def _has_executable_assertion(candidate: BenchmarkCandidate) -> bool:
    return any(
        [
            candidate.expected_outputs,
            candidate.expected_refs,
            candidate.expected_properties,
            candidate.forbidden_properties,
            candidate.expected_tools,
            candidate.allowed_tools,
            candidate.forbidden_tools,
            candidate.expected_route,
            candidate.output_schema,
        ]
    )
