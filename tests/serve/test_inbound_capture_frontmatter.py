"""POST /inbound/ingest with raw text must wrap in Obsidian frontmatter."""

from __future__ import annotations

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
    from brain.config import reset_settings

    reset_settings()

    from brain.serve.routers import inbound

    app = FastAPI()
    app.include_router(inbound.build_router())
    yield TestClient(app), tmp_path
    reset_settings()


def test_raw_text_capture_gets_frontmatter(client):
    client_obj, tmp_path = client
    response = client_obj.post(
        "/inbound/ingest",
        json={
            "text": "platform readiness review notes",
            "filename": "telegram-42-7.md",
            "source": "telegram",
        },
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 200, response.text

    written = (tmp_path / "vault" / "00_inbox" / "telegram-42-7.md").read_text(
        encoding="utf-8"
    )
    assert written.startswith("---\n")
    assert "source: telegram" in written
    assert "type: capture" in written
    assert "tags: [capture, capture/telegram]" in written
    assert "platform readiness review notes" in written


def test_text_already_with_frontmatter_is_not_double_wrapped(client):
    client_obj, tmp_path = client
    body_with_frontmatter = "---\nsource: external\n---\n\nalready wrapped\n"
    response = client_obj.post(
        "/inbound/ingest",
        json={
            "text": body_with_frontmatter,
            "filename": "external.md",
            "source": "external",
        },
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 200
    written = (tmp_path / "vault" / "00_inbox" / "external.md").read_text(
        encoding="utf-8"
    )
    # Should be exactly the original body — no second `---` block prepended.
    assert written == body_with_frontmatter
    assert written.count("source:") == 1
