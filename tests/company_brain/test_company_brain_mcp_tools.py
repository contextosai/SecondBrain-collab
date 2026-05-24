"""Unit tests for the new Company Brain MCP-facing adapter methods.

Covers:

* ``answer`` (grounded + fast modes)
* ``get_skill`` and ``validate_skill``
* ``record_feedback``
* ``find_open_loops``
* ``resolve_entity``
* ``audit_trace`` plus event emission from existing write paths
* extended ``run_skill`` signature (skill_id resolution)

The same fakes used by ``test_company_brain_substrate.py`` are extended here
with a feedback store double and an event log double so the tests stay
hermetic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from brain.company_brain.adapters import CompanyBrainAdapter
from brain.company_brain.policies import SensitivityLevel
from brain.company_brain.workspace import CompanyBrainWorkspaceConfig
from brain.memory.models import LongTermMemory, MemorySearchResult, SourceEvidenceUnit


# ── fakes ─────────────────────────────────────────────────────────────────


@dataclass
class _FakeMemoryStore:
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

    def ltm_list(
        self,
        category: str | None = None,
        status: str | None = None,
        sort: str = "importance",
        limit: int = 200,
        *,
        filter: dict[str, Any] | None = None,
        metadata_filter: dict[str, Any] | None = None,
    ) -> list[LongTermMemory]:
        out: list[LongTermMemory] = []
        for mem in self.memories.values():
            if category and mem.category != category:
                continue
            if status and mem.status != status:
                continue
            if metadata_filter:
                ok = all(mem.metadata.get(k) == v for k, v in metadata_filter.items())
                if not ok:
                    continue
            out.append(mem)
        return out[: max(1, int(limit))]


@dataclass
class _FakeRetriever:
    store: _FakeMemoryStore

    def search(
        self,
        query: str,
        *,
        top_k: int = 12,
        category: str | None = None,
        fusion: str = "rrf",
    ) -> list[MemorySearchResult]:
        return [
            MemorySearchResult(
                memory_id=mem.memory_id,
                score=0.5,
                source="fake",
                content=mem.content,
                category=mem.category,
                status=mem.status,
                reason="fake hit",
            )
            for mem in self.store.memories.values()
        ]


@dataclass
class _FakeFeedbackStore:
    rows: list[Any] = field(default_factory=list)

    def add(self, record):  # noqa: ANN001 — duck-typed FeedbackRecord
        from dataclasses import replace

        # Mimic FeedbackStore.add: assigns feedback_id if blank.
        if not record.feedback_id:
            record = replace(record, feedback_id=f"fb_test_{len(self.rows) + 1}")
        self.rows.append(record)
        return record


@dataclass
class _FakeEventLog:
    events: list[dict[str, Any]] = field(default_factory=list)

    def log_event(
        self,
        *,
        event_type: str,
        actor: str,
        session_id: str | None = None,
        inputs: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
        status: str = "completed",
        latency_ms: int = 0,
        trace_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        eid = f"evt_test_{len(self.events) + 1}"
        self.events.append(
            {
                "event_id": eid,
                "event_type": event_type,
                "actor": actor,
                "session_id": session_id,
                "inputs_json": inputs,
                "outputs_json": outputs,
                "status": status,
                "metadata_json": metadata,
            }
        )
        return eid

    def list_events(
        self,
        *,
        limit: int = 25,
        event_type: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
        trace_id: str | None = None,
    ) -> list[dict]:
        out = []
        for event in self.events:
            if event_type and event["event_type"] != event_type:
                continue
            if session_id and event["session_id"] != session_id:
                continue
            out.append(event)
        return list(reversed(out))[: max(1, int(limit))]

    def list_tool_calls(self, **kwargs) -> list[dict]:  # noqa: ANN003
        return []


def _make_adapter(
    ws_id: str = "acme",
    *,
    root_path: str = "/tmp/acme",
    tmp_state: Path | None = None,
) -> tuple[CompanyBrainAdapter, _FakeMemoryStore, _FakeEventLog, _FakeFeedbackStore]:
    store = _FakeMemoryStore()
    retriever = _FakeRetriever(store)
    event_log = _FakeEventLog()
    feedback = _FakeFeedbackStore()
    workspace = CompanyBrainWorkspaceConfig(
        workspace_id=ws_id,
        name="Acme",
        root_path=root_path,
        sensitivity_floor=SensitivityLevel.INTERNAL,
    )
    adapter = CompanyBrainAdapter(
        workspace,
        state_dir=tmp_state,
        memory_store=store,
        memory_retriever=retriever,
        event_log=event_log,
        feedback_store=feedback,
    )
    return adapter, store, event_log, feedback


# ── answer ────────────────────────────────────────────────────────────────


class TestAdapterAnswer:
    def test_fast_mode_returns_evidence_without_grounded_loop(self):
        adapter, _store, _log, _fb = _make_adapter()
        adapter.ingest_source(
            source_ref="docs/auth.md",
            source_kind="doc",
            content="We mint short-lived JWTs per workspace.",
        )
        out = adapter.answer("how do we auth?", mode="fast", top_k=3)
        assert out.mode == "fast"
        assert "JWT" in out.answer or "jwt" in out.answer.lower()
        assert out.workspace_id == "acme"
        assert out.trajectory_id == ""
        assert len(out.citations) >= 1

    def test_grounded_mode_returns_trajectory(self, monkeypatch):
        adapter, _store, _log, _fb = _make_adapter()
        adapter.ingest_source(
            source_ref="docs/auth.md",
            source_kind="doc",
            content="JWT tokens expire in 5 minutes.",
        )
        out = adapter.answer("token lifetime?", mode="grounded", top_k=3, max_steps=2)
        assert out.mode == "grounded"
        assert out.workspace_id == "acme"
        # GroundedEnvironment always assigns a trajectory_id.
        assert out.trajectory_id
        assert out.steps > 0

    def test_invalid_mode_raises(self):
        adapter, _store, _log, _fb = _make_adapter()
        with pytest.raises(ValueError):
            adapter.answer("anything", mode="lazy")


# ── get_skill / validate_skill ───────────────────────────────────────────


class TestAdapterSkills:
    def _seed_skill(self, adapter: CompanyBrainAdapter, skill_id: str, body: str) -> Path:
        slug = "skill-" + skill_id.replace(".", "-").replace("_", "-")
        # Mirror _skill_slug exactly.
        from brain.company_brain.adapters import _skill_slug

        slug = _skill_slug(skill_id)
        target_dir = adapter.skills_root() / slug
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / "SKILL.md"
        target.write_text(body, encoding="utf-8")
        return target

    def test_get_skill_returns_none_when_missing(self, tmp_path: Path):
        adapter, _store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        assert adapter.get_skill("nonexistent.skill") is None

    def test_get_skill_returns_content(self, tmp_path: Path):
        adapter, _store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        self._seed_skill(adapter, "my.skill", "# My Skill\nbody")
        result = adapter.get_skill("my.skill")
        assert result is not None
        assert result["found"] is True if "found" in result else True
        assert "My Skill" in result["content"]
        assert result["skill_id"] == "my.skill"

    def test_validate_skill_reports_missing_file(self, tmp_path: Path):
        adapter, _store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        result = adapter.validate_skill("not-a-skill")
        assert result["ok"] is False
        assert result["errors"]
        assert "not found" in result["errors"][0].lower()

    def test_validate_skill_reports_load_errors(self, tmp_path: Path):
        adapter, _store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        path = tmp_path / "bad.yaml"
        # Missing the required `name` field — load_agent_from_yaml raises.
        path.write_text("description: nameless agent\n", encoding="utf-8")
        result = adapter.validate_skill(str(path))
        assert result["ok"] is False
        assert result["errors"]

    def test_validate_skill_accepts_minimal_agent_yaml(self, tmp_path: Path):
        adapter, _store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        path = tmp_path / "agent.yaml"
        path.write_text("name: hello\ninstructions: be helpful\n", encoding="utf-8")
        result = adapter.validate_skill(str(path))
        assert result["ok"] is True
        assert result["entry"] == "hello"
        assert "hello" in result["agents"]


# ── record_feedback ──────────────────────────────────────────────────────


class TestAdapterFeedback:
    def test_record_feedback_persists_and_audits(self, tmp_path: Path):
        adapter, _store, log, fb = _make_adapter(tmp_state=tmp_path)
        payload = adapter.record_feedback(
            feedback_type="correction",
            context_summary="Search returned old policy",
            correction="Use the 2026-05 policy",
            session_id="sess-1",
        )
        assert payload["feedback_id"].startswith("fb_")
        assert payload["metadata"]["workspace_id"] == "acme"
        assert payload["metadata"]["tenant"] == "company_brain"
        assert len(fb.rows) == 1
        # Audit event emitted.
        assert any(e["event_type"] == "company_brain.record_feedback" for e in log.events)


# ── find_open_loops ──────────────────────────────────────────────────────


class TestAdapterOpenLoops:
    def test_scans_vault_root(self, tmp_path: Path):
        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / "notes.md").write_text(
            "# Notes\n\nTODO: wire up retries\n- [ ] write doc\n",
            encoding="utf-8",
        )
        adapter, _store, _log, _fb = _make_adapter(root_path=str(vault), tmp_state=tmp_path)
        items = adapter.find_open_loops(limit=10, include_memories=False)
        kinds = {item["kind"] for item in items}
        assert "TODO" in kinds
        assert "TASK" in kinds

    def test_includes_memory_open_loops(self, tmp_path: Path):
        adapter, store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        store.memories["ltm_loop_1"] = LongTermMemory(
            memory_id="ltm_loop_1",
            status="active",
            category="open_loop",
            content="follow up with platform on token rotation",
            content_hash="hash-loop-1",
            importance=0.8,
            metadata={"workspace_id": "acme", "tenant": "company_brain"},
        )
        items = adapter.find_open_loops(limit=10, include_memories=True)
        assert any(item.get("kind") == "MEMORY" for item in items)


# ── resolve_entity ───────────────────────────────────────────────────────


class TestAdapterResolveEntity:
    def test_returns_memory_matches(self, tmp_path: Path):
        adapter, store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        store.memories["ltm_e1"] = LongTermMemory(
            memory_id="ltm_e1",
            status="active",
            category="knowledge",
            content="Project Atlas runs the auth migration",
            content_hash="hash-atlas",
            importance=0.7,
            entities=["Atlas", "auth-team"],
            metadata={"workspace_id": "acme", "tenant": "company_brain"},
        )
        matches = adapter.resolve_entity("Atlas", limit=5)
        assert matches
        assert any(m.source == "memory" and m.memory_id == "ltm_e1" for m in matches)

    def test_empty_query_returns_empty(self, tmp_path: Path):
        adapter, _store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        assert adapter.resolve_entity("   ") == []


# ── audit_trace + write-path event emission ──────────────────────────────


class TestAdapterAuditTrace:
    def test_ingest_emits_workspace_scoped_event(self, tmp_path: Path):
        adapter, _store, log, _fb = _make_adapter(tmp_state=tmp_path)
        adapter.ingest_source(
            source_ref="docs/a.md",
            source_kind="doc",
            content="hello",
        )
        events = [e for e in log.events if e["event_type"] == "company_brain.ingest"]
        assert events
        assert events[0]["session_id"] == "acme"
        assert events[0]["metadata_json"]["workspace_id"] == "acme"

    def test_audit_trace_filters_by_workspace(self, tmp_path: Path):
        adapter, _store, log, _fb = _make_adapter(tmp_state=tmp_path)
        # Plant an event for another workspace; audit_trace must skip it.
        log.events.append(
            {
                "event_id": "evt_other",
                "event_type": "company_brain.ingest",
                "actor": "company_brain",
                "session_id": "globex",
                "inputs_json": None,
                "outputs_json": None,
                "status": "completed",
                "metadata_json": {"workspace_id": "globex"},
            }
        )
        adapter.ingest_source(source_ref="docs/a.md", source_kind="doc", content="x")
        trace = adapter.audit_trace(limit=10)
        assert trace["workspace_id"] == "acme"
        for ev in trace["events"]:
            assert ev["session_id"] == "acme"

    def test_audit_trace_event_type_filter(self, tmp_path: Path):
        adapter, _store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        adapter.ingest_source(source_ref="docs/a.md", source_kind="doc", content="hello")
        trace = adapter.audit_trace(
            limit=10,
            event_type="company_brain.record_decision",
        )
        assert trace["events"] == []


# ── run_skill ────────────────────────────────────────────────────────────


class TestAdapterRunSkill:
    def test_requires_skill_id_or_path(self, tmp_path: Path):
        adapter, _store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        with pytest.raises(ValueError):
            adapter.run_skill(prompt="hello")

    def test_missing_yaml_raises_filenotfound(self, tmp_path: Path):
        adapter, _store, _log, _fb = _make_adapter(tmp_state=tmp_path)
        with pytest.raises(FileNotFoundError):
            adapter.run_skill(prompt="hi", skill_id="nope")
