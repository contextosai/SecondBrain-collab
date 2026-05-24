"""Test the compile → substrate mirror bridge.

Verifies that :func:`brain.company_brain.compile_bridge.mirror_report_to_workspace`
turns each :class:`CompanyBrainEntry` into a substrate ingest call and
optionally records decisions through the catalog wrapper, without touching
the legacy datastore.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brain.company_brain.adapters import CompanyBrainAdapter
from brain.company_brain.compile_bridge import mirror_report_to_workspace
from brain.company_brain.models import (
    CompanyBrainEntry,
    CompanyBrainReport,
    CompanyBrainSummary,
)
from brain.company_brain.policies import SensitivityLevel, SourceAuthority
from brain.company_brain.workspace import CompanyBrainWorkspaceConfig
from brain.memory.models import LongTermMemory, SourceEvidenceUnit


@dataclass
class _FakeMemoryStore:
    """Same minimal MemoryStore double used by the substrate tests."""

    evidence: dict[str, SourceEvidenceUnit] = field(default_factory=dict)
    memories: dict[str, LongTermMemory] = field(default_factory=dict)
    _ltm_counter: int = 0

    def source_evidence_get(self, evidence_id: str) -> SourceEvidenceUnit | None:
        return self.evidence.get(evidence_id)

    def source_evidence_upsert(
        self, unit: SourceEvidenceUnit, *, dedup: bool = True
    ) -> SourceEvidenceUnit:
        self.evidence[unit.evidence_id] = unit
        return unit

    def ltm_add(self, mem: LongTermMemory, *, dedup: bool = True) -> LongTermMemory:
        if dedup:
            for existing in self.memories.values():
                if existing.content_hash == mem.content_hash:
                    return existing
        self._ltm_counter += 1
        memory_id = mem.memory_id or f"ltm_{self._ltm_counter:04d}"
        stored = LongTermMemory(
            memory_id=memory_id,
            status=mem.status,
            category=mem.category,
            content=mem.content,
            content_hash=mem.content_hash,
            importance=mem.importance,
            source_type=mem.source_type,
            entities=list(mem.entities),
            metadata=dict(mem.metadata),
        )
        self.memories[memory_id] = stored
        return stored

    def ltm_get(self, memory_id: str) -> LongTermMemory | None:
        return self.memories.get(memory_id)


@dataclass
class _FakeCatalog:
    upserts: list[Any] = field(default_factory=list)

    def _upsert(self, record: Any) -> None:
        self.upserts.append(record)

    def list(self, project: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        out = [
            {
                "decision_id": rec.decision_id,
                "title": rec.title,
                "project": rec.project,
            }
            for rec in self.upserts
            if project is None or rec.project == project
        ]
        return out[:limit]


def _sample_report() -> CompanyBrainReport:
    entries = [
        CompanyBrainEntry(
            entry_id="proc-refund-1",
            kind="process",
            title="Refund Process",
            summary="How we issue refunds.",
            body="1. Verify order.\n2. Approve.\n3. Record in ledger.",
            owner="Support Ops",
            source_path="ops/refund.md",
            line=3,
            tags=["support", "refund"],
        ),
        CompanyBrainEntry(
            entry_id="pol-security-1",
            kind="policy",
            title="No Customer Data in External Tools",
            summary="Customer data must never be pasted into external tools.",
            source_path="ops/security.md",
            line=12,
            tags=["security"],
        ),
        CompanyBrainEntry(
            entry_id="dec-stack-1",
            kind="decision",
            title="Adopt FastAPI",
            summary="We standardize on FastAPI for new HTTP services.",
            body="Considered Flask, Starlette directly.",
            source_path="adr/0001-fastapi.md",
            line=1,
            tags=["platform"],
        ),
        CompanyBrainEntry(
            entry_id="loop-onboarding-1",
            kind="open_loop",
            title="Onboarding checklist incomplete",
            summary="Doc still missing the offboarding section.",
            source_path="ops/onboarding.md",
            line=42,
        ),
    ]
    return CompanyBrainReport(
        company="acme",
        summary=CompanyBrainSummary(
            source_root="/tmp",
            source_count=3,
            entry_counts={"process": 1, "policy": 1, "decision": 1, "open_loop": 1},
            skill_count=0,
        ),
        operating_map=entries,
    )


def _adapter() -> tuple[CompanyBrainAdapter, _FakeMemoryStore, _FakeCatalog]:
    store = _FakeMemoryStore()
    workspace = CompanyBrainWorkspaceConfig(
        workspace_id="acme",
        name="Acme",
        root_path="/tmp/acme",
        sensitivity_floor=SensitivityLevel.INTERNAL,
    )
    adapter = CompanyBrainAdapter(
        workspace,
        memory_store=store,
        memory_retriever=object(),  # unused by the mirror path
    )
    catalog = _FakeCatalog()
    # Override the lazy catalog accessor with our fake.
    adapter.decision_catalog = lambda: catalog  # type: ignore[assignment]
    return adapter, store, catalog


class TestMirrorReport:
    def test_mirror_ingests_each_entry(self):
        adapter, store, _catalog = _adapter()
        report = _sample_report()
        result = mirror_report_to_workspace(report, adapter, record_decisions=False)
        assert result.entries_ingested == len(report.operating_map)
        assert result.workspace_id == "acme"
        assert result.dedup_hits == 0
        assert len(store.memories) == len(report.operating_map)

    def test_mirror_assigns_authority_by_kind(self):
        adapter, store, _catalog = _adapter()
        report = _sample_report()
        mirror_report_to_workspace(report, adapter, record_decisions=False)
        # Map each memory back to its CompanyBrainEntry kind via metadata.
        kinds_by_authority: dict[int, set[str]] = {}
        for mem in store.memories.values():
            kind = mem.metadata["company_brain_kind"]
            kinds_by_authority.setdefault(mem.metadata["authority"], set()).add(kind)
        # policy entries should hit policy authority
        assert int(SourceAuthority.POLICY) in kinds_by_authority
        assert "policy" in kinds_by_authority[int(SourceAuthority.POLICY)]
        # decision entries should hit decision authority
        assert int(SourceAuthority.DECISION) in kinds_by_authority
        assert "decision" in kinds_by_authority[int(SourceAuthority.DECISION)]

    def test_mirror_records_decisions_when_enabled(self):
        adapter, _store, catalog = _adapter()
        report = _sample_report()
        result = mirror_report_to_workspace(report, adapter, record_decisions=True)
        assert result.decisions_recorded == 1
        assert len(catalog.upserts) == 1
        rec = catalog.upserts[0]
        assert rec.title == "Adopt FastAPI"
        assert rec.project == "acme"

    def test_mirror_skips_decisions_when_disabled(self):
        adapter, _store, catalog = _adapter()
        report = _sample_report()
        result = mirror_report_to_workspace(report, adapter, record_decisions=False)
        assert result.decisions_recorded == 0
        assert catalog.upserts == []

    def test_mirror_is_idempotent_on_dedup(self):
        adapter, store, _catalog = _adapter()
        report = _sample_report()
        first = mirror_report_to_workspace(report, adapter, record_decisions=False)
        second = mirror_report_to_workspace(report, adapter, record_decisions=False)
        assert first.entries_ingested == second.entries_ingested
        assert second.dedup_hits == len(report.operating_map)
        # Memory store still has just one copy per entry.
        assert len(store.memories) == len(report.operating_map)

    def test_mirror_swallows_bad_entries(self):
        adapter, store, _catalog = _adapter()
        good = CompanyBrainEntry(
            entry_id="good",
            kind="process",
            title="Good",
            summary="good summary",
            source_path="ops/good.md",
            line=1,
        )
        # Entry with empty content should surface as a skip, not blow up the run.
        empty = CompanyBrainEntry(
            entry_id="empty",
            kind="process",
            title="",
            summary="",
            body="",
            source_path="ops/empty.md",
            line=2,
        )
        report = CompanyBrainReport(
            summary=CompanyBrainSummary(source_root="/tmp"),
            operating_map=[good, empty],
        )
        result = mirror_report_to_workspace(report, adapter, record_decisions=False)
        assert result.entries_ingested == 1
        assert "empty" in result.skipped
        assert len(store.memories) == 1
