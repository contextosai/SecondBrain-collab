"""Integration automation service (initial inbox integration support)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

from brain.adapters.mcp import MCPHost
from brain.apple import AppleIntegrationService
from brain.config import Settings
from brain.errors import RuntimeErrorCode, make_error_payload
from brain.ingest import IngestOptions, IngestService
from brain.ingest.adapters import capture_from_apple_mail, capture_from_next_meeting_context
from brain.ingest.capture_store import CaptureStore
from brain.ingest.pipeline import process_capture
from brain.kernel import RunContext
from brain.mcp.registry import MCPServerRegistry
from brain.runtime import ToolResult
from brain.state import EventLog, FileHashStore, VectorStore

from .store import IntegrationRecord, IntegrationStore


@dataclass(frozen=True)
class IntegrationSyncResult:
    integration_id: str
    name: str
    integration_type: str
    run_id: str
    status: str
    path: str
    total_files: int
    candidate_files: int
    indexed_count: int
    skipped_count: int
    skipped_unchanged: int
    skipped_hidden: int
    error_count: int
    total_chunks: int
    dry_run: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "integration_id": self.integration_id,
            "name": self.name,
            "integration_type": self.integration_type,
            "run_id": self.run_id,
            "status": self.status,
            "path": self.path,
            "total_files": self.total_files,
            "candidate_files": self.candidate_files,
            "indexed_count": self.indexed_count,
            "skipped_count": self.skipped_count,
            "skipped_unchanged": self.skipped_unchanged,
            "skipped_hidden": self.skipped_hidden,
            "error_count": self.error_count,
            "total_chunks": self.total_chunks,
            "dry_run": self.dry_run,
        }


@dataclass(frozen=True)
class MCPIntegrationPreset:
    preset_id: str
    server: str
    output_dir: str
    description: str
    record_path: str = ""
    id_field: str = "id"
    title_field: str = "title"
    body_field: str = "body"
    updated_at_field: str = "updated_at"
    url_field: str = "url"
    cursor_arg: str = ""
    cursor_field: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset_id": self.preset_id,
            "server": self.server,
            "output_dir": self.output_dir,
            "description": self.description,
            "record_path": self.record_path,
            "id_field": self.id_field,
            "title_field": self.title_field,
            "body_field": self.body_field,
            "updated_at_field": self.updated_at_field,
            "url_field": self.url_field,
            "cursor_arg": self.cursor_arg,
            "cursor_field": self.cursor_field,
        }


_MCP_INTEGRATION_PRESETS: dict[str, MCPIntegrationPreset] = {
    "github": MCPIntegrationPreset(
        preset_id="github",
        server="github_remote",
        output_dir="02_sources/mcp/github",
        description="GitHub official MCP remote server for repo, issue, and pull-request retrieval.",  # noqa: E501
        record_path="items",
        id_field="id",
        title_field="title",
        body_field="body",
        updated_at_field="updatedAt",
        url_field="url",
        cursor_arg="cursor",
        cursor_field="pageInfo.endCursor",
    ),
    "atlassian": MCPIntegrationPreset(
        preset_id="atlassian",
        server="atlassian_rovo",
        output_dir="02_sources/mcp/atlassian",
        description="Atlassian Rovo remote MCP for Jira and Confluence retrieval.",
        record_path="items",
        id_field="id",
        title_field="title",
        body_field="description",
        updated_at_field="updatedAt",
        url_field="url",
        cursor_arg="cursor",
        cursor_field="pageInfo.endCursor",
    ),
    "m365_calendar": MCPIntegrationPreset(
        preset_id="m365_calendar",
        server="mcp_CalendarTools",
        output_dir="02_sources/m365_calendar",
        description="Microsoft 365 Calendar MCP for event snapshots and attendee recall.",
        record_path="value",
        id_field="id",
        title_field="subject",
        body_field="bodyPreview",
        updated_at_field="lastModifiedDateTime",
        url_field="webLink",
    ),
}


def list_mcp_integration_presets() -> list[MCPIntegrationPreset]:
    return sorted(_MCP_INTEGRATION_PRESETS.values(), key=lambda item: item.preset_id)


def get_mcp_integration_preset(preset_id: str) -> MCPIntegrationPreset | None:
    return _MCP_INTEGRATION_PRESETS.get(str(preset_id or "").strip().casefold())


class IntegrationService:
    """Manage integration definitions and execute sync runs."""

    def __init__(
        self,
        *,
        settings: Settings,
        event_log: EventLog,
        file_hash_store: FileHashStore,
        store: IntegrationStore,
        vector_store: VectorStore | None = None,
    ):
        self.settings = settings
        self.event_log = event_log
        self.file_hash_store = file_hash_store
        self.store = store
        self.vector_store = vector_store

    def add_inbox_integration(
        self,
        *,
        name: str,
        path: str | None = None,
        include_globs: tuple[str, ...] = (),
        recursive: bool = True,
        interval_seconds: int = 300,
        status: str = "active",
    ) -> IntegrationRecord:
        config = {
            "path": path or "01_inbox",
            "include_globs": list(include_globs),
            "recursive": bool(recursive),
            "interval_seconds": max(1, int(interval_seconds)),
        }
        record = self.store.upsert(
            name=name,
            integration_type="inbox",
            status=status,
            config=config,
        )
        self.event_log.log_event(
            event_type="integrations.upsert",
            actor="user",
            inputs={
                "integration_id": record.integration_id,
                "name": record.name,
                "integration_type": record.integration_type,
            },
            outputs={"status": record.status, "config": record.config},
            status="completed",
        )
        return record

    def add_github_integration(
        self,
        *,
        name: str,
        repo: str,
        events_path: str,
        output_dir: str = "02_sources/github",
        interval_seconds: int = 300,
        status: str = "active",
    ) -> IntegrationRecord:
        config = {
            "repo": repo,
            "events_path": events_path,
            "output_dir": output_dir,
            "interval_seconds": max(1, int(interval_seconds)),
            "cursor_line": 0,
        }
        record = self.store.upsert(
            name=name,
            integration_type="github",
            status=status,
            config=config,
        )
        self.event_log.log_event(
            event_type="integrations.upsert",
            actor="user",
            inputs={
                "integration_id": record.integration_id,
                "name": record.name,
                "integration_type": record.integration_type,
            },
            outputs={"status": record.status, "config": record.config},
            status="completed",
        )
        return record

    def add_mcp_integration(
        self,
        *,
        name: str,
        server: str,
        tool: str,
        tool_args: dict[str, Any] | None = None,
        record_path: str = "",
        id_field: str = "id",
        title_field: str = "title",
        body_field: str = "body",
        updated_at_field: str = "updated_at",
        url_field: str = "url",
        cursor_arg: str = "",
        cursor_field: str = "",
        output_dir: str = "02_sources/mcp",
        interval_seconds: int = 300,
        status: str = "active",
    ) -> IntegrationRecord:
        config = {
            "server": server,
            "tool": tool,
            "tool_args": dict(tool_args or {}),
            "record_path": record_path,
            "id_field": id_field,
            "title_field": title_field,
            "body_field": body_field,
            "updated_at_field": updated_at_field,
            "url_field": url_field,
            "cursor_arg": cursor_arg,
            "cursor_field": cursor_field,
            "output_dir": output_dir,
            "interval_seconds": max(1, int(interval_seconds)),
        }
        record = self.store.upsert(
            name=name,
            integration_type="mcp",
            status=status,
            config=config,
        )
        self.event_log.log_event(
            event_type="integrations.upsert",
            actor="user",
            inputs={
                "integration_id": record.integration_id,
                "name": record.name,
                "integration_type": record.integration_type,
            },
            outputs={"status": record.status, "config": record.config},
            status="completed",
        )
        return record

    def add_mcp_preset_integration(
        self,
        *,
        name: str,
        preset: str,
        tool: str,
        tool_args: dict[str, Any] | None = None,
        record_path: str | None = None,
        id_field: str | None = None,
        title_field: str | None = None,
        body_field: str | None = None,
        updated_at_field: str | None = None,
        url_field: str | None = None,
        cursor_arg: str | None = None,
        cursor_field: str | None = None,
        output_dir: str | None = None,
        interval_seconds: int = 300,
        status: str = "active",
    ) -> IntegrationRecord:
        preset_spec = get_mcp_integration_preset(preset)
        if preset_spec is None:
            raise ValueError(f"Unknown MCP integration preset: {preset}")
        config = {
            "preset": preset_spec.preset_id,
            "server": preset_spec.server,
            "tool": tool,
            "tool_args": dict(tool_args or {}),
            "record_path": preset_spec.record_path if record_path is None else record_path,
            "id_field": preset_spec.id_field if id_field is None else id_field,
            "title_field": preset_spec.title_field if title_field is None else title_field,
            "body_field": preset_spec.body_field if body_field is None else body_field,
            "updated_at_field": preset_spec.updated_at_field
            if updated_at_field is None
            else updated_at_field,
            "url_field": preset_spec.url_field if url_field is None else url_field,
            "cursor_arg": preset_spec.cursor_arg if cursor_arg is None else cursor_arg,
            "cursor_field": preset_spec.cursor_field if cursor_field is None else cursor_field,
            "output_dir": preset_spec.output_dir if output_dir is None else output_dir,
            "interval_seconds": max(1, int(interval_seconds)),
        }
        record = self.store.upsert(
            name=name,
            integration_type="mcp",
            status=status,
            config=config,
        )
        self.event_log.log_event(
            event_type="integrations.upsert",
            actor="user",
            inputs={
                "integration_id": record.integration_id,
                "name": record.name,
                "integration_type": record.integration_type,
            },
            outputs={"status": record.status, "config": record.config},
            status="completed",
        )
        return record

    def add_outlook_mail_integration(
        self,
        *,
        name: str,
        server: str = "mcp_MailTools",
        query: str = "",
        categories: tuple[str, ...] = (),
        flagged_only: bool = False,
        max_results: int = 50,
        output_dir: str = "02_sources/outlook_mail",
        interval_seconds: int = 300,
        status: str = "active",
    ) -> IntegrationRecord:
        category_values = [str(item).strip() for item in categories if str(item).strip()]
        config = {
            "server": server,
            "query": str(query or "").strip(),
            "categories": category_values,
            "flagged_only": bool(flagged_only),
            "max_results": max(1, int(max_results)),
            "output_dir": output_dir,
            "interval_seconds": max(1, int(interval_seconds)),
        }
        record = self.store.upsert(
            name=name,
            integration_type="outlook_mail",
            status=status,
            config=config,
        )
        self.event_log.log_event(
            event_type="integrations.upsert",
            actor="user",
            inputs={
                "integration_id": record.integration_id,
                "name": record.name,
                "integration_type": record.integration_type,
            },
            outputs={"status": record.status, "config": record.config},
            status="completed",
        )
        return record

    def add_apple_flagged_mail_integration(
        self,
        *,
        name: str,
        account: str | None = None,
        mailbox: str | None = None,
        days: int = 14,
        max_results: int = 20,
        only_new: bool = True,
        project: str | None = None,
        tags: tuple[str, ...] = (),
        interval_seconds: int = 300,
        status: str = "active",
    ) -> IntegrationRecord:
        config = {
            "account": str(account or "").strip() or None,
            "mailbox": str(mailbox or "").strip() or None,
            "days": max(1, int(days)),
            "max_results": max(1, int(max_results)),
            "only_new": bool(only_new),
            "project": str(project or "").strip() or None,
            "tags": [str(item).strip() for item in tags if str(item).strip()],
            "cursor_stable_refs": [],
            "interval_seconds": max(1, int(interval_seconds)),
        }
        record = self.store.upsert(
            name=name,
            integration_type="apple_flagged_mail",
            status=status,
            config=config,
        )
        self.event_log.log_event(
            event_type="integrations.upsert",
            actor="user",
            inputs={
                "integration_id": record.integration_id,
                "name": record.name,
                "integration_type": record.integration_type,
            },
            outputs={"status": record.status, "config": record.config},
            status="completed",
        )
        return record

    def add_apple_next_meeting_context_integration(
        self,
        *,
        name: str,
        project: str | None = None,
        tags: tuple[str, ...] = (),
        interval_seconds: int = 300,
        status: str = "active",
    ) -> IntegrationRecord:
        config = {
            "project": str(project or "").strip() or None,
            "tags": [str(item).strip() for item in tags if str(item).strip()],
            "interval_seconds": max(1, int(interval_seconds)),
        }
        record = self.store.upsert(
            name=name,
            integration_type="apple_next_meeting_context",
            status=status,
            config=config,
        )
        self.event_log.log_event(
            event_type="integrations.upsert",
            actor="user",
            inputs={
                "integration_id": record.integration_id,
                "name": record.name,
                "integration_type": record.integration_type,
            },
            outputs={"status": record.status, "config": record.config},
            status="completed",
        )
        return record

    def sync(
        self,
        *,
        identifier: str,
        dry_run: bool = False,
        force: bool = False,
        trigger: str = "manual",
        trace_id: str | None = None,
        runtime_metadata: dict[str, Any] | None = None,
    ) -> IntegrationSyncResult:
        record = self.store.get(identifier)
        if record is None:
            raise ValueError(f"Integration not found: {identifier}")
        if record.status != "active":
            raise ValueError(f"Integration is not active: {record.name} (status={record.status})")

        run_id = self.store.record_run_start(
            integration_id=record.integration_id,
            trigger=trigger,
            status="running",
        )
        try:
            if record.integration_type == "inbox":
                result = self._sync_inbox(
                    record=record,
                    run_id=run_id,
                    dry_run=dry_run,
                    force=force,
                    trigger=trigger,
                    trace_id=trace_id,
                    runtime_metadata=runtime_metadata,
                )
            elif record.integration_type == "github":
                result = self._sync_github(
                    record=record,
                    run_id=run_id,
                    dry_run=dry_run,
                    force=force,
                    trigger=trigger,
                    trace_id=trace_id,
                    runtime_metadata=runtime_metadata,
                )
            elif record.integration_type == "mcp":
                result = self._sync_mcp(
                    record=record,
                    run_id=run_id,
                    dry_run=dry_run,
                    force=force,
                    trigger=trigger,
                    trace_id=trace_id,
                    runtime_metadata=runtime_metadata,
                )
            elif record.integration_type == "outlook_mail":
                result = self._sync_outlook_mail(
                    record=record,
                    run_id=run_id,
                    dry_run=dry_run,
                    force=force,
                    trigger=trigger,
                    trace_id=trace_id,
                    runtime_metadata=runtime_metadata,
                )
            elif record.integration_type == "apple_flagged_mail":
                result = self._sync_apple_flagged_mail(
                    record=record,
                    run_id=run_id,
                    dry_run=dry_run,
                    force=force,
                    trigger=trigger,
                    trace_id=trace_id,
                    runtime_metadata=runtime_metadata,
                )
            elif record.integration_type == "apple_next_meeting_context":
                result = self._sync_apple_next_meeting_context(
                    record=record,
                    run_id=run_id,
                    dry_run=dry_run,
                    trigger=trigger,
                    trace_id=trace_id,
                    runtime_metadata=runtime_metadata,
                )
            else:
                raise ValueError(f"Unsupported integration type: {record.integration_type}")
        except Exception as exc:
            self.store.record_run_complete(
                run_id=run_id,
                status="failed",
                stats={},
                error_text=str(exc),
            )
            self.event_log.log_event(
                event_type="integrations.sync",
                actor="system",
                session_id=record.integration_id,
                inputs={
                    "integration_id": record.integration_id,
                    "run_id": run_id,
                    "dry_run": dry_run,
                },
                outputs={"error": str(exc)},
                status="failed",
                trace_id=trace_id,
                metadata=self._merge_event_metadata(
                    {"trigger": trigger, "mode": "error"},
                    runtime_metadata,
                ),
            )
            raise
        return result

    def _sync_apple_flagged_mail(
        self,
        *,
        record: IntegrationRecord,
        run_id: str,
        dry_run: bool,
        force: bool,
        trigger: str,
        trace_id: str | None = None,
        runtime_metadata: dict[str, Any] | None = None,
    ) -> IntegrationSyncResult:
        config = record.config
        service = self._build_apple_service()
        days = max(1, int(config.get("days") or 14))
        max_results = max(1, int(config.get("max_results") or 20))
        only_new = bool(config.get("only_new", True))
        account = str(config.get("account") or "").strip() or None
        mailbox = str(config.get("mailbox") or "").strip() or None
        project = str(config.get("project") or "").strip() or None
        tags = [str(item).strip() for item in config.get("tags") or [] if str(item).strip()]
        seen_refs = {
            str(item).strip()
            for item in config.get("cursor_stable_refs") or []
            if str(item).strip()
        }

        search = service.find_flagged_mail(
            days=days, account=account, mailbox=mailbox, limit=max_results
        )
        messages = search.messages
        new_messages = [
            message
            for message in messages
            if force or not only_new or message.stable_ref not in seen_refs
        ]
        target_path = "apple://mail/flagged"
        candidate_count = len(new_messages)
        skipped_seen = max(0, len(messages) - len(new_messages))

        if dry_run:
            result = IntegrationSyncResult(
                integration_id=record.integration_id,
                name=record.name,
                integration_type=record.integration_type,
                run_id=run_id,
                status="dry_run",
                path=target_path,
                total_files=len(messages),
                candidate_files=candidate_count,
                indexed_count=0,
                skipped_count=skipped_seen,
                skipped_unchanged=skipped_seen,
                skipped_hidden=0,
                error_count=0,
                total_chunks=0,
                dry_run=True,
            )
            stats = result.to_dict()
            stats["days"] = days
            stats["account"] = account
            stats["mailbox"] = mailbox
            stats["matched_count"] = len(messages)
            stats["new_count"] = len(new_messages)
            stats["skipped_seen"] = skipped_seen
            stats["only_new"] = only_new and not force
            self.store.record_run_complete(
                run_id=run_id, status="dry_run", stats=stats, error_text=None
            )
            self.event_log.log_event(
                event_type="integrations.sync",
                actor="system",
                session_id=record.integration_id,
                inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": True},
                outputs=stats,
                status="completed",
                trace_id=trace_id,
                metadata=self._merge_event_metadata(
                    {"trigger": trigger, "mode": "dry_run"}, runtime_metadata
                ),
            )
            return result

        pipeline_results = [
            self._process_apple_capture(
                capture_from_apple_mail(message, tags=tags, project=project)
            )
            for message in new_messages
        ]
        indexed_count = sum(
            1 for item in pipeline_results if item["status"] in {"normalized", "indexed"}
        )
        error_count = sum(1 for item in pipeline_results if item["status"] == "failed")
        result = IntegrationSyncResult(
            integration_id=record.integration_id,
            name=record.name,
            integration_type=record.integration_type,
            run_id=run_id,
            status="completed",
            path=target_path,
            total_files=len(messages),
            candidate_files=candidate_count,
            indexed_count=indexed_count,
            skipped_count=skipped_seen,
            skipped_unchanged=skipped_seen,
            skipped_hidden=0,
            error_count=error_count,
            total_chunks=0,
            dry_run=False,
        )
        stats = result.to_dict()
        stats["days"] = days
        stats["account"] = account
        stats["mailbox"] = mailbox
        stats["matched_count"] = len(messages)
        stats["new_count"] = len(new_messages)
        stats["skipped_seen"] = skipped_seen
        stats["only_new"] = only_new and not force
        stats["capture_results"] = pipeline_results
        updated_refs = list(seen_refs)
        for message in new_messages:
            if message.stable_ref not in updated_refs:
                updated_refs.append(message.stable_ref)
        if only_new and not force:
            self.store.update_config(
                record.integration_id,
                {
                    "cursor_stable_refs": updated_refs[-500:],
                    "cursor_updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        self.store.record_run_complete(
            run_id=run_id, status="completed", stats=stats, error_text=None
        )
        self.event_log.log_event(
            event_type="integrations.sync",
            actor="system",
            session_id=record.integration_id,
            inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": False},
            outputs=stats,
            status="completed",
            trace_id=trace_id,
            metadata=self._merge_event_metadata(
                {"trigger": trigger, "mode": "write"}, runtime_metadata
            ),
        )
        return result

    def _sync_apple_next_meeting_context(
        self,
        *,
        record: IntegrationRecord,
        run_id: str,
        dry_run: bool,
        trigger: str,
        trace_id: str | None = None,
        runtime_metadata: dict[str, Any] | None = None,
    ) -> IntegrationSyncResult:
        config = record.config
        service = self._build_apple_service()
        project = str(config.get("project") or "").strip() or None
        tags = [str(item).strip() for item in config.get("tags") or [] if str(item).strip()]
        bundle = service.get_next_meeting_and_related_unread_emails()
        has_event = bundle.event is not None
        target_path = "apple://workflow/next_meeting_context"

        if dry_run:
            result = IntegrationSyncResult(
                integration_id=record.integration_id,
                name=record.name,
                integration_type=record.integration_type,
                run_id=run_id,
                status="dry_run",
                path=target_path,
                total_files=1 if has_event else 0,
                candidate_files=1 if has_event else 0,
                indexed_count=0,
                skipped_count=0,
                skipped_unchanged=0,
                skipped_hidden=0,
                error_count=0,
                total_chunks=0,
                dry_run=True,
            )
            stats = result.to_dict()
            stats["has_event"] = has_event
            stats["unread_count"] = len(bundle.unread_messages)
            self.store.record_run_complete(
                run_id=run_id, status="dry_run", stats=stats, error_text=None
            )
            self.event_log.log_event(
                event_type="integrations.sync",
                actor="system",
                session_id=record.integration_id,
                inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": True},
                outputs=stats,
                status="completed",
                trace_id=trace_id,
                metadata=self._merge_event_metadata(
                    {"trigger": trigger, "mode": "dry_run"}, runtime_metadata
                ),
            )
            return result

        pipeline_results: list[dict[str, Any]] = []
        if has_event:
            pipeline_results.append(
                self._process_apple_capture(
                    capture_from_next_meeting_context(bundle, tags=tags, project=project)
                )
            )
        indexed_count = sum(
            1 for item in pipeline_results if item["status"] in {"normalized", "indexed"}
        )
        error_count = sum(1 for item in pipeline_results if item["status"] == "failed")
        result = IntegrationSyncResult(
            integration_id=record.integration_id,
            name=record.name,
            integration_type=record.integration_type,
            run_id=run_id,
            status="completed",
            path=target_path,
            total_files=1 if has_event else 0,
            candidate_files=1 if has_event else 0,
            indexed_count=indexed_count,
            skipped_count=0,
            skipped_unchanged=0,
            skipped_hidden=0,
            error_count=error_count,
            total_chunks=0,
            dry_run=False,
        )
        stats = result.to_dict()
        stats["has_event"] = has_event
        stats["unread_count"] = len(bundle.unread_messages)
        stats["capture_results"] = pipeline_results
        self.store.record_run_complete(
            run_id=run_id, status="completed", stats=stats, error_text=None
        )
        self.event_log.log_event(
            event_type="integrations.sync",
            actor="system",
            session_id=record.integration_id,
            inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": False},
            outputs=stats,
            status="completed",
            trace_id=trace_id,
            metadata=self._merge_event_metadata(
                {"trigger": trigger, "mode": "write"}, runtime_metadata
            ),
        )
        return result

    def sync_with_context(
        self,
        *,
        identifier: str,
        run_context: RunContext | None = None,
        dry_run: bool = False,
        force: bool = False,
        trigger: str = "manual",
    ) -> ToolResult:
        """Run integration sync with shared runtime contract output."""
        started = time.perf_counter()
        context = run_context or RunContext(
            actor="system",
            permission_mode="ask",
            metadata={"source": "IntegrationService.sync_with_context"},
        )
        try:
            result = self.sync(
                identifier=identifier,
                dry_run=dry_run,
                force=force,
                trigger=trigger,
                trace_id=context.trace_id,
                runtime_metadata=self._runtime_metadata_from_context(context),
            )
        except Exception as exc:
            output = make_error_payload(
                code=RuntimeErrorCode.TOOL_EXECUTION_FAILED,
                message=str(exc),
                retryable=False,
                details={
                    "integration_id_or_name": identifier,
                    "trigger": trigger,
                    "dry_run": dry_run,
                },
            )
            telemetry: dict[str, Any] = {
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "trigger": trigger,
                "dry_run": dry_run,
            }
            if context.trace_id:
                telemetry["trace_id"] = context.trace_id
            return ToolResult(
                tool_name="integration_sync",
                status="error",
                output=output,
                error=output["error"],
                risk_tags=[] if dry_run else ["write"],
                telemetry=telemetry,
            )

        output = result.to_dict()
        telemetry = {
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "integration_id": result.integration_id,
            "run_id": result.run_id,
            "trigger": trigger,
            "dry_run": dry_run,
        }
        if context.trace_id:
            telemetry["trace_id"] = context.trace_id
        artifacts = [result.path] if result.path else []
        citations = [{"type": "local", "path": result.path}] if result.path else []
        mutations = [f"integration:{result.integration_id}:{result.run_id}"] if not dry_run else []
        return ToolResult(
            tool_name="integration_sync",
            status="ok",
            output=output,
            artifacts=artifacts,
            citations=citations,
            mutations=mutations,
            risk_tags=[] if dry_run else ["write"],
            telemetry=telemetry,
        )

    def test(
        self,
        *,
        identifier: str,
        force: bool = False,
        skip_sync: bool = False,
        trace_id: str | None = None,
        runtime_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run integration preflight checks and optional dry-run sync probe."""
        record = self.store.get(identifier)
        if record is None:
            raise ValueError(f"Integration not found: {identifier}")

        checks = self._build_test_checks(record)
        sync_probe: dict[str, Any] | None = None
        sync_error: str | None = None
        if not skip_sync:
            try:
                probe = self.sync(
                    identifier=record.integration_id,
                    dry_run=True,
                    force=force,
                    trigger="test",
                    trace_id=trace_id,
                    runtime_metadata=runtime_metadata,
                )
                sync_probe = probe.to_dict()
            except Exception as exc:
                sync_error = str(exc)
        ok = all(bool(item.get("ok")) for item in checks) and sync_error is None
        payload = {
            "ok": bool(ok),
            "integration": record.to_dict(),
            "checks": checks,
            "sync_probe": sync_probe,
            "sync_error": sync_error,
            "skipped_sync_probe": bool(skip_sync),
        }
        self.event_log.log_event(
            event_type="integrations.test",
            actor="system",
            session_id=record.integration_id,
            inputs={
                "integration_id": record.integration_id,
                "force": force,
                "skip_sync": skip_sync,
            },
            outputs={
                "ok": bool(ok),
                "failed_checks": [
                    str(item.get("name", "")) for item in checks if not bool(item.get("ok"))
                ],
                "sync_error": sync_error,
            },
            status="completed" if ok else "failed",
            trace_id=trace_id,
            metadata=self._merge_event_metadata(
                {"trigger": "test", "mode": "dry_run"},
                runtime_metadata,
            ),
        )
        return payload

    def test_with_context(
        self,
        *,
        identifier: str,
        run_context: RunContext | None = None,
        force: bool = False,
        skip_sync: bool = False,
    ) -> ToolResult:
        """Run integration preflight checks via shared runtime contract."""
        started = time.perf_counter()
        context = run_context or RunContext(
            actor="system",
            permission_mode="ask",
            metadata={"source": "IntegrationService.test_with_context"},
        )
        try:
            output = self.test(
                identifier=identifier,
                force=force,
                skip_sync=skip_sync,
                trace_id=context.trace_id,
                runtime_metadata=self._runtime_metadata_from_context(context),
            )
        except Exception as exc:
            error_output = make_error_payload(
                code=RuntimeErrorCode.TOOL_EXECUTION_FAILED,
                message=str(exc),
                retryable=False,
                details={
                    "integration_id_or_name": identifier,
                    "force": force,
                    "skip_sync": skip_sync,
                },
            )
            telemetry: dict[str, Any] = {
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "force": force,
                "skip_sync": skip_sync,
            }
            if context.trace_id:
                telemetry["trace_id"] = context.trace_id
            return ToolResult(
                tool_name="integration_test",
                status="error",
                output=error_output,
                error=error_output["error"],
                risk_tags=[],
                telemetry=telemetry,
            )

        telemetry: dict[str, Any] = {
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "force": force,
            "skip_sync": skip_sync,
        }
        if context.trace_id:
            telemetry["trace_id"] = context.trace_id
        return ToolResult(
            tool_name="integration_test",
            status="ok",
            output=output,
            risk_tags=[],
            telemetry=telemetry,
        )

    def poll_github_events(
        self,
        *,
        identifier: str,
        limit: int = 30,
        token_env: str = "GITHUB_TOKEN",
        dry_run: bool = False,
        sync_after_poll: bool = True,
        force_sync: bool = False,
    ) -> dict[str, Any]:
        record = self.store.get(identifier)
        if record is None:
            raise ValueError(f"Integration not found: {identifier}")
        if record.integration_type != "github":
            raise ValueError(
                f"github-poll is only supported for github integrations (got {record.integration_type})."  # noqa: E501
            )
        if record.status != "active":
            raise ValueError(f"Integration is not active: {record.name} (status={record.status})")
        repo = str(record.config.get("repo") or "").strip()
        if not repo:
            raise ValueError("github integration is missing repo in config.")
        if "/" not in repo:
            raise ValueError("github repo must be in owner/repo format.")
        events_path = self._resolve_path_under_vault(
            record.config.get("events_path"),
            default="01_inbox/github_events.jsonl",
        )
        previous_last_event_id = str(record.config.get("last_event_id") or "").strip() or None
        fetched = _fetch_github_events(repo=repo, limit=limit, token_env=token_env)
        latest_event_id = _extract_latest_event_id(fetched)

        to_append: list[dict[str, Any]] = []
        for item in fetched:
            event_id = _extract_event_id(item, idx=0)
            if previous_last_event_id and event_id == previous_last_event_id:
                break
            to_append.append(item)
        # API returns newest-first; persist oldest-first for deterministic replay.
        to_append.reverse()

        appended_count = len(to_append)
        if not dry_run and appended_count > 0:
            events_path.parent.mkdir(parents=True, exist_ok=True)
            with events_path.open("a", encoding="utf-8") as handle:
                for row in to_append:
                    handle.write(json.dumps(row, ensure_ascii=True) + "\n")

        if not dry_run and latest_event_id:
            self.store.update_config(
                record.integration_id,
                {
                    "last_event_id": latest_event_id,
                    "last_polled_at": datetime.now(timezone.utc).isoformat(),
                },
            )

        sync_summary: dict[str, Any] | None = None
        if sync_after_poll and (appended_count > 0 or force_sync):
            sync_result = self.sync(
                identifier=record.integration_id,
                dry_run=dry_run,
                force=force_sync,
                trigger="github-poll",
            )
            sync_summary = sync_result.to_dict()

        result = {
            "integration_id": record.integration_id,
            "name": record.name,
            "repo": repo,
            "fetched_count": len(fetched),
            "appended_count": appended_count,
            "events_path": str(events_path),
            "last_event_id_before": previous_last_event_id,
            "last_event_id_after": latest_event_id or previous_last_event_id,
            "dry_run": dry_run,
            "sync_after_poll": sync_after_poll,
            "sync": sync_summary,
        }
        self.event_log.log_event(
            event_type="integrations.github.poll",
            actor="system",
            session_id=record.integration_id,
            inputs={
                "integration_id": record.integration_id,
                "repo": repo,
                "limit": limit,
                "dry_run": dry_run,
                "sync_after_poll": sync_after_poll,
                "force_sync": force_sync,
            },
            outputs=result,
            status="completed",
        )
        return result

    def ingest_github_webhook(
        self,
        *,
        identifier: str,
        payload_bytes: bytes,
        event_type: str,
        delivery_id: str | None = None,
        signature: str | None = None,
        secret_env: str = "GITHUB_WEBHOOK_SECRET",
        dry_run: bool = False,
        sync_after_ingest: bool = True,
        force_sync: bool = False,
    ) -> dict[str, Any]:
        record = self.store.get(identifier)
        if record is None:
            raise ValueError(f"Integration not found: {identifier}")
        if record.integration_type != "github":
            raise ValueError(
                f"github-webhook is only supported for github integrations (got {record.integration_type})."  # noqa: E501
            )
        if record.status != "active":
            raise ValueError(f"Integration is not active: {record.name} (status={record.status})")

        payload_text = payload_bytes.decode("utf-8", errors="ignore")
        try:
            parsed = json.loads(payload_text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Webhook payload is not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Webhook payload must be a JSON object.")

        verified = False
        secret_present = bool(os.environ.get(secret_env, "").strip())
        if signature:
            secret = os.environ.get(secret_env, "").strip()
            if not secret:
                raise ValueError(f"Signature provided but secret env var {secret_env} is not set.")
            if not _verify_github_signature(payload_bytes, signature, secret):
                raise ValueError("GitHub webhook signature verification failed.")
            verified = True
        elif secret_present:
            # If secret is configured, enforce signature to avoid accidental unsigned ingestion.
            raise ValueError(f"{secret_env} is set; provide --signature for webhook verification.")

        events_path = self._resolve_path_under_vault(
            record.config.get("events_path"),
            default="01_inbox/github_events.jsonl",
        )
        previous_delivery_id = str(record.config.get("last_delivery_id") or "").strip() or None
        webhook_record = dict(parsed)
        webhook_record["event_type"] = str(
            event_type or webhook_record.get("event_type") or "unknown"
        )
        if delivery_id:
            webhook_record["delivery_id"] = str(delivery_id)
            webhook_record.setdefault("id", str(delivery_id))
        webhook_record["received_at"] = datetime.now(timezone.utc).isoformat()

        is_duplicate_delivery = bool(delivery_id) and previous_delivery_id == str(delivery_id)
        appended = False
        if not dry_run and not is_duplicate_delivery:
            events_path.parent.mkdir(parents=True, exist_ok=True)
            with events_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(webhook_record, ensure_ascii=True) + "\n")
            appended = True
        if not dry_run and delivery_id:
            self.store.update_config(
                record.integration_id,
                {
                    "last_delivery_id": str(delivery_id),
                    "last_delivery_at": datetime.now(timezone.utc).isoformat(),
                },
            )

        sync_summary: dict[str, Any] | None = None
        if sync_after_ingest and (appended or force_sync):
            if dry_run and not events_path.exists():
                sync_summary = {
                    "status": "skipped",
                    "reason": "events_path_missing_for_dry_run_sync",
                }
            else:
                sync_result = self.sync(
                    identifier=record.integration_id,
                    dry_run=dry_run,
                    force=force_sync,
                    trigger="github-webhook",
                )
                sync_summary = sync_result.to_dict()

        result = {
            "integration_id": record.integration_id,
            "name": record.name,
            "event_type": webhook_record.get("event_type"),
            "delivery_id": webhook_record.get("delivery_id"),
            "duplicate_delivery": is_duplicate_delivery,
            "verified_signature": verified,
            "appended": appended,
            "events_path": str(events_path),
            "dry_run": dry_run,
            "sync_after_ingest": sync_after_ingest,
            "sync": sync_summary,
        }
        self.event_log.log_event(
            event_type="integrations.github.webhook",
            actor="system",
            session_id=record.integration_id,
            inputs={
                "integration_id": record.integration_id,
                "event_type": webhook_record.get("event_type"),
                "delivery_id": webhook_record.get("delivery_id"),
                "signature_present": bool(signature),
                "dry_run": dry_run,
                "sync_after_ingest": sync_after_ingest,
                "force_sync": force_sync,
            },
            outputs=result,
            status="completed",
        )
        return result

    def backfill_github(
        self,
        *,
        identifier: str,
        kind: str = "both",
        state: str = "all",
        limit: int = 100,
        since: str | None = None,
        token_env: str = "GITHUB_TOKEN",
        dry_run: bool = False,
        sync_after_backfill: bool = True,
        force_sync: bool = False,
    ) -> dict[str, Any]:
        record = self.store.get(identifier)
        if record is None:
            raise ValueError(f"Integration not found: {identifier}")
        if record.integration_type != "github":
            raise ValueError(
                f"github-backfill is only supported for github integrations (got {record.integration_type})."  # noqa: E501
            )
        if record.status != "active":
            raise ValueError(f"Integration is not active: {record.name} (status={record.status})")
        repo = str(record.config.get("repo") or "").strip()
        if not repo:
            raise ValueError("github integration is missing repo in config.")
        if "/" not in repo:
            raise ValueError("github repo must be in owner/repo format.")
        normalized_kind = kind.strip().lower()
        if normalized_kind not in {"issues", "pulls", "both"}:
            raise ValueError("kind must be one of: issues, pulls, both")
        normalized_state = state.strip().lower()
        if normalized_state not in {"open", "closed", "all"}:
            raise ValueError("state must be one of: open, closed, all")
        if limit < 1:
            raise ValueError("limit must be >= 1")

        since_dt = _parse_iso_dt(since) if since else None
        resources = ["issues", "pulls"] if normalized_kind == "both" else [normalized_kind]

        events_path = self._resolve_path_under_vault(
            record.config.get("events_path"),
            default="01_inbox/github_events.jsonl",
        )
        to_append: list[dict[str, Any]] = []
        fetched_counts: dict[str, int] = {}
        appended_counts: dict[str, int] = {}
        checkpoint_patch: dict[str, Any] = {}

        for resource in resources:
            fetched = _fetch_github_backfill_items(
                repo=repo,
                resource=resource,
                state=normalized_state,
                limit=limit,
                token_env=token_env,
            )
            fetched_counts[resource] = len(fetched)

            checkpoint_key = f"backfill_{'issue' if resource == 'issues' else 'pull'}_updated_at"
            checkpoint_dt = _parse_iso_dt(str(record.config.get(checkpoint_key) or ""))
            resource_to_append: list[dict[str, Any]] = []
            newest_seen_dt: datetime | None = checkpoint_dt
            for item in fetched:
                if not isinstance(item, dict):
                    continue
                if resource == "issues" and isinstance(item.get("pull_request"), dict):
                    # /issues includes PR entries; issues mode should ignore these.
                    continue
                updated_dt = _parse_iso_dt(
                    str(item.get("updated_at") or item.get("created_at") or "")
                )
                if updated_dt is not None and (
                    newest_seen_dt is None or updated_dt > newest_seen_dt
                ):
                    newest_seen_dt = updated_dt
                if since_dt is not None and updated_dt is not None and updated_dt < since_dt:
                    continue
                if (
                    checkpoint_dt is not None
                    and updated_dt is not None
                    and updated_dt <= checkpoint_dt
                ):
                    continue
                event = _render_github_backfill_event(
                    repo=repo,
                    resource=resource,
                    payload=item,
                )
                resource_to_append.append(event)

            resource_to_append.reverse()
            appended_counts[resource] = len(resource_to_append)
            to_append.extend(resource_to_append)
            if newest_seen_dt is not None and not dry_run:
                checkpoint_patch[checkpoint_key] = newest_seen_dt.isoformat()

        appended_count = len(to_append)
        if not dry_run and appended_count > 0:
            events_path.parent.mkdir(parents=True, exist_ok=True)
            with events_path.open("a", encoding="utf-8") as handle:
                for row in to_append:
                    handle.write(json.dumps(row, ensure_ascii=True) + "\n")
        if not dry_run and checkpoint_patch:
            checkpoint_patch["backfill_updated_at"] = datetime.now(timezone.utc).isoformat()
            self.store.update_config(record.integration_id, checkpoint_patch)

        sync_summary: dict[str, Any] | None = None
        if sync_after_backfill and (appended_count > 0 or force_sync):
            if dry_run and not events_path.exists():
                sync_summary = {
                    "status": "skipped",
                    "reason": "events_path_missing_for_dry_run_sync",
                }
            else:
                sync_result = self.sync(
                    identifier=record.integration_id,
                    dry_run=dry_run,
                    force=force_sync,
                    trigger="github-backfill",
                )
                sync_summary = sync_result.to_dict()

        result = {
            "integration_id": record.integration_id,
            "name": record.name,
            "repo": repo,
            "kind": normalized_kind,
            "state": normalized_state,
            "limit": limit,
            "since": since_dt.isoformat() if since_dt is not None else None,
            "fetched_counts": fetched_counts,
            "appended_counts": appended_counts,
            "appended_count": appended_count,
            "events_path": str(events_path),
            "dry_run": dry_run,
            "sync_after_backfill": sync_after_backfill,
            "sync": sync_summary,
        }
        self.event_log.log_event(
            event_type="integrations.github.backfill",
            actor="system",
            session_id=record.integration_id,
            inputs={
                "integration_id": record.integration_id,
                "repo": repo,
                "kind": normalized_kind,
                "state": normalized_state,
                "limit": limit,
                "since": since,
                "dry_run": dry_run,
                "sync_after_backfill": sync_after_backfill,
                "force_sync": force_sync,
            },
            outputs=result,
            status="completed",
        )
        return result

    def _sync_inbox(
        self,
        *,
        record: IntegrationRecord,
        run_id: str,
        dry_run: bool,
        force: bool,
        trigger: str,
        trace_id: str | None = None,
        runtime_metadata: dict[str, Any] | None = None,
    ) -> IntegrationSyncResult:
        path = self._resolve_inbox_path(record.config.get("path"))
        if not path.exists():
            raise FileNotFoundError(f"Integration path does not exist: {path}")
        options = self._ingest_options_for_inbox(record.config, force=force)
        ingest_service = (
            IngestService(self.vector_store, self.file_hash_store, self.event_log)
            if self.vector_store is not None
            else None
        )

        if ingest_service is None and not dry_run:
            raise RuntimeError("Vector store is required for non-dry-run integration sync.")

        assert ingest_service is not None or dry_run
        files = IngestService._collect_files(path, options)
        files = [f for f in files if not IngestService.is_hidden(f, options)]

        candidate_files = len(files)
        if options.incremental and not options.force:
            candidate_files = 0
            for file_path in files:
                needs_update, _ = self.file_hash_store.needs_update(file_path)
                if needs_update:
                    candidate_files += 1

        if dry_run:
            result = IntegrationSyncResult(
                integration_id=record.integration_id,
                name=record.name,
                integration_type=record.integration_type,
                run_id=run_id,
                status="dry_run",
                path=str(path),
                total_files=len(files),
                candidate_files=candidate_files,
                indexed_count=0,
                skipped_count=max(0, len(files) - candidate_files),
                skipped_unchanged=max(0, len(files) - candidate_files),
                skipped_hidden=0,
                error_count=0,
                total_chunks=0,
                dry_run=True,
            )
            self.store.record_run_complete(
                run_id=run_id,
                status="dry_run",
                stats=result.to_dict(),
                error_text=None,
            )
            self.event_log.log_event(
                event_type="integrations.sync",
                actor="system",
                session_id=record.integration_id,
                inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": True},
                outputs=result.to_dict(),
                status="completed",
                trace_id=trace_id,
                metadata=self._merge_event_metadata(
                    {"trigger": trigger, "mode": "dry_run"},
                    runtime_metadata,
                ),
            )
            return result

        assert ingest_service is not None
        summary = ingest_service.ingest_path(path, options)
        result = IntegrationSyncResult(
            integration_id=record.integration_id,
            name=record.name,
            integration_type=record.integration_type,
            run_id=run_id,
            status="completed",
            path=str(path),
            total_files=len(files),
            candidate_files=candidate_files,
            indexed_count=summary.indexed_count,
            skipped_count=summary.skipped_count,
            skipped_unchanged=summary.skipped_unchanged,
            skipped_hidden=summary.skipped_hidden,
            error_count=summary.error_count,
            total_chunks=summary.total_chunks,
            dry_run=False,
        )
        self.store.record_run_complete(
            run_id=run_id,
            status="completed",
            stats=result.to_dict(),
            error_text=None,
        )
        self.event_log.log_event(
            event_type="integrations.sync",
            actor="system",
            session_id=record.integration_id,
            inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": False},
            outputs=result.to_dict(),
            status="completed",
            trace_id=trace_id,
            metadata=self._merge_event_metadata(
                {"trigger": trigger, "mode": "write"},
                runtime_metadata,
            ),
        )
        return result

    def _build_mcp_host(self) -> MCPHost:
        from brain.mcp.client import build_mcp_host

        return build_mcp_host(self.settings)

    def _sync_mcp(
        self,
        *,
        record: IntegrationRecord,
        run_id: str,
        dry_run: bool,
        force: bool,
        trigger: str,
        trace_id: str | None = None,
        runtime_metadata: dict[str, Any] | None = None,
    ) -> IntegrationSyncResult:
        config = record.config
        server = str(config.get("server") or "").strip()
        tool = str(config.get("tool") or "").strip()
        if not server:
            raise ValueError("mcp integration is missing server in config.")
        if not tool:
            raise ValueError("mcp integration is missing tool in config.")
        raw_tool_args = config.get("tool_args")
        tool_args = dict(raw_tool_args) if isinstance(raw_tool_args, dict) else {}
        cursor_arg = str(config.get("cursor_arg") or "").strip()
        if cursor_arg and not force:
            cursor_value = config.get("cursor_value")
            if cursor_value not in (None, ""):
                tool_args[cursor_arg] = cursor_value

        host = self._build_mcp_host()
        call_result = host.call_tool(server=server, tool_name=tool, arguments=tool_args)
        if not call_result.ok:
            raise RuntimeError(
                f"MCP tool call failed: {call_result.error_code or 'MCP_CALL_FAILED'} "
                f"{call_result.error_message or ''}".strip()
            )

        output = call_result.output if isinstance(call_result.output, dict) else {}
        record_path = str(config.get("record_path") or "").strip()
        records = _extract_mcp_records(output, record_path=record_path)
        total_records = len(records)

        output_root = self._resolve_path_under_vault(
            config.get("output_dir"),
            default="02_sources/mcp",
        )
        target_dir = output_root / _safe_slug(f"{server}_{tool}")
        candidate_files = 0
        written_files = 0
        for idx, row in enumerate(records, 1):
            markdown, record_id = _render_mcp_record_markdown(
                payload=row,
                server=server,
                tool=tool,
                line_no=idx,
                id_field=str(config.get("id_field") or "id"),
                title_field=str(config.get("title_field") or "title"),
                body_field=str(config.get("body_field") or "body"),
                updated_at_field=str(config.get("updated_at_field") or "updated_at"),
                url_field=str(config.get("url_field") or "url"),
            )
            target = target_dir / f"{record_id}.md"
            existing = (
                target.read_text(encoding="utf-8", errors="ignore") if target.exists() else None
            )
            should_write = existing != markdown
            if should_write:
                candidate_files += 1
                if not dry_run:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(markdown, encoding="utf-8")
                    written_files += 1

        cursor_field = str(config.get("cursor_field") or "").strip()
        cursor_value_next = _extract_path_value(output, cursor_field) if cursor_field else None

        if dry_run:
            result = IntegrationSyncResult(
                integration_id=record.integration_id,
                name=record.name,
                integration_type=record.integration_type,
                run_id=run_id,
                status="dry_run",
                path=str(target_dir),
                total_files=total_records,
                candidate_files=candidate_files,
                indexed_count=0,
                skipped_count=max(0, total_records - candidate_files),
                skipped_unchanged=max(0, total_records - candidate_files),
                skipped_hidden=0,
                error_count=0,
                total_chunks=0,
                dry_run=True,
            )
            stats = result.to_dict()
            stats["written_files"] = 0
            stats["server"] = server
            stats["tool"] = tool
            stats["cursor_value"] = config.get("cursor_value")
            stats["cursor_value_next"] = cursor_value_next
            self.store.record_run_complete(
                run_id=run_id,
                status="dry_run",
                stats=stats,
                error_text=None,
            )
            self.event_log.log_event(
                event_type="integrations.sync",
                actor="system",
                session_id=record.integration_id,
                inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": True},
                outputs=stats,
                status="completed",
                trace_id=trace_id,
                metadata=self._merge_event_metadata(
                    {"trigger": trigger, "mode": "dry_run"},
                    runtime_metadata,
                ),
            )
            return result

        ingest_service = (
            IngestService(self.vector_store, self.file_hash_store, self.event_log)
            if self.vector_store is not None
            else None
        )
        if ingest_service is None:
            raise RuntimeError("Vector store is required for non-dry-run integration sync.")

        if not target_dir.exists():
            summary = None
        else:
            options = IngestOptions(
                supported_extensions=tuple(self.settings.ingest.supported_extensions),
                recursive=True,
                skip_hidden=self.settings.ingest.skip_hidden,
                incremental=self.settings.ingest.incremental,
                force=force,
                max_chunk_size=self.settings.chunking.max_chunk_size,
                overlap=self.settings.chunking.overlap,
                continue_on_error=True,
                trusted_root=target_dir,
            )
            summary = ingest_service.ingest_path(target_dir, options)

        indexed_count = summary.indexed_count if summary is not None else 0
        skipped_count = (
            summary.skipped_count
            if summary is not None
            else max(0, total_records - candidate_files)
        )
        skipped_unchanged = (
            summary.skipped_unchanged
            if summary is not None
            else max(0, total_records - candidate_files)
        )
        skipped_hidden = summary.skipped_hidden if summary is not None else 0
        error_count = summary.error_count if summary is not None else 0
        total_chunks = summary.total_chunks if summary is not None else 0

        patch: dict[str, Any] = {}
        if cursor_field and cursor_value_next not in (None, ""):
            patch["cursor_value"] = cursor_value_next
            patch["cursor_updated_at"] = datetime.now(timezone.utc).isoformat()
        if patch:
            self.store.update_config(record.integration_id, patch)

        result = IntegrationSyncResult(
            integration_id=record.integration_id,
            name=record.name,
            integration_type=record.integration_type,
            run_id=run_id,
            status="completed",
            path=str(target_dir),
            total_files=total_records,
            candidate_files=candidate_files,
            indexed_count=indexed_count,
            skipped_count=skipped_count,
            skipped_unchanged=skipped_unchanged,
            skipped_hidden=skipped_hidden,
            error_count=error_count,
            total_chunks=total_chunks,
            dry_run=False,
        )
        stats = result.to_dict()
        stats["written_files"] = written_files
        stats["server"] = server
        stats["tool"] = tool
        stats["cursor_value"] = patch.get("cursor_value", config.get("cursor_value"))
        self.store.record_run_complete(
            run_id=run_id,
            status="completed",
            stats=stats,
            error_text=None,
        )
        self.event_log.log_event(
            event_type="integrations.sync",
            actor="system",
            session_id=record.integration_id,
            inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": False},
            outputs=stats,
            status="completed",
            trace_id=trace_id,
            metadata=self._merge_event_metadata(
                {"trigger": trigger, "mode": "write"},
                runtime_metadata,
            ),
        )
        return result

    def _resolve_inbox_path(self, configured_path: Any) -> Path:
        raw = str(configured_path or "01_inbox").strip()
        candidate = Path(raw).expanduser()
        if candidate.is_absolute():
            return candidate
        return (self.settings.paths.vault / candidate).resolve()

    def _resolve_path_under_vault(self, configured_path: Any, *, default: str) -> Path:
        raw = str(configured_path or default).strip()
        candidate = Path(raw).expanduser()
        if candidate.is_absolute():
            return candidate
        return (self.settings.paths.vault / candidate).resolve()

    def _sync_outlook_mail(
        self,
        *,
        record: IntegrationRecord,
        run_id: str,
        dry_run: bool,
        force: bool,
        trigger: str,
        trace_id: str | None = None,
        runtime_metadata: dict[str, Any] | None = None,
    ) -> IntegrationSyncResult:
        config = record.config
        server = str(config.get("server") or "").strip()
        if not server:
            raise ValueError("outlook_mail integration is missing server in config.")
        query = str(config.get("query") or "").strip()
        categories = tuple(
            str(item).strip() for item in config.get("categories") or [] if str(item).strip()
        )
        flagged_only = bool(config.get("flagged_only", False))
        max_results = max(1, int(config.get("max_results") or 50))

        host = self._build_mcp_host()
        messages, tool_name = _search_outlook_messages_via_mcp(
            host=host,
            server=server,
            query=query,
            max_results=max_results,
        )
        filtered_messages = _filter_outlook_messages(
            messages,
            categories=categories,
            flagged_only=flagged_only,
        )

        output_root = self._resolve_path_under_vault(
            config.get("output_dir"),
            default="02_sources/outlook_mail",
        )
        target_dir = output_root / _safe_slug(record.name)

        candidate_files = 0
        written_files = 0
        for idx, message in enumerate(filtered_messages, 1):
            markdown, record_id = _render_outlook_message_markdown(
                payload=message,
                integration_name=record.name,
                server=server,
                query=query,
                line_no=idx,
            )
            target = target_dir / f"{record_id}.md"
            existing = (
                target.read_text(encoding="utf-8", errors="ignore") if target.exists() else None
            )
            should_write = existing != markdown
            if should_write:
                candidate_files += 1
                if not dry_run:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(markdown, encoding="utf-8")
                    written_files += 1

        if dry_run:
            result = IntegrationSyncResult(
                integration_id=record.integration_id,
                name=record.name,
                integration_type=record.integration_type,
                run_id=run_id,
                status="dry_run",
                path=str(target_dir),
                total_files=len(filtered_messages),
                candidate_files=candidate_files,
                indexed_count=0,
                skipped_count=max(0, len(filtered_messages) - candidate_files),
                skipped_unchanged=max(0, len(filtered_messages) - candidate_files),
                skipped_hidden=0,
                error_count=0,
                total_chunks=0,
                dry_run=True,
            )
            stats = result.to_dict()
            stats["fetched_count"] = len(messages)
            stats["matched_count"] = len(filtered_messages)
            stats["written_files"] = 0
            stats["server"] = server
            stats["tool"] = tool_name
            stats["query"] = query
            stats["categories"] = list(categories)
            stats["flagged_only"] = flagged_only
            self.store.record_run_complete(
                run_id=run_id,
                status="dry_run",
                stats=stats,
                error_text=None,
            )
            self.event_log.log_event(
                event_type="integrations.sync",
                actor="system",
                session_id=record.integration_id,
                inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": True},
                outputs=stats,
                status="completed",
                trace_id=trace_id,
                metadata=self._merge_event_metadata(
                    {"trigger": trigger, "mode": "dry_run"},
                    runtime_metadata,
                ),
            )
            return result

        ingest_service = (
            IngestService(self.vector_store, self.file_hash_store, self.event_log)
            if self.vector_store is not None
            else None
        )
        if ingest_service is None:
            raise RuntimeError("Vector store is required for non-dry-run integration sync.")

        if not target_dir.exists():
            summary = None
        else:
            options = IngestOptions(
                supported_extensions=tuple(self.settings.ingest.supported_extensions),
                recursive=True,
                skip_hidden=self.settings.ingest.skip_hidden,
                incremental=self.settings.ingest.incremental,
                force=force,
                max_chunk_size=self.settings.chunking.max_chunk_size,
                overlap=self.settings.chunking.overlap,
                continue_on_error=True,
                trusted_root=target_dir,
            )
            summary = ingest_service.ingest_path(target_dir, options)

        indexed_count = summary.indexed_count if summary is not None else 0
        skipped_count = (
            summary.skipped_count
            if summary is not None
            else max(0, len(filtered_messages) - candidate_files)
        )
        skipped_unchanged = (
            summary.skipped_unchanged
            if summary is not None
            else max(0, len(filtered_messages) - candidate_files)
        )
        skipped_hidden = summary.skipped_hidden if summary is not None else 0
        error_count = summary.error_count if summary is not None else 0
        total_chunks = summary.total_chunks if summary is not None else 0

        result = IntegrationSyncResult(
            integration_id=record.integration_id,
            name=record.name,
            integration_type=record.integration_type,
            run_id=run_id,
            status="completed",
            path=str(target_dir),
            total_files=len(filtered_messages),
            candidate_files=candidate_files,
            indexed_count=indexed_count,
            skipped_count=skipped_count,
            skipped_unchanged=skipped_unchanged,
            skipped_hidden=skipped_hidden,
            error_count=error_count,
            total_chunks=total_chunks,
            dry_run=False,
        )
        stats = result.to_dict()
        stats["fetched_count"] = len(messages)
        stats["matched_count"] = len(filtered_messages)
        stats["written_files"] = written_files
        stats["server"] = server
        stats["tool"] = tool_name
        stats["query"] = query
        stats["categories"] = list(categories)
        stats["flagged_only"] = flagged_only
        self.store.record_run_complete(
            run_id=run_id,
            status="completed",
            stats=stats,
            error_text=None,
        )
        self.event_log.log_event(
            event_type="integrations.sync",
            actor="system",
            session_id=record.integration_id,
            inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": False},
            outputs=stats,
            status="completed",
            trace_id=trace_id,
            metadata=self._merge_event_metadata(
                {"trigger": trigger, "mode": "write"},
                runtime_metadata,
            ),
        )
        return result

    def _ingest_options_for_inbox(self, config: dict[str, Any], *, force: bool) -> IngestOptions:
        include_globs = config.get("include_globs")
        globs: tuple[str, ...] = ()
        if isinstance(include_globs, list):
            globs = tuple(str(item) for item in include_globs if str(item).strip())
        return IngestOptions(
            supported_extensions=tuple(self.settings.ingest.supported_extensions),
            recursive=bool(config.get("recursive", True)),
            skip_hidden=self.settings.ingest.skip_hidden,
            trusted_root=self._resolve_inbox_path(config.get("path")),
            incremental=self.settings.ingest.incremental,
            force=force,
            max_chunk_size=self.settings.chunking.max_chunk_size,
            overlap=self.settings.chunking.overlap,
            continue_on_error=True,
            include_globs=globs,
        )

    def _sync_github(
        self,
        *,
        record: IntegrationRecord,
        run_id: str,
        dry_run: bool,
        force: bool,
        trigger: str,
        trace_id: str | None = None,
        runtime_metadata: dict[str, Any] | None = None,
    ) -> IntegrationSyncResult:
        events_path = self._resolve_path_under_vault(
            record.config.get("events_path"),
            default="01_inbox/github_events.jsonl",
        )
        if not events_path.exists():
            raise FileNotFoundError(f"GitHub events file does not exist: {events_path}")

        repo = str(record.config.get("repo") or "unknown/repo").strip()
        repo_slug = _safe_slug(repo.replace("/", "_"))
        output_root = self._resolve_path_under_vault(
            record.config.get("output_dir"),
            default="02_sources/github",
        )
        repo_dir = output_root / repo_slug

        ingest_service = (
            IngestService(self.vector_store, self.file_hash_store, self.event_log)
            if self.vector_store is not None
            else None
        )
        if ingest_service is None and not dry_run:
            raise RuntimeError("Vector store is required for non-dry-run integration sync.")

        lines = events_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        raw_cursor = record.config.get("cursor_line", 0)
        try:
            cursor_line = max(0, int(raw_cursor))
        except (TypeError, ValueError):
            cursor_line = 0
        start_line = 0 if force else cursor_line
        if start_line > len(lines):
            # Source rotated/truncated: replay from beginning.
            start_line = 0

        total_events = 0
        candidate_files = 0
        written_files = 0
        for idx, raw_line in enumerate(lines[start_line:], start_line + 1):
            if not raw_line.strip():
                continue
            try:
                payload = json.loads(raw_line)
            except json.JSONDecodeError:
                # Skip malformed lines but continue the run.
                continue
            if not isinstance(payload, dict):
                continue
            total_events += 1
            markdown = _render_github_event_markdown(payload=payload, repo=repo, line_no=idx)
            event_id = _extract_event_id(payload, idx=idx)
            target = repo_dir / f"{event_id}.md"
            existing = (
                target.read_text(encoding="utf-8", errors="ignore") if target.exists() else None
            )
            should_write = existing != markdown
            if should_write:
                candidate_files += 1
                if not dry_run:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(markdown, encoding="utf-8")
                    written_files += 1

        if dry_run:
            result = IntegrationSyncResult(
                integration_id=record.integration_id,
                name=record.name,
                integration_type=record.integration_type,
                run_id=run_id,
                status="dry_run",
                path=str(repo_dir),
                total_files=total_events,
                candidate_files=candidate_files,
                indexed_count=0,
                skipped_count=max(0, total_events - candidate_files),
                skipped_unchanged=max(0, total_events - candidate_files),
                skipped_hidden=0,
                error_count=0,
                total_chunks=0,
                dry_run=True,
            )
            stats = result.to_dict()
            stats["written_files"] = 0
            stats["processed_from_line"] = start_line
            stats["cursor_line"] = cursor_line
            stats["next_cursor_line"] = len(lines)
            self.store.record_run_complete(
                run_id=run_id,
                status="dry_run",
                stats=stats,
                error_text=None,
            )
            self.event_log.log_event(
                event_type="integrations.sync",
                actor="system",
                session_id=record.integration_id,
                inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": True},
                outputs=stats,
                status="completed",
                trace_id=trace_id,
                metadata=self._merge_event_metadata(
                    {"trigger": trigger, "mode": "dry_run"},
                    runtime_metadata,
                ),
            )
            return result

        assert ingest_service is not None
        if not repo_dir.exists():
            summary = None
        else:
            options = IngestOptions(
                supported_extensions=tuple(self.settings.ingest.supported_extensions),
                recursive=True,
                skip_hidden=self.settings.ingest.skip_hidden,
                incremental=self.settings.ingest.incremental,
                force=force,
                max_chunk_size=self.settings.chunking.max_chunk_size,
                overlap=self.settings.chunking.overlap,
                continue_on_error=True,
                trusted_root=repo_dir,
            )
            summary = ingest_service.ingest_path(repo_dir, options)

        indexed_count = summary.indexed_count if summary is not None else 0
        skipped_count = (
            summary.skipped_count if summary is not None else max(0, total_events - candidate_files)
        )
        skipped_unchanged = (
            summary.skipped_unchanged
            if summary is not None
            else max(0, total_events - candidate_files)
        )
        skipped_hidden = summary.skipped_hidden if summary is not None else 0
        error_count = summary.error_count if summary is not None else 0
        total_chunks = summary.total_chunks if summary is not None else 0

        result = IntegrationSyncResult(
            integration_id=record.integration_id,
            name=record.name,
            integration_type=record.integration_type,
            run_id=run_id,
            status="completed",
            path=str(repo_dir),
            total_files=total_events,
            candidate_files=candidate_files,
            indexed_count=indexed_count,
            skipped_count=skipped_count,
            skipped_unchanged=skipped_unchanged,
            skipped_hidden=skipped_hidden,
            error_count=error_count,
            total_chunks=total_chunks,
            dry_run=False,
        )
        stats = result.to_dict()
        stats["written_files"] = written_files
        stats["processed_from_line"] = start_line
        stats["cursor_line"] = cursor_line
        stats["next_cursor_line"] = len(lines)
        self.store.update_config(
            record.integration_id,
            {
                "cursor_line": len(lines),
                "cursor_updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        self.store.record_run_complete(
            run_id=run_id,
            status="completed",
            stats=stats,
            error_text=None,
        )
        self.event_log.log_event(
            event_type="integrations.sync",
            actor="system",
            session_id=record.integration_id,
            inputs={"integration_id": record.integration_id, "run_id": run_id, "dry_run": False},
            outputs=stats,
            status="completed",
            trace_id=trace_id,
            metadata=self._merge_event_metadata(
                {"trigger": trigger, "mode": "write"},
                runtime_metadata,
            ),
        )
        return result

    @staticmethod
    def _runtime_metadata_from_context(context: RunContext) -> dict[str, Any]:
        return {
            "source": "IntegrationService.sync_with_context",
            "actor": context.actor,
            "permission_mode": context.permission_mode,
            "policy_profile": context.policy_profile,
            "workspace": context.workspace,
            "provider": context.provider,
            "model": context.model,
        }

    @staticmethod
    def _merge_event_metadata(
        base: dict[str, Any],
        runtime_metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        payload = dict(base)
        if runtime_metadata:
            payload.update(runtime_metadata)
        return payload

    def _build_apple_service(self) -> AppleIntegrationService:
        return AppleIntegrationService(
            settings=self.settings,
            event_log=self.event_log,
        )

    def _process_apple_capture(self, capture) -> dict[str, Any]:
        store = CaptureStore(self.settings.paths.db_path)
        result = process_capture(
            capture,
            capture_store=store,
            vault_root=self.settings.paths.vault,
            event_log=self.event_log,
            vector_store=self.vector_store,
            entity_registry_path=self.settings.capture.entity_registry_path,
        )
        return {
            "capture_id": result.capture_id,
            "status": result.status.value,
            "note_id": result.note_id,
            "vault_path": result.vault_path,
            "error": result.error,
        }

    def _build_test_checks(self, record: IntegrationRecord) -> list[dict[str, Any]]:
        checks: list[dict[str, Any]] = []

        def _add_check(name: str, ok: bool, detail: str) -> None:
            checks.append({"name": name, "ok": bool(ok), "detail": detail})

        _add_check("status_active", record.status == "active", f"status={record.status}")

        if record.integration_type == "inbox":
            path = self._resolve_inbox_path(record.config.get("path"))
            _add_check("source_exists", path.exists(), f"path={path}")
            _add_check("source_is_dir", path.is_dir(), f"path={path}")
            return checks

        if record.integration_type == "github":
            repo = str(record.config.get("repo") or "").strip()
            events_path = self._resolve_path_under_vault(
                record.config.get("events_path"),
                default="01_inbox/github_events.jsonl",
            )
            repo_ok = False
            if "/" in repo:
                owner, repo_name = repo.split("/", 1)
                repo_ok = bool(owner.strip() and repo_name.strip())
            _add_check("repo_format", repo_ok, f"repo={repo}")
            _add_check("events_path_exists", events_path.exists(), f"events_path={events_path}")
            return checks

        if record.integration_type == "mcp":
            server = str(record.config.get("server") or "").strip()
            tool = str(record.config.get("tool") or "").strip()
            registry = MCPServerRegistry.from_settings(self.settings)
            _add_check("server_present", bool(server), f"server={server}")
            _add_check("tool_present", bool(tool), f"tool={tool}")
            _add_check(
                "server_configured",
                (not server) or registry.has(server),
                f"server={server}",
            )
            return checks

        if record.integration_type == "outlook_mail":
            server = str(record.config.get("server") or "").strip()
            registry = MCPServerRegistry.from_settings(self.settings)
            categories = record.config.get("categories") or []
            flagged_only = bool(record.config.get("flagged_only", False))
            query = str(record.config.get("query") or "").strip()
            _add_check("server_present", bool(server), f"server={server}")
            _add_check(
                "server_configured",
                (not server) or registry.has(server),
                f"server={server}",
            )
            _add_check(
                "selector_present",
                bool(query or categories or flagged_only),
                f"query={query!r} categories={categories} flagged_only={flagged_only}",
            )
            return checks

        if record.integration_type == "apple_flagged_mail":
            _add_check(
                "apple_enabled",
                bool(self.settings.apple.enabled),
                f"apple.enabled={self.settings.apple.enabled}",
            )
            _add_check(
                "days_valid",
                int(record.config.get("days") or 0) >= 1,
                f"days={record.config.get('days')}",
            )
            _add_check(
                "limit_valid",
                int(record.config.get("max_results") or 0) >= 1,
                f"max_results={record.config.get('max_results')}",
            )
            _add_check(
                "only_new_configured",
                isinstance(record.config.get("only_new", True), bool),
                f"only_new={record.config.get('only_new', True)}",
            )
            return checks

        if record.integration_type == "apple_next_meeting_context":
            _add_check(
                "apple_enabled",
                bool(self.settings.apple.enabled),
                f"apple.enabled={self.settings.apple.enabled}",
            )
            return checks

        _add_check(
            "integration_type_supported",
            False,
            f"integration_type={record.integration_type}",
        )
        return checks


def _safe_slug(value: str) -> str:
    compact = re.sub(r"[^a-zA-Z0-9._-]+", "_", value.strip())
    compact = compact.strip("_")
    return compact or "item"


def _fetch_github_events(*, repo: str, limit: int, token_env: str) -> list[dict[str, Any]]:
    per_page = max(1, min(int(limit), 100))
    endpoint = f"https://api.github.com/repos/{repo}/events?per_page={per_page}"
    return _github_api_get_list(endpoint=endpoint, token_env=token_env)


def _fetch_github_backfill_items(
    *,
    repo: str,
    resource: str,
    state: str,
    limit: int,
    token_env: str,
) -> list[dict[str, Any]]:
    per_page = max(1, min(int(limit), 100))
    params = {
        "state": state,
        "sort": "updated",
        "direction": "desc",
        "per_page": str(per_page),
    }
    endpoint = f"https://api.github.com/repos/{repo}/{resource}?{urlparse.urlencode(params)}"
    return _github_api_get_list(endpoint=endpoint, token_env=token_env)


def _github_api_get_list(*, endpoint: str, token_env: str) -> list[dict[str, Any]]:
    req = urlrequest.Request(endpoint)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "secondbrain-integrations")
    token = os.environ.get(token_env, "").strip()
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urlrequest.urlopen(req, timeout=20) as response:
            raw = response.read().decode("utf-8", errors="ignore")
    except urlerror.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"GitHub poll failed with HTTP {exc.code}: {detail}") from exc
    except urlerror.URLError as exc:
        raise RuntimeError(f"GitHub poll request failed: {exc}") from exc

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"GitHub API returned invalid JSON: {exc}") from exc
    if not isinstance(parsed, list):
        raise RuntimeError("GitHub API returned non-list payload.")
    events: list[dict[str, Any]] = []
    for item in parsed:
        if isinstance(item, dict):
            events.append(item)
    return events


def _extract_latest_event_id(events: list[dict[str, Any]]) -> str | None:
    if not events:
        return None
    return _extract_event_id(events[0], idx=0)


def _verify_github_signature(payload: bytes, signature_header: str, secret: str) -> bool:
    raw = signature_header.strip()
    prefix = "sha256="
    if not raw.startswith(prefix):
        return False
    provided = raw[len(prefix) :].strip().lower()
    if not provided:
        return False
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest().lower()
    return hmac.compare_digest(digest, provided)


def _parse_iso_dt(value: str) -> datetime | None:
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _render_github_backfill_event(
    *,
    repo: str,
    resource: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    item_id = str(payload.get("id") or payload.get("number") or "")
    number = payload.get("number")
    event_id = _safe_slug(f"backfill_{resource}_{item_id or number or 'unknown'}")
    actor = payload.get("user")
    actor_name = ""
    if isinstance(actor, dict):
        actor_name = str(actor.get("login") or actor.get("name") or "")
    elif actor is not None:
        actor_name = str(actor)
    return {
        "id": event_id,
        "event_type": f"backfill_{resource}",
        "type": f"Backfill{resource.title()}",
        "repo": repo,
        "resource": resource,
        "number": number,
        "title": str(payload.get("title") or ""),
        "body": str(payload.get("body") or ""),
        "html_url": str(payload.get("html_url") or payload.get("url") or ""),
        "state": str(payload.get("state") or ""),
        "actor": {"login": actor_name} if actor_name else {},
        "created_at": str(payload.get("created_at") or ""),
        "updated_at": str(payload.get("updated_at") or ""),
        "closed_at": str(payload.get("closed_at") or ""),
        "source_kind": "github_backfill",
    }


def _extract_event_id(payload: dict[str, Any], *, idx: int) -> str:
    for key in ("id", "event_id", "node_id"):
        value = payload.get(key)
        if value is None:
            continue
        token = _safe_slug(str(value))
        if token:
            return token
    return f"event_{idx}"


def _extract_path_value(payload: Any, path: str) -> Any:
    raw = path.strip()
    if not raw:
        return None
    current: Any = payload
    for token in [part for part in raw.split(".") if part]:
        if isinstance(current, dict):
            current = current.get(token)
            continue
        if isinstance(current, list):
            try:
                index = int(token)
            except ValueError:
                return None
            if index < 0 or index >= len(current):
                return None
            current = current[index]
            continue
        return None
    return current


def _extract_mcp_records(output: dict[str, Any], *, record_path: str) -> list[dict[str, Any]]:
    candidate: Any = None
    if record_path:
        candidate = _extract_path_value(output, record_path)
    else:
        for key in ("records", "items", "events", "data"):
            value = output.get(key)
            if isinstance(value, list):
                candidate = value
                break
    if isinstance(candidate, list):
        rows: list[dict[str, Any]] = []
        for item in candidate:
            if isinstance(item, dict):
                rows.append(item)
            else:
                rows.append({"value": item})
        return rows

    content = output.get("content")
    if isinstance(content, list):
        rows = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if isinstance(block.get("json"), dict):
                rows.append(dict(block["json"]))
                continue
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                parsed: Any = None
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict):
                    rows.append(parsed)
                elif isinstance(parsed, list):
                    for entry in parsed:
                        if isinstance(entry, dict):
                            rows.append(entry)
                        else:
                            rows.append({"value": entry})
                else:
                    rows.append({"text": text})
        if rows:
            return rows

    if output:
        return [dict(output)]
    return []


def _search_outlook_messages_via_mcp(
    *,
    host: MCPHost,
    server: str,
    query: str,
    max_results: int,
) -> tuple[list[dict[str, Any]], str]:
    search_query = str(query or "").strip()
    last_error: str | None = None

    official = host.call_tool(
        server=server,
        tool_name="mcp_MailTools_graph_mail_searchMessages",
        arguments={
            "requests": [
                {
                    "entityTypes": ["message"],
                    "query": {"queryString": search_query},
                    "from": 0,
                    "size": max_results,
                }
            ]
        },
    )
    if official.ok:
        return _normalize_ms_outlook_mail_search(
            official.output
        ), "mcp_MailTools_graph_mail_searchMessages"
    last_error = (
        f"{official.error_code or 'MCP_CALL_FAILED'} {official.error_message or ''}".strip()
    )

    community = host.call_tool(
        server=server,
        tool_name="search_emails",
        arguments={"query": search_query, "max_results": max_results},
    )
    if community.ok:
        output = community.output if isinstance(community.output, dict) else {}
        raw_messages = output.get("emails", output.get("results", output.get("messages", [])))
        if isinstance(raw_messages, list):
            return _normalize_outlook_mail_records(raw_messages), "search_emails"
        return [], "search_emails"
    fallback_error = (
        f"{community.error_code or 'MCP_CALL_FAILED'} {community.error_message or ''}".strip()
    )
    raise RuntimeError(
        "Outlook mail search failed via official and community tool paths: "
        f"{last_error}; {fallback_error}"
    )


def _normalize_ms_outlook_mail_search(out: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for container_group in out.get("value", []):
        if not isinstance(container_group, dict):
            continue
        for container in container_group.get("hitsContainers", []):
            if not isinstance(container, dict):
                continue
            for hit in container.get("hits", []):
                if not isinstance(hit, dict):
                    continue
                resource = hit.get("resource", {})
                if isinstance(resource, dict):
                    results.append(resource)
    return _normalize_outlook_mail_records(results)


def _normalize_outlook_mail_records(raw_records: list[Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for raw in raw_records:
        if not isinstance(raw, dict):
            continue
        sender_obj = raw.get("from") or raw.get("sender") or {}
        sender_email = ""
        sender_name = ""
        if isinstance(sender_obj, dict):
            email_obj = (
                sender_obj.get("emailAddress", {})
                if isinstance(sender_obj.get("emailAddress"), dict)
                else {}
            )
            sender_email = str(
                email_obj.get("address")
                or sender_obj.get("address")
                or raw.get("from_email")
                or raw.get("from")
                or ""
            ).strip()
            sender_name = str(
                email_obj.get("name") or sender_obj.get("name") or raw.get("from_name") or ""
            ).strip()
        else:
            sender_email = str(sender_obj or raw.get("from_email") or raw.get("from") or "").strip()
        flag_obj = raw.get("flag")
        if isinstance(flag_obj, dict):
            flag_status = str(flag_obj.get("flagStatus") or flag_obj.get("status") or "").strip()
        else:
            flag_status = str(raw.get("flag_status") or raw.get("flagged") or "").strip()
        categories = raw.get("categories") or raw.get("tags") or []
        if not isinstance(categories, list):
            categories = [str(categories)]
        body = raw.get("body")
        if isinstance(body, dict):
            body_content = str(body.get("content") or "").strip()
        else:
            body_content = str(body or raw.get("content") or raw.get("text") or "").strip()
        body_preview = str(
            raw.get("bodyPreview") or raw.get("snippet") or raw.get("preview") or ""
        ).strip()
        received_at = str(
            raw.get("receivedDateTime")
            or raw.get("date")
            or raw.get("received_at")
            or raw.get("sentDateTime")
            or ""
        ).strip()
        message_id = str(
            raw.get("id") or raw.get("message_id") or raw.get("internetMessageId") or ""
        ).strip()
        if not message_id:
            digest = hashlib.sha1(
                json.dumps(raw, sort_keys=True, ensure_ascii=True).encode("utf-8")
            ).hexdigest()
            message_id = f"msg_{digest[:16]}"
        results.append(
            {
                "message_id": message_id,
                "internet_message_id": str(raw.get("internetMessageId") or "").strip(),
                "subject": str(raw.get("subject") or raw.get("title") or "Outlook message").strip(),
                "sender_email": sender_email,
                "sender_name": sender_name,
                "received_at": received_at,
                "body_preview": body_preview,
                "body": body_content,
                "categories": [str(item).strip() for item in categories if str(item).strip()],
                "flag_status": flag_status,
                "web_link": str(raw.get("webLink") or raw.get("url") or "").strip(),
                "has_attachments": bool(raw.get("hasAttachments", False)),
                "importance": str(raw.get("importance") or "").strip(),
                "conversation_id": str(raw.get("conversationId") or "").strip(),
                "raw": raw,
            }
        )
    return results


def _filter_outlook_messages(
    messages: list[dict[str, Any]],
    *,
    categories: tuple[str, ...],
    flagged_only: bool,
) -> list[dict[str, Any]]:
    category_set = {item.casefold() for item in categories if item}
    filtered: list[dict[str, Any]] = []
    for message in messages:
        raw_categories = message.get("categories") or []
        message_categories = {
            str(item).strip().casefold() for item in raw_categories if str(item).strip()
        }
        if category_set and not (message_categories & category_set):
            continue
        if flagged_only and not _message_flagged(message):
            continue
        filtered.append(message)
    return filtered


def _message_flagged(message: dict[str, Any]) -> bool:
    raw_status = str(message.get("flag_status") or "").strip().casefold()
    if raw_status in {"flagged", "complete", "completed", "true", "yes"}:
        return True
    raw_value = message.get("raw") or {}
    if isinstance(raw_value, dict):
        if bool(raw_value.get("flagged")):
            return True
        follow_up = raw_value.get("followUpFlag")
        if isinstance(follow_up, bool) and follow_up:
            return True
    return False


def _render_outlook_message_markdown(
    *,
    payload: dict[str, Any],
    integration_name: str,
    server: str,
    query: str,
    line_no: int,
) -> tuple[str, str]:
    raw_id = str(payload.get("message_id") or "").strip()
    if not raw_id:
        digest = hashlib.sha1(
            json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
        ).hexdigest()
        raw_id = f"outlook_{digest[:12]}_{line_no}"
    record_id = _safe_slug(raw_id)
    subject = str(payload.get("subject") or "Outlook message").strip()
    body = str(payload.get("body") or payload.get("body_preview") or "").strip()
    categories = payload.get("categories") or []
    if not isinstance(categories, list):
        categories = [str(categories)]
    sender_email = str(payload.get("sender_email") or "").strip()
    sender_name = str(payload.get("sender_name") or "").strip()
    sender = sender_name or sender_email
    if sender_name and sender_email:
        sender = f"{sender_name} <{sender_email}>"

    lines = [
        "---",
        "source: outlook_mail",
        f"integration_name: {json.dumps(integration_name, ensure_ascii=True)}",
        f"outlook_server: {json.dumps(server, ensure_ascii=True)}",
        f"message_id: {json.dumps(record_id, ensure_ascii=True)}",
        f"internet_message_id: {json.dumps(str(payload.get('internet_message_id') or ''), ensure_ascii=True)}",  # noqa: E501
        f"received_at: {json.dumps(str(payload.get('received_at') or ''), ensure_ascii=True)}",
        f"sender: {json.dumps(sender, ensure_ascii=True)}",
        f"sender_email: {json.dumps(sender_email, ensure_ascii=True)}",
        f"flag_status: {json.dumps(str(payload.get('flag_status') or ''), ensure_ascii=True)}",
        f"categories: {json.dumps(categories, ensure_ascii=True)}",
        f"has_attachments: {json.dumps(bool(payload.get('has_attachments', False)))}",
        f"importance: {json.dumps(str(payload.get('importance') or ''), ensure_ascii=True)}",
        f"web_link: {json.dumps(str(payload.get('web_link') or ''), ensure_ascii=True)}",
        f"query: {json.dumps(query, ensure_ascii=True)}",
        "---",
        "",
        f"# {subject}",
        "",
    ]
    if body:
        lines.append(body)
        lines.append("")
    lines.append("## Raw Message")
    lines.append("")
    lines.append("```json")
    lines.append(json.dumps(payload.get("raw") or payload, indent=2, ensure_ascii=True))
    lines.append("```")
    lines.append("")
    return "\n".join(lines), record_id


def _render_mcp_record_markdown(
    *,
    payload: dict[str, Any],
    server: str,
    tool: str,
    line_no: int,
    id_field: str,
    title_field: str,
    body_field: str,
    updated_at_field: str,
    url_field: str,
) -> tuple[str, str]:
    raw_id = _extract_path_value(payload, id_field)
    if raw_id in (None, ""):
        digest = hashlib.sha1(
            json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
        ).hexdigest()
        raw_id = f"{tool}_{digest[:12]}_{line_no}"
    record_id = _safe_slug(str(raw_id))
    raw_title = _extract_path_value(payload, title_field)
    raw_body = _extract_path_value(payload, body_field)
    updated_at = _extract_path_value(payload, updated_at_field)
    url = _extract_path_value(payload, url_field)

    title = str(raw_title or payload.get("title") or payload.get("name") or f"{tool} record")
    if isinstance(raw_body, (dict, list)):
        body = json.dumps(raw_body, indent=2, ensure_ascii=True)
    else:
        body = str(raw_body or payload.get("content") or payload.get("text") or "")
    lines = [
        "---",
        "source: mcp",
        f"mcp_server: {server}",
        f"mcp_tool: {tool}",
        f"record_id: {record_id}",
        f"updated_at: {str(updated_at or '')}",
        f"url: {str(url or '')}",
        "---",
        "",
        f"# {title}",
        "",
    ]
    if body:
        lines.append(body)
        lines.append("")
    lines.append("## Raw Record")
    lines.append("")
    lines.append("```json")
    lines.append(json.dumps(payload, indent=2, ensure_ascii=True))
    lines.append("```")
    lines.append("")
    return "\n".join(lines), record_id


def _render_github_event_markdown(*, payload: dict[str, Any], repo: str, line_no: int) -> str:
    event_type = str(payload.get("type") or payload.get("event_type") or "unknown")
    actor = payload.get("actor")
    actor_name = ""
    if isinstance(actor, dict):
        actor_name = str(actor.get("login") or actor.get("name") or "")
    elif actor is not None:
        actor_name = str(actor)
    created_at = str(payload.get("created_at") or payload.get("updated_at") or "")
    title = (
        str(payload.get("title") or "")
        or str(
            ((payload.get("issue") or {}) if isinstance(payload.get("issue"), dict) else {}).get(
                "title"
            )
            or ""
        )
        or str(
            (
                (payload.get("pull_request") or {})
                if isinstance(payload.get("pull_request"), dict)
                else {}
            ).get("title")
            or ""
        )
        or f"{event_type} event"
    )
    body = (
        str(payload.get("body") or "")
        or str(
            ((payload.get("issue") or {}) if isinstance(payload.get("issue"), dict) else {}).get(
                "body"
            )
            or ""
        )
        or str(
            (
                (payload.get("comment") or {}) if isinstance(payload.get("comment"), dict) else {}
            ).get("body")
            or ""
        )
    )
    url = str(payload.get("html_url") or payload.get("url") or "")
    event_id = _extract_event_id(payload, idx=line_no)

    lines = [
        "---",
        "source: github",
        f"repo: {repo}",
        f"event_id: {event_id}",
        f"event_type: {event_type}",
        f"actor: {actor_name}",
        f"created_at: {created_at}",
        f"url: {url}",
        "---",
        "",
        f"# {title}",
        "",
    ]
    if body:
        lines.append(body)
        lines.append("")
    lines.append("## Raw Event")
    lines.append("")
    lines.append("```json")
    lines.append(json.dumps(payload, indent=2, ensure_ascii=True))
    lines.append("```")
    lines.append("")
    return "\n".join(lines)
