"""Runtime health, cooldown, and warmup helpers for MCP servers."""

from __future__ import annotations

from datetime import datetime, timezone
import time

from .auth import auth_readiness
from .cache import get_runtime_state, update_runtime_state
from .models import RegisteredMCPServer, ServerRuntimeState


class MCPHealthMonitor:
    """Track transient MCP server health and cooldown in-process."""

    def can_execute(self, server: RegisteredMCPServer) -> tuple[bool, str]:
        state = get_runtime_state(server.server_id)
        now = time.time()
        if state.cooldown_until > now:
            remaining = int(max(1, state.cooldown_until - now))
            return False, f"server_cooldown_active:{remaining}s"
        return True, "healthy"

    def record_success(self, server: RegisteredMCPServer, *, latency_ms: int) -> ServerRuntimeState:
        return update_runtime_state(
            server.server_id,
            failure_count=0,
            cooldown_until=0.0,
            last_error="",
            last_latency_ms=latency_ms,
            last_success_ts=_now(),
        )

    def record_failure(self, server: RegisteredMCPServer, *, error: str) -> ServerRuntimeState:
        state = get_runtime_state(server.server_id)
        failure_count = state.failure_count + 1
        cooldown_until = state.cooldown_until
        if failure_count >= max(1, int(server.failure_threshold)):
            cooldown_until = time.time() + max(1, int(server.cooldown_seconds))
        return update_runtime_state(
            server.server_id,
            failure_count=failure_count,
            cooldown_until=cooldown_until,
            last_error=str(error),
            last_failure_ts=_now(),
        )

    def snapshot(self, server: RegisteredMCPServer) -> ServerRuntimeState:
        ready, _ = auth_readiness(server)
        state = get_runtime_state(server.server_id)
        if state.auth_ready == ready:
            return state
        return update_runtime_state(server.server_id, auth_ready=ready)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
