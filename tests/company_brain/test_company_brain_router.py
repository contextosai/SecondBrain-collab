"""FastAPI router smoke tests for Company Brain.

These tests bypass the full ``create_serve_app`` bootstrap and exercise just
:func:`brain.serve.routers.company_brain.build_router` against an in-memory
:class:`FastAPI`. Adapter backends are patched so the tests are hermetic — no
real ``MemoryStore`` or ``DecisionCatalog`` is required.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.company_brain.adapters import CompanyBrainAdapter
from brain.company_brain.policies import SensitivityLevel
from brain.company_brain.workspace import (
    CompanyBrainWorkspaceRegistry,
)
from brain.memory.models import LongTermMemory, SourceEvidenceUnit
from brain.serve.routers.company_brain import build_router


@dataclass
class _FakeMemoryStore:
    evidence: dict[str, SourceEvidenceUnit] = field(default_factory=dict)
    memories: dict[str, LongTermMemory] = field(default_factory=dict)
    _counter: int = 0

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
        self._counter += 1
        memory_id = mem.memory_id or f"ltm_{self._counter:04d}"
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
class _FakeRetriever:
    store: _FakeMemoryStore

    def search(self, query: str, **kwargs: Any) -> list[Any]:
        from brain.memory.models import MemorySearchResult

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


class _StubServices:
    """Minimal stand-in for :class:`ServeServices`."""

    def __init__(self, state_dir: Path):
        @dataclass
        class _Paths:
            state_dir: Path

        @dataclass
        class _Settings:
            paths: _Paths

        self.settings = _Settings(paths=_Paths(state_dir=state_dir))


@pytest.fixture
def client(tmp_path: Path):
    """Build a fresh FastAPI + router + patched adapter per test."""
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    services = _StubServices(state_dir)

    store = _FakeMemoryStore()
    retriever = _FakeRetriever(store)

    def _fake_for_workspace(workspace_id: str, *, state_dir: Any = None) -> CompanyBrainAdapter:
        registry = CompanyBrainWorkspaceRegistry(state_dir)
        ws = registry.get(workspace_id)
        if ws is None:
            raise KeyError(f"Unknown Company Brain workspace: {workspace_id!r}")
        return CompanyBrainAdapter(
            ws,
            memory_store=store,
            memory_retriever=retriever,
        )

    with patch.object(
        CompanyBrainAdapter,
        "for_workspace",
        staticmethod(_fake_for_workspace),
    ):
        app = FastAPI()
        app.include_router(build_router(services, auth_token=None))
        with TestClient(app) as client:
            client._state_dir = state_dir  # type: ignore[attr-defined]
            client._store = store  # type: ignore[attr-defined]
            yield client


# ── workspace endpoints ──────────────────────────────────────────────────


class TestWorkspaceRoutes:
    def test_upsert_list_remove_roundtrip(self, client: TestClient):
        response = client.post(
            "/company-brain/workspaces",
            json={
                "workspace_id": "acme",
                "name": "Acme",
                "root_path": "/tmp/acme",
                "connectors": ["file"],
                "sensitivity_floor": int(SensitivityLevel.INTERNAL),
                "owner": "@platform",
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["workspace"]["workspace_id"] == "acme"

        # List shows it.
        listed = client.get("/company-brain/workspaces").json()
        assert any(ws["workspace_id"] == "acme" for ws in listed["workspaces"])

        # Remove it.
        removed = client.delete("/company-brain/workspaces/acme").json()
        assert removed == {"removed": True, "workspace_id": "acme"}

        # 404 on missing.
        missing = client.delete("/company-brain/workspaces/acme")
        assert missing.status_code == 404

    def test_invalid_workspace_id_rejected(self, client: TestClient):
        response = client.post(
            "/company-brain/workspaces",
            json={
                "workspace_id": "Bad Id!",
                "name": "Bad",
                "root_path": "/tmp",
            },
        )
        assert response.status_code == 400


# ── ingest + search ──────────────────────────────────────────────────────


def _create_workspace(client: TestClient) -> None:
    response = client.post(
        "/company-brain/workspaces",
        json={
            "workspace_id": "acme",
            "name": "Acme",
            "root_path": "/tmp/acme",
            "connectors": ["file"],
            "sensitivity_floor": int(SensitivityLevel.INTERNAL),
        },
    )
    assert response.status_code == 200


class TestIngestSearchRoutes:
    def test_ingest_then_search(self, client: TestClient):
        _create_workspace(client)
        ingest = client.post(
            "/company-brain/ingest",
            json={
                "workspace_id": "acme",
                "source_ref": "adr/0001.md",
                "source_kind": "adr",
                "content": "DECISION: we use FastAPI for new HTTP services.",
                "anchor": "adr/0001.md#decision",
            },
        ).json()
        assert ingest["safe"] is True
        assert ingest["authority_label"] == "adr"

        search = client.post(
            "/company-brain/search",
            json={"workspace_id": "acme", "query": "FastAPI", "top_k": 5},
        ).json()
        assert search["hits"], "expected at least one hit"
        assert search["hits"][0]["authority_label"] == "adr"

    def test_ingest_empty_content_returns_400(self, client: TestClient):
        _create_workspace(client)
        response = client.post(
            "/company-brain/ingest",
            json={
                "workspace_id": "acme",
                "source_ref": "doc/empty.md",
                "source_kind": "doc",
                "content": "   \n   ",
            },
        )
        assert response.status_code == 400

    def test_unknown_workspace_returns_404(self, client: TestClient):
        response = client.post(
            "/company-brain/ingest",
            json={
                "workspace_id": "nope",
                "source_ref": "x",
                "source_kind": "doc",
                "content": "hello",
            },
        )
        assert response.status_code == 404
