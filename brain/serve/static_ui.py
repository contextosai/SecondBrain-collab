"""Static asset and SPA fallback wiring for the local command center."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles


ROOT_ASSET_NAMES = {"favicon.png", "secondbrain-logo-256.png"}


def should_fallback_to_spa(client_path: str) -> bool:
    normalized = client_path.strip("/")
    if not normalized:
        return True

    ui_routes = {
        "agent",
        "agents",
        "automations",
        "today",
        "conversations",
        "context-packs",
        "knowledge",
        "cognition",
        "actions",
        "quality",
        "memory",
        "settings",
        "runner",
        "chat",
        "search",
        "runs",
        "approvals",
        "operations",
        "work",
        "wiki",
    }
    if normalized in ui_routes:
        return True

    if Path(normalized).suffix:
        return False

    chat_api_prefixes = ("chat/sessions", "chat/approvals", "chat/send")
    if any(normalized.startswith(prefix) for prefix in chat_api_prefixes):
        return False

    exact_api_routes = {
        "search",
        "runs",
        "approvals",
        "automations",
        "integrations",
        "snapshot",
        "dashboard",
        "health",
        "quality",
        "version",
        "stream-events",
    }
    if normalized in exact_api_routes:
        return False

    api_prefixes = (
        "api/",
        "assets/",
        "cli/",
        "chat/",
        "traces/",
        "snapshot/",
        "static/",
        "ui/",
        "quality/",
        "home/",
        "wiki/",
        "docs-site/",
        "cognition/",
    )
    if normalized == "docs-site":
        return False
    return not normalized.startswith(api_prefixes)


def should_serve_spa_document(request: Request) -> bool:
    if request.method.upper() not in {"GET", "HEAD"}:
        return False
    accept = request.headers.get("accept", "").lower()
    if "text/html" not in accept:
        return False
    return should_fallback_to_spa(request.url.path)


def apply_spa_security_headers(response: HTMLResponse) -> HTMLResponse:
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: https:; "
        "connect-src 'self' ws: wss:",
    )
    return response


def mount_static_ui(app: FastAPI) -> None:
    static_dir = Path(__file__).parent / "static"
    if not static_dir.is_dir():
        return

    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    assets_dir = static_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    # MkDocs built site — mounted before the SPA catch-all
    docs_site_dir = Path(__file__).parent.parent.parent / "site"
    if docs_site_dir.is_dir():
        app.mount(
            "/docs-site", StaticFiles(directory=str(docs_site_dir), html=True), name="docs-site"
        )

    def index_response() -> HTMLResponse:
        index_path = static_dir / "index.html"
        if index_path.exists():
            return apply_spa_security_headers(HTMLResponse(index_path.read_text(encoding="utf-8")))
        return apply_spa_security_headers(
            HTMLResponse("<h1>SecondBrain</h1><p>Web UI not found.</p>", status_code=404)
        )

    def root_asset_response(asset_name: str) -> FileResponse:
        asset_path = static_dir / asset_name
        if asset_name not in ROOT_ASSET_NAMES or not asset_path.is_file():
            raise HTTPException(status_code=404, detail="Not found.")
        return FileResponse(asset_path)

    @app.get("/favicon.png", include_in_schema=False)
    def favicon() -> FileResponse:
        return root_asset_response("favicon.png")

    @app.get("/secondbrain-logo-256.png", include_in_schema=False)
    def secondbrain_logo() -> FileResponse:
        return root_asset_response("secondbrain-logo-256.png")

    @app.middleware("http")
    async def serve_spa_document_navigation(request: Request, call_next):
        if should_serve_spa_document(request):
            return index_response()
        return await call_next(request)

    @app.get("/", response_class=HTMLResponse)
    def web_ui() -> HTMLResponse:
        return index_response()

    @app.get("/{client_path:path}", response_class=HTMLResponse)
    def web_ui_fallback(client_path: str) -> HTMLResponse:
        if not should_fallback_to_spa(client_path):
            raise HTTPException(status_code=404, detail="Not found.")
        return index_response()
