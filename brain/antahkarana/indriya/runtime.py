"""Operational Indriya source runtime."""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from brain.antahkarana.indriya.contracts import (
    ComputePolicy,
    IndriyaRunResult,
    IndriyaSourceState,
)
from brain.antahkarana.indriya.registry import default_source_profiles
from brain.antahkarana.indriya.store import IndriyaSourceStore
from brain.apple import AppleIntegrationService
from brain.config import Settings
from brain.ingest.adapters import (
    archive_processed_file,
    capture_from_apple_mail,
    capture_from_apple_reminder,
    capture_from_browser_clip,
    capture_from_file,
    capture_from_next_meeting_context,
    capture_from_screenshot,
    capture_from_voice_note,
    collect_watch_files,
    quarantine_failed_file,
    write_watch_manifest,
)
from brain.ingest.capture_store import CaptureStore
from brain.ingest.models import CaptureStatus, RawCapture, SourceType
from brain.ingest.pipeline import PipelineResult, process_capture
from brain.state import EventLog, VectorStore

logger = logging.getLogger(__name__)


class _BrowserClipReceiver:
    """Localhost receiver for browser clip payloads."""

    def __init__(self, host: str, port: int, endpoint: str) -> None:
        self.host = host
        self.port = port
        self.endpoint = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        self._queue: queue.Queue[RawCapture] = queue.Queue()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._server is not None:
            return
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                if self.path != receiver.endpoint:
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length)
                try:
                    payload = json.loads(body.decode("utf-8"))
                    receiver.handle_payload(payload)
                except Exception as exc:  # noqa: BLE001
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": False, "error": str(exc)}).encode("utf-8"))
                    return
                self.send_response(202)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True}).encode("utf-8"))

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
                return

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="indriya-browser-clip",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        self._server = None
        self._thread = None

    def handle_payload(self, payload: dict[str, Any]) -> RawCapture:
        capture = capture_from_browser_clip(payload)
        self._queue.put(capture)
        return capture

    def drain(self) -> list[RawCapture]:
        items: list[RawCapture] = []
        while True:
            try:
                items.append(self._queue.get_nowait())
            except queue.Empty:
                return items


class IndriyaService:
    """Manage operational Indriya sources and execute them."""

    def __init__(
        self,
        *,
        settings: Settings,
        event_log: EventLog,
        vector_store: VectorStore,
        capture_store: CaptureStore,
        apple_service: AppleIntegrationService,
    ) -> None:
        self.settings = settings
        self.event_log = event_log
        self.vector_store = vector_store
        self.capture_store = capture_store
        self.apple_service = apple_service
        self.store = IndriyaSourceStore(settings.paths.db_path)
        self.compute = ComputePolicy.model_validate(settings.indriya.compute.model_dump())
        self.profiles = {item.profile_id: item for item in default_source_profiles(settings)}
        self.store.sync_profiles(list(self.profiles.values()), compute=self.compute)
        self._receiver: _BrowserClipReceiver | None = None
        self._ensure_runtime_dirs()

    def list_sources(self) -> list[IndriyaSourceState]:
        return self.store.list()

    def enable_source(
        self, source_id: str, config_overrides: dict[str, Any] | None = None
    ) -> IndriyaSourceState:
        if config_overrides:
            self.store.update_config(source_id, config_overrides)
        return self.store.set_enabled(source_id, True)

    def disable_source(self, source_id: str) -> IndriyaSourceState:
        return self.store.set_enabled(source_id, False)

    def run_once(self, *, source_ids: list[str] | None = None) -> list[IndriyaRunResult]:
        targets = [
            state
            for state in self.list_sources()
            if state.enabled
            and (not source_ids or state.source_id in source_ids or state.profile_id in source_ids)
        ]
        results: list[IndriyaRunResult] = []
        for state in targets:
            result = self._run_source(state)
            self.store.record_run(result)
            results.append(result)
        return results

    def health(self) -> dict[str, Any]:
        sources = self.list_sources()
        enabled = [item for item in sources if item.enabled]
        return {
            "enabled": self.settings.indriya.enabled,
            "compute": self.compute.model_dump(),
            "source_count": len(sources),
            "enabled_count": len(enabled),
            "sources": [item.model_dump(mode="json") for item in sources],
        }

    def recent_context(
        self,
        *,
        hours: int = 24,
        limit: int = 20,
        source_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        since = datetime.now(UTC) - timedelta(hours=max(int(hours), 1))
        allowed_source_types = self._source_types_for_filter(source_ids)
        items: list[dict[str, Any]] = []
        fetch_limit = max(limit * 10, 50)
        for capture in self.capture_store.recent(limit=fetch_limit):
            if capture.captured_at < since:
                continue
            if capture.status in {CaptureStatus.FAILED, CaptureStatus.DUPLICATE}:
                continue
            if allowed_source_types and capture.source_type not in allowed_source_types:
                continue
            items.append(self._capture_context_item(capture))
            if len(items) >= limit:
                break
        source_counts = Counter(item["source_type"] for item in items)
        project_counts = Counter(item["project_hint"] for item in items if item["project_hint"])
        people_counts = Counter(
            person for item in items for person in item.get("people_hint", []) if person
        )
        tag_counts = Counter(tag for item in items for tag in item.get("tags", []) if tag)
        return {
            "window_hours": max(int(hours), 1),
            "capture_count": len(items),
            "source_counts": dict(source_counts),
            "top_projects": [
                {"project": project, "count": count}
                for project, count in project_counts.most_common(5)
            ],
            "top_people": [
                {"person": person, "count": count} for person, count in people_counts.most_common(8)
            ],
            "top_tags": [{"tag": tag, "count": count} for tag, count in tag_counts.most_common(8)],
            "items": items,
        }

    def insights(
        self,
        *,
        hours: int = 24,
        limit: int = 30,
        source_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        recent = self.recent_context(hours=hours, limit=limit, source_ids=source_ids)
        items = recent["items"]
        source_counts = recent["source_counts"]
        top_projects = [row["project"] for row in recent["top_projects"][:3]]
        top_people = [row["person"] for row in recent["top_people"][:4]]
        urgent_items = [
            item
            for item in items
            if item["source_type"] == "apple_reminder"
            or item["metadata"].get("apple", {}).get("flagged") is True
        ][:5]
        highlights = [self._highlight_line(item) for item in items[:5]]
        summary_bits = []
        summary_bits.append(
            f"{recent['capture_count']} recent capture(s) across {len(source_counts)} source type(s) in the last {recent['window_hours']}h."  # noqa: E501
        )
        if source_counts:
            top_sources = ", ".join(
                f"{name} ({count})"
                for name, count in sorted(
                    source_counts.items(),
                    key=lambda item: (-int(item[1]), str(item[0])),
                )[:3]
            )
            summary_bits.append(f"Top sources: {top_sources}.")
        if top_projects:
            summary_bits.append(f"Projects in motion: {', '.join(top_projects)}.")
        if top_people:
            summary_bits.append(f"People in context: {', '.join(top_people)}.")
        return {
            "window_hours": recent["window_hours"],
            "summary": " ".join(summary_bits).strip(),
            "highlights": highlights,
            "urgent_items": urgent_items,
            "recent": recent,
        }

    def doctor(self, *, stale_after_hours: int = 24) -> dict[str, Any]:
        now = datetime.now(UTC)
        issues: list[dict[str, Any]] = []
        for state in self.list_sources():
            if not state.enabled:
                continue
            if state.last_error:
                issues.append(
                    {
                        "source_id": state.source_id,
                        "severity": "error",
                        "message": state.last_error,
                    }
                )
            if state.last_run_at is None:
                issues.append(
                    {
                        "source_id": state.source_id,
                        "severity": "warning",
                        "message": "Source has never been run.",
                    }
                )
            elif now - state.last_run_at > timedelta(hours=stale_after_hours):
                issues.append(
                    {
                        "source_id": state.source_id,
                        "severity": "warning",
                        "message": f"Source is stale (> {stale_after_hours}h since last run).",
                    }
                )
        apple_enabled = any(
            state.enabled and state.source_kind.startswith("apple_")
            for state in self.list_sources()
        )
        apple_health = (
            self.apple_service.health().model_dump(mode="json") if apple_enabled else None
        )
        if apple_health and apple_health.get("issues"):
            for issue in apple_health["issues"]:
                issues.append(
                    {
                        "source_id": "apple",
                        "severity": issue.get("severity"),
                        "message": issue.get("message"),
                    }
                )
        return {
            "ok": not any(issue["severity"] == "error" for issue in issues),
            "issues": issues,
            "apple_health": apple_health,
        }

    def start_browser_receiver(self) -> None:
        state = self.store.get("browser_clip_localhost")
        if state is None or not state.enabled:
            return
        config = state.config
        receiver = self._receiver
        if receiver is None:
            host = config.get("host")
            port = config.get("port")
            endpoint = config.get("endpoint")
            receiver = _BrowserClipReceiver(
                host=str(host if host is not None else self.settings.indriya.browser_clip_host),
                port=int(port if port is not None else self.settings.indriya.browser_clip_port),
                endpoint=str(
                    endpoint
                    if endpoint is not None
                    else self.settings.indriya.browser_clip_endpoint
                ),
            )
            try:
                receiver.start()
            except OSError as exc:
                logger.warning(
                    "Browser clip receiver unavailable on %s:%s%s: %s",
                    receiver.host,
                    receiver.port,
                    receiver.endpoint,
                    exc,
                )
            self._receiver = receiver

    def stop_browser_receiver(self) -> None:
        if self._receiver is not None:
            self._receiver.stop()
            self._receiver = None

    def watch(
        self, *, interval_seconds: int | None = None, source_ids: list[str] | None = None
    ) -> None:
        self.start_browser_receiver()
        delay = interval_seconds or self.settings.indriya.watch_interval_seconds
        try:
            while True:
                self.run_once(source_ids=source_ids)
                time.sleep(max(int(delay), 1))
        finally:
            self.stop_browser_receiver()

    def _run_source(self, state: IndriyaSourceState) -> IndriyaRunResult:
        self._log_event(
            "indriya.source.run.started",
            {"source_id": state.source_id, "source_kind": state.source_kind},
        )
        try:
            if state.source_kind == "watch_folder":
                result = self._run_watch_folder_source(state)
            elif state.source_kind == "browser_clip_localhost":
                result = self._run_browser_localhost_source(state)
            elif state.source_kind == "browser_clip_dropfolder":
                result = self._run_json_dropfolder_source(state, capture_from_browser_clip)
            elif state.source_kind == "apple_mail_flagged":
                result = self._run_apple_mail_flagged_source(state)
            elif state.source_kind == "apple_calendar_next":
                result = self._run_apple_calendar_source(state)
            elif state.source_kind == "apple_reminders_due":
                result = self._run_apple_reminders_source(state)
            elif state.source_kind == "screenshots":
                result = self._run_media_dropfolder_source(
                    state,
                    supported_extensions=(".png", ".jpg", ".jpeg", ".gif", ".webp"),
                    capture_factory=lambda path: capture_from_screenshot(
                        path,
                        analyze=state.compute.vision != "off",
                    ),
                )
            elif state.source_kind == "voice_notes":
                result = self._run_media_dropfolder_source(
                    state,
                    supported_extensions=(".wav",),
                    capture_factory=lambda path: capture_from_voice_note(
                        path,
                        transcribe=state.compute.transcription != "provider_only",
                    ),
                )
            else:
                result = IndriyaRunResult(
                    source_id=state.source_id,
                    profile_id=state.profile_id,
                    status="error",
                    errors=[f"Unsupported source kind: {state.source_kind}"],
                )
        except Exception as exc:  # noqa: BLE001
            result = IndriyaRunResult(
                source_id=state.source_id,
                profile_id=state.profile_id,
                status="error",
                errors=[str(exc)],
            )
        self._log_event(
            "indriya.source.run.completed",
            {
                "source_id": state.source_id,
                "status": result.status,
                "items_seen": result.items_seen,
                "items_ingested": result.items_ingested,
            },
        )
        return result

    def _run_watch_folder_source(self, state: IndriyaSourceState) -> IndriyaRunResult:
        paths = [Path(item) for item in state.config.get("paths") or []]
        total_seen = 0
        total_ingested = 0
        errors: list[str] = []
        artifacts: list[str] = []
        for watch_root in paths:
            files = collect_watch_files(
                watch_root,
                supported_extensions=tuple(self.settings.ingest.supported_extensions),
                skip_hidden=self.settings.ingest.skip_hidden,
            )
            total_seen += len(files)
            for file_path in files:
                pipeline_result = self._process_capture(
                    capture_from_file(file_path),
                )
                if pipeline_result.status not in {CaptureStatus.FAILED, CaptureStatus.DUPLICATE}:
                    total_ingested += 1
                if pipeline_result.error:
                    errors.append(pipeline_result.error)
                artifacts.extend(
                    self._finalize_file(
                        file_path,
                        watch_root,
                        state,
                        pipeline_result,
                        extra_metadata={"source_kind": state.source_kind},
                    )
                )
        return IndriyaRunResult(
            source_id=state.source_id,
            profile_id=state.profile_id,
            status="degraded" if errors else "ok",
            items_seen=total_seen,
            items_ingested=total_ingested,
            errors=errors,
            artifacts=artifacts,
        )

    def _run_json_dropfolder_source(
        self,
        state: IndriyaSourceState,
        capture_builder: Callable[[dict[str, Any]], RawCapture],
    ) -> IndriyaRunResult:
        watch_root = Path(str(state.config.get("path") or "")).resolve()
        files = collect_watch_files(
            watch_root,
            supported_extensions=(".json",),
            skip_hidden=True,
        )
        total_ingested = 0
        errors: list[str] = []
        artifacts: list[str] = []
        for file_path in files:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
            result = self._process_capture(capture_builder(payload))
            if result.status not in {CaptureStatus.FAILED, CaptureStatus.DUPLICATE}:
                total_ingested += 1
            if result.error:
                errors.append(result.error)
            artifacts.extend(
                self._finalize_file(
                    file_path,
                    watch_root,
                    state,
                    result,
                    extra_metadata={"source_kind": state.source_kind},
                )
            )
        return IndriyaRunResult(
            source_id=state.source_id,
            profile_id=state.profile_id,
            status="degraded" if errors else "ok",
            items_seen=len(files),
            items_ingested=total_ingested,
            errors=errors,
            artifacts=artifacts,
        )

    def _run_media_dropfolder_source(
        self,
        state: IndriyaSourceState,
        *,
        supported_extensions: tuple[str, ...],
        capture_factory: Callable[[Path], RawCapture],
    ) -> IndriyaRunResult:
        watch_root = Path(str(state.config.get("path") or "")).resolve()
        files = collect_watch_files(
            watch_root,
            supported_extensions=supported_extensions,
            skip_hidden=True,
        )
        total_ingested = 0
        errors: list[str] = []
        artifacts: list[str] = []
        for file_path in files:
            result = self._process_capture(capture_factory(file_path))
            if result.status not in {CaptureStatus.FAILED, CaptureStatus.DUPLICATE}:
                total_ingested += 1
            if result.error:
                errors.append(result.error)
            artifacts.extend(
                self._finalize_file(
                    file_path,
                    watch_root,
                    state,
                    result,
                    extra_metadata={"source_kind": state.source_kind},
                )
            )
        return IndriyaRunResult(
            source_id=state.source_id,
            profile_id=state.profile_id,
            status="degraded" if errors else "ok",
            items_seen=len(files),
            items_ingested=total_ingested,
            errors=errors,
            artifacts=artifacts,
        )

    def _run_browser_localhost_source(self, state: IndriyaSourceState) -> IndriyaRunResult:
        queued = self._receiver.drain() if self._receiver is not None else []
        total_ingested = 0
        errors: list[str] = []
        artifacts: list[str] = []
        for capture in queued:
            result = self._process_capture(capture)
            if result.status not in {CaptureStatus.FAILED, CaptureStatus.DUPLICATE}:
                total_ingested += 1
            if result.error:
                errors.append(result.error)
            if result.vault_path:
                artifacts.append(result.vault_path)
        return IndriyaRunResult(
            source_id=state.source_id,
            profile_id=state.profile_id,
            status="degraded" if errors else "ok",
            items_seen=len(queued),
            items_ingested=total_ingested,
            errors=errors,
            artifacts=artifacts,
        )

    def _run_apple_mail_flagged_source(self, state: IndriyaSourceState) -> IndriyaRunResult:
        result = self.apple_service.find_flagged_mail(
            days=int(state.config.get("days") or 7),
            limit=int(state.config.get("limit") or 20),
        )
        captures = [capture_from_apple_mail(item) for item in result.messages]
        return self._run_capture_batch(state, captures)

    def _run_apple_calendar_source(self, state: IndriyaSourceState) -> IndriyaRunResult:
        bundle = self.apple_service.get_next_meeting_and_related_unread_emails()
        captures = [capture_from_next_meeting_context(bundle)] if bundle.event is not None else []
        return self._run_capture_batch(state, captures)

    def _run_apple_reminders_source(self, state: IndriyaSourceState) -> IndriyaRunResult:
        due_before = datetime.now(UTC) + timedelta(
            days=int(state.config.get("due_within_days") or 7)
        )
        reminders = self.apple_service.list_open_reminders(
            due_before=due_before,
            limit=int(state.config.get("limit") or 20),
        )
        captures = [capture_from_apple_reminder(item) for item in reminders]
        return self._run_capture_batch(state, captures)

    def _run_capture_batch(
        self,
        state: IndriyaSourceState,
        captures: list[RawCapture],
    ) -> IndriyaRunResult:
        total_ingested = 0
        errors: list[str] = []
        artifacts: list[str] = []
        for capture in captures:
            result = self._process_capture(capture)
            if result.status not in {CaptureStatus.FAILED, CaptureStatus.DUPLICATE}:
                total_ingested += 1
            if result.error:
                errors.append(result.error)
            if result.vault_path:
                artifacts.append(result.vault_path)
        return IndriyaRunResult(
            source_id=state.source_id,
            profile_id=state.profile_id,
            status="degraded" if errors else "ok",
            items_seen=len(captures),
            items_ingested=total_ingested,
            errors=errors,
            artifacts=artifacts,
        )

    def _process_capture(self, capture: RawCapture) -> PipelineResult:
        return process_capture(
            capture,
            capture_store=self.capture_store,
            vault_root=self.settings.paths.vault,
            event_log=self.event_log,
            vector_store=self.vector_store,
            entity_registry_path=self.settings.capture.entity_registry_path,
        )

    def _finalize_file(
        self,
        file_path: Path,
        watch_root: Path,
        state: IndriyaSourceState,
        result: PipelineResult,
        *,
        extra_metadata: dict[str, Any],
    ) -> list[str]:
        archive_enabled = bool(state.config.get("archive", True))
        quarantine_enabled = bool(state.config.get("quarantine", True))
        archive_root = (watch_root / "archive").resolve()
        quarantine_root = (watch_root / "quarantine").resolve()
        disposition = "left_in_place"
        final_path = file_path
        if result.status == CaptureStatus.FAILED and quarantine_enabled:
            final_path = quarantine_failed_file(file_path, quarantine_root)
            disposition = "quarantined"
        elif result.status != CaptureStatus.FAILED and archive_enabled:
            final_path = archive_processed_file(file_path, archive_root)
            disposition = "archived"
        artifacts = [str(final_path)]
        if disposition != "left_in_place":
            manifest = write_watch_manifest(
                final_path,
                original_path=str(file_path),
                disposition=disposition,
                status=result.status.value,
                capture_id=result.capture_id,
                vault_path=result.vault_path,
                error=result.error,
                metadata=extra_metadata,
            )
            artifacts.append(str(manifest))
        return artifacts

    def _ensure_runtime_dirs(self) -> None:
        for profile in self.profiles.values():
            if profile.source_kind in {
                "browser_clip_dropfolder",
                "screenshots",
                "voice_notes",
            }:
                path = Path(str(profile.config.get("path") or "")).resolve()
                path.mkdir(parents=True, exist_ok=True)

    def _source_types_for_filter(self, source_ids: list[str] | None) -> set[SourceType]:
        if not source_ids:
            return set()
        requested: set[SourceType] = set()
        for source_id in source_ids:
            state = self.store.get(source_id)
            if state is None:
                continue
            requested.update(_SOURCE_KIND_CAPTURE_TYPES.get(state.source_kind, set()))
        return requested

    def _capture_context_item(self, capture: RawCapture) -> dict[str, Any]:
        return {
            "capture_id": capture.capture_id,
            "captured_at": capture.captured_at.isoformat(),
            "source_type": capture.source_type.value,
            "source_ref": capture.source_ref,
            "title_hint": capture.title_hint,
            "status": capture.status.value,
            "project_hint": capture.project_hint,
            "people_hint": list(capture.people_hint),
            "tags": list(capture.tags),
            "preview": _preview_text(capture.raw_text),
            "metadata": capture.metadata,
        }

    def _highlight_line(self, item: dict[str, Any]) -> str:
        title = str(item.get("title_hint") or item.get("source_ref") or item.get("capture_id"))
        source_type = str(item.get("source_type") or "unknown")
        project = str(item.get("project_hint") or "").strip()
        preview = str(item.get("preview") or "").strip()
        parts = [f"{source_type}: {title}"]
        if project:
            parts.append(f"project={project}")
        if preview:
            parts.append(preview)
        return " | ".join(parts)

    def _log_event(self, event_type: str, inputs: dict[str, Any]) -> None:
        try:
            self.event_log.log_event(
                event_type=event_type,
                actor="indriya",
                inputs=inputs,
                outputs={},
                status="completed",
            )
        except Exception:
            return


_SOURCE_KIND_CAPTURE_TYPES = {
    "watch_folder": {SourceType.FILE},
    "browser_clip_localhost": {SourceType.BROWSER_CLIP},
    "browser_clip_dropfolder": {SourceType.BROWSER_CLIP},
    "apple_mail_flagged": {SourceType.APPLE_MAIL},
    "apple_calendar_next": {SourceType.APPLE_MEETING_CONTEXT},
    "apple_reminders_due": {SourceType.APPLE_REMINDER},
    "screenshots": {SourceType.SCREENSHOT},
    "voice_notes": {SourceType.VOICE_NOTE},
}


def _preview_text(raw_text: str | None, *, max_chars: int = 160) -> str:
    if not raw_text:
        return ""
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    if not lines:
        return ""
    candidate = ""
    for line in lines:
        if not line.startswith("#"):
            candidate = line
            break
    if not candidate:
        candidate = lines[0]
    return candidate[: max_chars - 3] + "..." if len(candidate) > max_chars else candidate
