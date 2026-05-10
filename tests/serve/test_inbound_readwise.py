"""POST /inbound/readwise — accepts Readwise export-style payloads."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.integration]


@pytest.fixture
def client(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SB_CHANNEL_TOKEN", "test-token")
    monkeypatch.setenv("SB_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("SB_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "vault").mkdir()
    (tmp_path / "state").mkdir()

    # Reset cached settings so the new vault path is honoured.
    from brain.config import reset_settings

    reset_settings()

    from brain.serve.routers import inbound

    app = FastAPI()
    app.include_router(inbound.build_router())
    yield TestClient(app), tmp_path
    reset_settings()


def test_readwise_endpoint_writes_highlight_files(client):
    client_obj, tmp_path = client
    payload = {
        "books": [
            {
                "title": "Test Book",
                "author": "Jane Doe",
                "category": "books",
                "highlights": [
                    {
                        "id": 1,
                        "text": "First highlight from the book.",
                        "note": "important",
                        "location": 42,
                        "highlighted_at": "2026-05-09T12:00:00Z",
                    },
                    {
                        "id": 2,
                        "text": "Second highlight, also worth keeping.",
                        "location": 88,
                        "highlighted_at": "2026-05-10T12:00:00Z",
                    },
                ],
            }
        ]
    }
    response = client_obj.post(
        "/inbound/readwise",
        json=payload,
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["data"]["highlights_added"] == 2
    assert body["data"]["books"][0]["slug"] == "test-book"

    book_dir = tmp_path / "vault" / "00_inbox" / "readwise" / "test-book"
    assert book_dir.exists()
    files = sorted(p.name for p in book_dir.glob("*.md"))
    # Per-highlight notes plus a generated index page that the wikilinks
    # in each highlight resolve against.
    assert files == ["1.md", "2.md", "index.md"]

    body1 = (book_dir / "1.md").read_text(encoding="utf-8")
    assert "source: readwise" in body1
    assert "First highlight" in body1
    assert "important" in body1
    # Obsidian niceties added in the gap-fix pass.
    assert "tags:" in body1 and "readwise" in body1
    assert "[[readwise/test-book/index|Test Book]]" in body1

    index_body = (book_dir / "index.md").read_text(encoding="utf-8")
    assert "type: readwise-book" in index_body
    assert "# Test Book" in index_body


def test_readwise_endpoint_requires_token(client):
    client_obj, _ = client
    response = client_obj.post(
        "/inbound/readwise",
        json={"books": []},
    )
    assert response.status_code == 401


def test_readwise_endpoint_400_on_empty_books(client):
    client_obj, _ = client
    response = client_obj.post(
        "/inbound/readwise",
        json={"books": []},
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 400


def test_inbound_health_lists_readwise_endpoint():
    from brain.serve.routers import inbound

    os.environ["SB_CHANNEL_TOKEN"] = "x"
    app = FastAPI()
    app.include_router(inbound.build_router())
    response = TestClient(app).get("/inbound/health")
    assert response.status_code == 200
    assert "/readwise" in response.json()["endpoints"]
