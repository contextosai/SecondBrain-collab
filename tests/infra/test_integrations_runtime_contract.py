"""Integration sync contract behavior tests."""

from __future__ import annotations

from brain.config import get_settings
from brain.integrations import IntegrationService, IntegrationStore
from brain.kernel import RunContext
from brain.state import EventLog, FileHashStore, run_migrations


def _build_service() -> IntegrationService:
    settings = get_settings()
    store = IntegrationStore(settings.paths.db_path)
    return IntegrationService(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        file_hash_store=FileHashStore(settings.paths.db_path),
        store=store,
        vector_store=None,
    )


def test_integration_sync_with_context_returns_contract_on_success(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    inbox = settings.paths.vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "note.md").write_text("# hello\n\ncontract test", encoding="utf-8")

    service = _build_service()
    record = service.add_inbox_integration(
        name="inbox_contract_sync",
        path="01_inbox",
        status="active",
    )
    result = service.sync_with_context(
        identifier=record.integration_id,
        run_context=RunContext(
            session_id="sess_integration_contract",
            actor="agent",
            permission_mode="ask",
            trace_id="trace_integration_contract",
        ),
        dry_run=True,
        trigger="test.integration.contract",
    )

    assert result.status == "ok"
    assert result.error is None
    assert result.output.get("status") == "dry_run"
    assert result.telemetry.get("trace_id") == "trace_integration_contract"
    assert result.artifacts
    assert result.citations


def test_integration_sync_with_context_returns_error_contract(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    service = _build_service()

    result = service.sync_with_context(
        identifier="missing_integration",
        run_context=RunContext(
            session_id="sess_integration_missing",
            actor="agent",
            permission_mode="ask",
            trace_id="trace_integration_missing",
        ),
        dry_run=True,
        trigger="test.integration.contract",
    )

    assert result.status == "error"
    assert result.error is not None
    assert result.output.get("error_code") == "TOOL_EXECUTION_FAILED"
    assert result.telemetry.get("trace_id") == "trace_integration_missing"


def test_integration_test_with_context_returns_contract_on_success(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    inbox = settings.paths.vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "test_note.md").write_text("# hello\n\nintegration test", encoding="utf-8")

    service = _build_service()
    record = service.add_inbox_integration(
        name="inbox_contract_test",
        path="01_inbox",
        status="active",
    )
    result = service.test_with_context(
        identifier=record.integration_id,
        run_context=RunContext(
            session_id="sess_integration_test_contract",
            actor="agent",
            permission_mode="ask",
            trace_id="trace_integration_test_contract",
        ),
        skip_sync=False,
    )

    assert result.status == "ok"
    assert result.error is None
    assert bool(result.output.get("ok")) is True
    assert result.telemetry.get("trace_id") == "trace_integration_test_contract"


def test_integration_test_with_context_reports_check_failures(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    service = _build_service()
    record = service.add_inbox_integration(
        name="inbox_contract_test_fail",
        path="01_inbox/missing_contract_test",
        status="active",
    )
    result = service.test_with_context(
        identifier=record.integration_id,
        run_context=RunContext(
            session_id="sess_integration_test_fail_contract",
            actor="agent",
            permission_mode="ask",
            trace_id="trace_integration_test_fail_contract",
        ),
        skip_sync=True,
    )

    assert result.status == "ok"
    assert result.error is None
    assert bool(result.output.get("ok")) is False
    checks = result.output.get("checks", [])
    check_names = {str(item.get("name", "")): bool(item.get("ok")) for item in checks}
    assert check_names.get("source_exists") is False
