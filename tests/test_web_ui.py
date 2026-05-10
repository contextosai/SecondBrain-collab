"""Tests for the Web UI static serving."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from brain.serve import create_serve_app
from brain.serve.api import create_serve_app as compat_create_serve_app

pytestmark = [pytest.mark.integration]


@pytest.fixture
def test_client(test_env):
    _ = test_env
    app = create_serve_app(auth_token=None, enforce_approvals=False)
    return TestClient(app)


class TestWebUI:
    def test_index_loads(self, test_client):
        resp = test_client.get("/")
        assert resp.status_code == 200
        assert "SecondBrain Command Center" in resp.text
        assert "text/html" in resp.headers.get("content-type", "")

    def test_spa_fallback_loads_index_for_client_route(self, test_client):
        resp = test_client.get("/chat")
        assert resp.status_code == 200
        assert "SecondBrain Command Center" in resp.text

    def test_spa_document_navigation_wins_for_api_route_collision(self, test_env):
        _ = test_env
        app = create_serve_app(auth_token="test-token", enforce_approvals=True)
        client = TestClient(app)

        page = client.get("/approvals", headers={"accept": "text/html"})
        assert page.status_code == 200
        assert "SecondBrain Command Center" in page.text
        assert page.headers["x-content-type-options"] == "nosniff"

        api_without_auth = client.get("/approvals")
        assert api_without_auth.status_code == 401

        api_with_auth = client.get("/approvals", headers={"Authorization": "Bearer test-token"})
        assert api_with_auth.status_code == 200
        assert "approvals" in api_with_auth.json()

    def test_actual_built_assets_load(self, test_client):
        index = test_client.get("/").text
        asset_paths = re.findall(r'/(assets/[^"\']+)', index)
        assert asset_paths
        for path in asset_paths:
            resp = test_client.get(f"/{path}")
            assert resp.status_code == 200

    def test_root_image_assets_load_as_images(self, test_client):
        for path in ("/favicon.png", "/secondbrain-logo-256.png"):
            resp = test_client.get(path)
            assert resp.status_code == 200
            assert resp.headers["content-type"] == "image/png"
            assert resp.content.startswith(b"\x89PNG")

    def test_unknown_file_path_does_not_spa_fallback(self, test_client):
        resp = test_client.get("/missing-logo.png", headers={"accept": "text/html"})
        assert resp.status_code == 404
        assert "SecondBrain Command Center" not in resp.text

    def test_health_still_works(self, test_client):
        resp = test_client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"


class TestStaticFilesExist:
    def test_static_dir_exists(self):
        static = Path(__file__).resolve().parent.parent / "brain" / "serve" / "static"
        assert static.is_dir()

    def test_index_html_exists(self):
        index = Path(__file__).resolve().parent.parent / "brain" / "serve" / "static" / "index.html"
        assert index.is_file()
        content = index.read_text()
        assert "<!doctype html>" in content.lower()

    def test_hashed_asset_bundle_exists(self):
        assets_dir = (
            Path(__file__).resolve().parent.parent / "brain" / "serve" / "static" / "assets"
        )
        assert assets_dir.is_dir()
        assert any(path.suffix == ".js" for path in assets_dir.iterdir())
        assert any(path.suffix == ".css" for path in assets_dir.iterdir())


def test_create_serve_app_compat_import():
    assert create_serve_app is compat_create_serve_app
