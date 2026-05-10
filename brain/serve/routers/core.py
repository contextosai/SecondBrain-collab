"""Core metadata and dashboard routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from brain.providers.model_catalog import list_provider_models
from brain.serve.chat_runtime import STREAM_EVENT_TYPES
from brain.serve.dashboard import render_dashboard

from ..auth import require_auth
from ..health import health_status_code, run_health_checks
from ..payloads import cognition_summary_payload, home_summary_payload, ui_bootstrap_payload
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    def health() -> JSONResponse:
        """Real liveness probe. Checks knowledge DB writable, vault dir
        readable, default vector backend (LanceDB) reachable. Returns
        200 ``status=ok|degraded`` or 503 ``status=unhealthy``.

        Backwards-compatible: ``response["status"] == "ok"`` is still the
        correct check for legacy callers expecting the simple shape.
        """
        payload = run_health_checks(services.settings)
        return JSONResponse(payload, status_code=health_status_code(payload))

    # Kubernetes-conventional alias. Same behaviour as /health.
    @router.get("/healthz")
    def healthz() -> JSONResponse:
        payload = run_health_checks(services.settings)
        return JSONResponse(payload, status_code=health_status_code(payload))

    @router.get("/version")
    def version(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return {
            "service": "sb-serve",
            "schema_version": services.schema_payload.get("schema_version"),
            "root_command": services.schema_payload.get("root_command"),
            "state_dir": str(services.settings.paths.state_dir),
        }

    @router.get("/ui/bootstrap")
    def ui_bootstrap(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return ui_bootstrap_payload(services, auth_token)

    @router.get("/stream-events")
    def stream_events(request: Request) -> dict[str, Any]:
        """Return the canonical list of SSE event types emitted by this server."""
        require_auth(request, auth_token)
        return {"event_types": STREAM_EVENT_TYPES}

    @router.get("/plugins/status")
    def plugins_status(request: Request) -> dict[str, Any]:
        """Return plugin manifest and connector status for the operator UI."""
        require_auth(request, auth_token)
        from brain.connectors.teams import teams_status_snapshot
        from brain.connectors.teams_bot import bot_app_credentials
        from brain.gateway.config import load_gateway_config
        from brain.plugins import PluginStateStore, get_default_plugin_registry

        registry = get_default_plugin_registry()
        store = PluginStateStore(settings=services.settings)
        plugins = []
        for manifest in registry.list():
            row = manifest.to_dict()
            row["enabled"] = store.is_enabled(manifest)
            plugins.append(row)
        teams_gateway = load_gateway_config().channels.teams
        return {
            "plugins": plugins,
            "count": len(plugins),
            "connectors": {
                "teams": teams_status_snapshot(services.settings),
                "teams_gateway": {
                    "enabled": bool(teams_gateway.enabled),
                    "host": teams_gateway.host,
                    "port": teams_gateway.port,
                    "path": teams_gateway.path,
                    "auth_mode": teams_gateway.auth_mode,
                    "bot_app_configured": bool(all(bot_app_credentials(services.settings))),
                    "ready": bool(
                        teams_gateway.enabled
                        and (
                            teams_gateway.auth_mode == "none"
                            or bool(teams_gateway.auth_token)
                            or bool(teams_gateway.trusted_proxies)
                        )
                    ),
                },
            },
        }

    @router.get("/providers/models")
    def provider_models(
        request: Request,
        provider: str = Query(..., min_length=1),
        include_non_chat: bool = False,
        current_model: str = "",
    ) -> dict[str, Any]:
        """Return an on-demand model catalog for a provider.

        This route intentionally stays out of ``/ui/bootstrap`` so UI startup
        never blocks on live provider APIs or local daemon discovery.
        """
        require_auth(request, auth_token)
        catalog = list_provider_models(
            provider,
            current_model=current_model or None,
            include_non_chat=include_non_chat,
            timeout_s=8,
        )
        return catalog.to_dict()

    @router.get("/home/summary")
    def home_summary(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return home_summary_payload(services, auth_token)

    @router.get("/cognition/summary")
    def cognition_summary(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return cognition_summary_payload(services)

    @router.get("/dashboard", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        require_auth(request, auth_token)
        recent_events = services.observation_store.list_events(limit=30)
        recent_tool_calls = services.observation_store.list_tool_calls(limit=30)
        html_content = render_dashboard(
            settings=services.settings,
            events=recent_events,
            tool_calls=recent_tool_calls,
            db_path=(
                services.settings.paths.runtime_db_path
                if hasattr(services.settings.paths, "runtime_db_path")
                else None
            ),
        )
        return HTMLResponse(content=html_content)

    return router
