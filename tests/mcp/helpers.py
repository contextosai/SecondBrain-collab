from __future__ import annotations

from typer.testing import CliRunner

from brain.config import get_settings
from brain.mcp import MCPService
from brain.state import EventLog, run_migrations


runner = CliRunner()


def settings():
    return get_settings()


def migrated_settings():
    configured = get_settings()
    run_migrations(configured.paths.db_path)
    return configured


def event_log(configured=None) -> EventLog:
    configured = configured or settings()
    return EventLog(configured.paths.db_path)


def mcp_service(configured=None, *, migrate: bool = False, **kwargs) -> MCPService:
    configured = configured or (migrated_settings() if migrate else settings())
    if migrate:
        run_migrations(configured.paths.db_path)
    kwargs.setdefault("event_log", event_log(configured))
    return MCPService(configured, **kwargs)
