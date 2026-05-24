"""FastAPI app assembly for ``sb serve``."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from .routers import (
    a2a,
    approvals,
    automations,
    bridge as bridge_router,
    chat,
    cli,
    cognitive,
    company_brain as company_brain_router,
    content,
    context_packs,
    core,
    diagnostics,
    environments,
    improvement,
    inbound,
    integrations,
    mcp,
    memory,
    memory_api_v1,
    n8n,
    notifications,
    ops,
    quality,
    runs,
    sdk_agents,
    search,
    session_automations,
    sessions,
    snapshot,
    superpowers,
    trust,
    webhooks_github,
    wiki,
    work,
    workflow_automations,
    workforces,
    ws,
)
from .services import build_services
from .session_automation_runtime import SessionAutomationRuntime
from .static_ui import mount_static_ui
from .workflow_automation_runtime import WorkflowAutomationRuntime
from .ws_hub import get_hub
from brain.bridge import BridgeWorker
from brain.config import get_state_dir
from brain.runtime.heartbeat import HeartbeatRuntime
from brain.runtime.maintenance import MaintenanceRuntime


def create_serve_app(
    *,
    auth_token: str | None,
    enforce_approvals: bool = True,
    grpc_port: int | None = None,
) -> FastAPI:
    """Build the ``sb serve`` FastAPI app."""
    services = build_services(enforce_approvals=enforce_approvals)
    workflow_automation_runtime = WorkflowAutomationRuntime.from_env(
        settings=services.settings,
        event_log=services.event_log,
    )
    session_automation_runtime = SessionAutomationRuntime.from_env(
        services=services,
        event_log=services.event_log,
    )
    session_supervisor = services.session_supervisor
    heartbeat_runtime = HeartbeatRuntime(
        get_state_dir(),
        event_log=services.event_log,
    )
    maintenance_runtime = MaintenanceRuntime(
        get_state_dir(),
        event_log=services.event_log,
    )
    bridge_worker = BridgeWorker(
        get_state_dir(),
        event_log=services.event_log,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.workflow_automation_runtime = workflow_automation_runtime
        app.state.session_automation_runtime = session_automation_runtime
        app.state.heartbeat_runtime = heartbeat_runtime
        app.state.maintenance_runtime = maintenance_runtime
        app.state.bridge_worker = bridge_worker
        # Start the process-wide WS hub so emitters queued before the
        # server was up can start delivering now.
        import asyncio as _asyncio

        get_hub().start(_asyncio.get_running_loop())
        await heartbeat_runtime.start()
        await maintenance_runtime.start()
        await bridge_worker.start()
        await workflow_automation_runtime.start()
        await session_automation_runtime.start()
        if session_supervisor is not None:
            await session_supervisor.start()
        try:
            yield
        finally:
            if session_supervisor is not None:
                await session_supervisor.stop()
            await session_automation_runtime.stop()
            await workflow_automation_runtime.stop()
            await bridge_worker.stop()
            await maintenance_runtime.stop()
            await heartbeat_runtime.stop()
            try:
                await get_hub().stop()
            except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

    app = FastAPI(title="SecondBrain Local Daemon", version="0.1.0", lifespan=lifespan)

    # Structured logging + trace_id ContextVar. Idempotent; honours
    # ``SB_LOG_FORMAT=json`` for production aggregation. Mounted before
    # any router so every log line carries the trace_id of its request.
    try:
        from .logging_setup import TraceIdMiddleware, configure_logging

        configure_logging()
        app.add_middleware(TraceIdMiddleware)
    except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass

    # Prometheus /metrics — public, unauthenticated. Mount before middleware
    # so request instrumentation captures every route. Disable via
    # SB_METRICS_DISABLED=1 (e.g. tests that don't want the global registry
    # littered with instrumentation between runs).
    if os.environ.get("SB_METRICS_DISABLED", "").strip().lower() not in {"1", "true", "yes", "on"}:
        try:
            from .metrics import mount_metrics

            mount_metrics(app)
        except Exception:  # noqa: BLE001 — never block serve startup on metrics  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass

    # Multi-tenant workspace middleware. Mounted ONLY when SB_MULTI_TENANT=1 so
    # default behavior is byte-identical to single-tenant today.
    if os.environ.get("SB_MULTI_TENANT", "").strip().lower() in {"1", "true", "yes", "on"}:
        try:
            from brain.config import _base_state_dir
            from brain.workspaces.middleware import WorkspaceMiddleware
            from brain.workspaces.registry import WorkspaceRegistry

            registry_path = _base_state_dir() / "_registry.db"
            ws_registry = WorkspaceRegistry(registry_path)
            app.state.workspace_registry = ws_registry
            app.add_middleware(WorkspaceMiddleware, registry=ws_registry)
        except Exception:  # noqa: BLE001 — never block serve startup on a flag bug  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost", "http://127.0.0.1"],
        allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-SB-Token",
            "X-SB-Automation-Invoke",
            "X-Hub-Signature-256",
            "X-GitHub-Event",
            "X-GitHub-Delivery",
        ],
    )

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        is_docs = request.url.path.startswith("/docs-site")
        # Allow /docs-site to be embedded in our own iframe
        if not is_docs:
            response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net; "  # noqa: E501
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: https:; "
            "connect-src 'self' ws: wss:"
        )
        return response

    app.include_router(core.build_router(services, auth_token))
    app.include_router(a2a.build_router(services, auth_token))
    app.include_router(mcp.build_router(services, auth_token))
    app.include_router(cli.build_router(services, auth_token))
    app.include_router(cognitive.build_router(services, auth_token))
    app.include_router(content.build_router(services, auth_token))
    app.include_router(chat.build_router(services, auth_token))
    app.include_router(diagnostics.build_router(services, auth_token))
    app.include_router(environments.build_router(services, auth_token))
    app.include_router(improvement.build_router(services, auth_token))
    app.include_router(search.build_router(services, auth_token))
    app.include_router(sessions.build_router(services, auth_token))
    app.include_router(session_automations.build_router(services, auth_token))
    app.include_router(superpowers.build_router(services, auth_token))
    app.include_router(trust.build_router(services, auth_token))
    app.include_router(runs.build_router(services, auth_token))
    app.include_router(quality.build_router(services, auth_token))
    app.include_router(approvals.build_router(services, auth_token))
    app.include_router(automations.build_router(services, auth_token))
    app.include_router(integrations.build_router(services, auth_token))
    app.include_router(n8n.build_router(services, auth_token))
    app.include_router(context_packs.build_router(services, auth_token))
    app.include_router(company_brain_router.build_router(services, auth_token))
    app.include_router(memory.build_router(services, auth_token))
    app.include_router(memory_api_v1.build_router(services, auth_token))
    app.include_router(sdk_agents.build_router(services, auth_token))
    app.include_router(snapshot.build_router(services, auth_token))
    app.include_router(work.build_router(services, auth_token))
    app.include_router(workforces.build_router(services, auth_token))
    app.include_router(workflow_automations.build_router(services, auth_token))
    app.include_router(webhooks_github.build_router(services))
    app.include_router(inbound.build_router())
    app.include_router(bridge_router.build_router())
    app.include_router(wiki.build_router(services, auth_token))
    app.include_router(ws.build_router(services, auth_token))
    app.include_router(ops.build_router(services, auth_token))
    app.include_router(notifications.build_router(services, auth_token))
    mount_static_ui(app)

    app.state.services = services
    app.state.settings = services.settings
    app.state.command_nodes = services.command_nodes
    app.state.schema = services.schema_payload
    app.state.workflow_automation_runtime = workflow_automation_runtime
    app.state.session_automation_runtime = session_automation_runtime
    app.state.session_supervisor = session_supervisor
    app.state.a2a_grpc_port = grpc_port
    return app
