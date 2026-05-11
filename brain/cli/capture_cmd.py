"""CLI commands: sb note, sb clip, sb watch, and capture queue/status operations."""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import typer
from rich.table import Table

from brain.cli._factory import console, get_capture_store, get_event_log, get_vector_store
from brain.config import get_settings
from brain.ingest.models import CaptureStatus, RawCapture, SourceType, UserIntent


def _resolve_intent(
    *, meeting: bool = False, decision: bool = False, task: bool = False
) -> UserIntent:
    if meeting:
        return UserIntent.MEETING
    if decision:
        return UserIntent.DECISION
    if task:
        return UserIntent.TASK
    return UserIntent.NOTE


def _intent_from_name(name: str | None) -> UserIntent:
    """Map a stored manifest intent name back to ``UserIntent``."""
    if not name:
        return UserIntent.UNKNOWN
    try:
        return UserIntent(name)
    except ValueError:
        return UserIntent.UNKNOWN


def _result_payload(
    capture: RawCapture,
    result: object,
    *,
    defer: bool,
) -> dict[str, object]:
    return {
        "capture_id": result.capture_id,
        "status": result.status.value,
        "note_id": result.note_id,
        "vault_path": result.vault_path,
        "related_note_ids": result.related_note_ids,
        "related_vault_paths": result.related_vault_paths,
        "error": result.error,
        "deferred": defer,
        "source_type": capture.source_type.value,
        "source_ref": capture.source_ref,
        "title_hint": capture.title_hint,
        "user_intent": capture.user_intent.value,
        "project_hint": capture.project_hint,
        "tags": capture.tags,
    }


def _resolve_note_capture(
    *,
    text: str | None,
    stdin: bool,
    title: str | None,
    tags: list[str],
    project: str | None,
    meeting: bool,
    decision: bool,
    task: bool,
    file: Path | None,
) -> RawCapture:
    from brain.ingest.adapters.cli_text import (
        capture_from_file as _capture_from_text_file,
    )
    from brain.ingest.adapters.cli_text import (
        capture_from_stdin,
        capture_from_text,
    )

    intent = _resolve_intent(meeting=meeting, decision=decision, task=task)

    if text:
        return capture_from_text(text, title=title, tags=tags, project=project, intent=intent)
    if file:
        if not file.exists():
            raise FileNotFoundError(f"File not found: {file}")
        return _capture_from_text_file(file, title=title, tags=tags, project=project, intent=intent)
    if stdin or not sys.stdin.isatty():
        return capture_from_stdin(title=title, tags=tags, project=project, intent=intent)

    console.print("[dim]Enter note text (Ctrl+D to finish):[/dim]")
    try:
        lines = []
        while True:
            lines.append(input())
    except EOFError:
        pass
    body = "\n".join(lines)
    if not body.strip():
        raise ValueError("No text provided.")
    return capture_from_text(body, title=title, tags=tags, project=project, intent=intent)


def _resolve_meeting_capture(
    *,
    title: str,
    transcript_file: Path | None,
    text: str | None,
    project: str | None,
    people: str | None,
    tags: list[str],
    date: str | None,
) -> RawCapture:
    from brain.ingest.adapters.meeting import capture_from_meeting

    if text:
        transcript = text
    elif transcript_file:
        if not transcript_file.exists():
            raise FileNotFoundError(f"File not found: {transcript_file}")
        transcript = transcript_file.read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        transcript = sys.stdin.read()
    else:
        raise ValueError("Provide --text, --file, or pipe text via stdin.")

    if not transcript.strip():
        raise ValueError("Empty transcript.")

    people_list = [person.strip() for person in (people or "").split(",") if person.strip()]
    return capture_from_meeting(
        transcript,
        title=title,
        people=people_list,
        project=project,
        date=date,
        tags=tags,
    )


def _capture_from_url(
    *,
    url: str,
    title: str | None,
    note: str | None,
    tags: list[str],
    project: str | None,
) -> RawCapture:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid URL: {url}")

    label = title or parsed.netloc
    lines = [
        f"# Web Capture: {label}",
        "",
        f"URL: {url}",
    ]
    if note:
        lines.extend(["", "## Note", "", note.strip()])

    capture = RawCapture(
        source_type=SourceType.URL,
        source_ref=url,
        title_hint=label,
        raw_text="\n".join(lines).strip(),
        tags=tags,
        project_hint=project,
        user_intent=UserIntent.REFERENCE,
        metadata={"url_capture": {"url": url}},
    )
    capture.compute_checksum()
    return capture


def _process_queued_captures(limit: int) -> list[dict[str, object]]:
    """Process up to ``limit`` persisted captures from the deferred queue."""
    from brain.ingest.pipeline import process_capture

    store = get_capture_store()
    settings = get_settings()
    queued = store.by_status(CaptureStatus.PERSISTED)[:limit]

    results: list[dict[str, object]] = []
    for capture in queued:
        capture.failure_reason = None
        result = process_capture(
            capture,
            capture_store=store,
            vault_root=settings.paths.vault,
            event_log=get_event_log(),
            vector_store=get_vector_store(),
            entity_registry_path=settings.capture.entity_registry_path,
            start_from_persisted=True,
        )
        results.append(
            {
                "capture_id": result.capture_id,
                "status": result.status.value,
                "note_id": result.note_id,
                "vault_path": result.vault_path,
                "related_note_ids": result.related_note_ids,
                "related_vault_paths": result.related_vault_paths,
                "error": result.error,
            }
        )
    return results


def _summarize_watch_manifests(
    path: Path, *, limit: int | None = None
) -> tuple[list[dict], dict[str, object]]:
    """Load and summarize watch manifests from one directory."""
    from brain.ingest.adapters.watch_folder import collect_watch_manifests, load_watch_manifest

    manifests = collect_watch_manifests(path)
    if limit is not None:
        manifests = manifests[:limit]

    items: list[dict] = []
    status_counts: dict[str, int] = {}
    disposition_counts: dict[str, int] = {}
    error_counts: dict[str, int] = {}
    retry_total = 0
    missing_files = 0
    stale_count = 0
    repeated_failure_count = 0
    attention_count = 0
    acknowledged_count = 0
    now = datetime.now(timezone.utc)
    for manifest_path in manifests:
        data = load_watch_manifest(manifest_path)
        final_path = Path(str(data.get("final_path") or ""))
        status = str(data.get("status") or "unknown")
        disposition = str(data.get("disposition") or "unknown")
        error = data.get("error")
        retry_count = int(data.get("retry_count") or 0)
        exists = final_path.exists()
        attention = _manifest_attention(data, now=now)
        acknowledged_at = data.get("acknowledged_at")

        status_counts[status] = status_counts.get(status, 0) + 1
        disposition_counts[disposition] = disposition_counts.get(disposition, 0) + 1
        if error:
            error_counts[str(error)] = error_counts.get(str(error), 0) + 1
        retry_total += retry_count
        if not exists:
            missing_files += 1
        if acknowledged_at:
            acknowledged_count += 1
        if "stale" in attention["reasons"]:
            stale_count += 1
        if "repeated_failures" in attention["reasons"]:
            repeated_failure_count += 1
        if attention["reasons"]:
            attention_count += 1

        items.append(
            {
                "manifest_path": str(manifest_path),
                "file_path": str(final_path),
                "exists": exists,
                "recorded_at": data.get("recorded_at"),
                "last_updated_at": data.get("last_updated_at"),
                "status": status,
                "disposition": disposition,
                "capture_id": data.get("capture_id"),
                "retry_count": retry_count,
                "error": error,
                "acknowledged_at": acknowledged_at,
                "acknowledgment_note": data.get("acknowledgment_note"),
                "age_hours": attention["age_hours"],
                "attention_reasons": attention["reasons"],
            }
        )

    summary: dict[str, object] = {
        "total": len(items),
        "status_counts": status_counts,
        "disposition_counts": disposition_counts,
        "retry_total": retry_total,
        "missing_files": missing_files,
        "acknowledged_count": acknowledged_count,
        "stale_count": stale_count,
        "repeated_failure_count": repeated_failure_count,
        "attention_count": attention_count,
        "top_errors": [
            {"error": error, "count": count}
            for error, count in sorted(
                error_counts.items(), key=lambda item: item[1], reverse=True
            )[:5]
        ],
    }
    return items, summary


def _manifest_attention(
    data: dict,
    *,
    now: datetime,
    older_than_hours: int = 24,
    min_retries: int = 2,
    include_acknowledged: bool = False,
) -> dict[str, object]:
    """Classify whether a manifest should be escalated for operator attention."""
    recorded = (
        data.get("status_updated_at") or data.get("last_updated_at") or data.get("recorded_at")
    )
    age_hours = 0.0
    if recorded:
        try:
            age_hours = max(
                (now - datetime.fromisoformat(str(recorded))).total_seconds() / 3600.0, 0.0
            )
        except ValueError:
            age_hours = 0.0

    reasons: list[str] = []
    acknowledged = bool(data.get("acknowledged_at"))
    if acknowledged and not include_acknowledged:
        return {"age_hours": round(age_hours, 2), "reasons": [], "acknowledged": True}
    if str(data.get("disposition") or "") == "quarantined" and age_hours >= older_than_hours:
        reasons.append("stale")
    if int(data.get("retry_count") or 0) >= min_retries:
        reasons.append("repeated_failures")

    return {"age_hours": round(age_hours, 2), "reasons": reasons, "acknowledged": acknowledged}


def _log_watch_outcome(
    event_log,
    *,
    event_type: str | None = None,
    disposition: str,
    original_path: str,
    final_path: str | None,
    manifest_path: str | None,
    capture_id: str | None,
    status: str,
    vault_path: str | None,
    error: str | None,
) -> None:
    """Record one watch-folder file outcome in the canonical event log."""
    if event_log is None:
        return
    try:
        event_log.log_event(
            event_type=event_type or f"capture.watch.{disposition}",
            actor="watch_inbox",
            inputs={
                "original_path": original_path,
                "capture_id": capture_id,
                "status": status,
            },
            outputs={
                "final_path": final_path,
                "manifest_path": manifest_path,
                "vault_path": vault_path,
                "error": error,
            },
            artifacts=[path for path in (final_path, manifest_path) if path],
            status="completed" if status != CaptureStatus.FAILED.value else "failed",
            latency_ms=0,
        )
    except Exception:
        pass


def _run_pipeline(capture: RawCapture, *, json_out: bool = False, defer: bool = False) -> None:
    """Run capture through the normalization pipeline and print result."""
    from brain.ingest.pipeline import persist_capture, process_capture

    settings = get_settings()
    store = get_capture_store()
    event_log = get_event_log()
    if defer:
        result = persist_capture(
            capture,
            capture_store=store,
            event_log=event_log,
        )
    else:
        result = process_capture(
            capture,
            capture_store=store,
            vault_root=settings.paths.vault,
            event_log=event_log,
            vector_store=get_vector_store(),
            entity_registry_path=settings.capture.entity_registry_path,
        )

    if json_out:
        typer.echo(json.dumps(_result_payload(capture, result, defer=defer), indent=2))
        return

    if result.status == CaptureStatus.DUPLICATE:
        console.print(f"[yellow]Duplicate[/yellow] of {result.duplicate_of}")
        return

    if result.status == CaptureStatus.FAILED:
        console.print(f"[red]Failed:[/red] {result.error}")
        raise typer.Exit(1)

    if defer and result.status == CaptureStatus.PERSISTED:
        console.print(f"[green]Queued[/green] {result.capture_id}")
        return

    console.print(f"[green]Captured[/green] {result.capture_id}")
    if result.vault_path:
        console.print(f"  → vault/{result.vault_path}")


def register(app: typer.Typer) -> None:
    # ------------------------------------------------------------------
    # sb note
    # ------------------------------------------------------------------
    @app.command("note")
    def note_cmd(
        text: Optional[str] = typer.Argument(
            None, help="Note text (omit to read from stdin or editor)"
        ),
        stdin: bool = typer.Option(False, "--stdin", help="Read from stdin"),
        title: Optional[str] = typer.Option(None, "--title", "-t", help="Note title"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        project: Optional[str] = typer.Option(None, "--project", "-p", help="Project name"),
        meeting: bool = typer.Option(False, "--meeting", help="Mark as meeting note"),
        decision: bool = typer.Option(False, "--decision", help="Mark as decision"),
        task: bool = typer.Option(False, "--task", help="Mark as task"),
        file: Optional[Path] = typer.Option(None, "--file", "-f", help="Read text from file"),
        defer: bool = typer.Option(False, "--defer", help="Persist now and process later"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Quick-capture a note into SecondBrain."""
        tags = list(tag) if tag else []
        try:
            capture = _resolve_note_capture(
                text=text,
                stdin=stdin,
                title=title,
                tags=tags,
                project=project,
                meeting=meeting,
                decision=decision,
                task=task,
                file=file,
            )
        except (FileNotFoundError, ValueError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        _run_pipeline(capture, json_out=json_out, defer=defer)

    # ------------------------------------------------------------------
    # sb clip
    # ------------------------------------------------------------------
    @app.command("clip")
    def clip_cmd(
        title: Optional[str] = typer.Option(
            None, "--title", "-t", help="Title for the clipped content"
        ),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        project: Optional[str] = typer.Option(None, "--project", "-p", help="Project name"),
        defer: bool = typer.Option(False, "--defer", help="Persist now and process later"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Capture clipboard contents into SecondBrain."""
        from brain.ingest.adapters.clipboard import capture_from_clipboard

        tags = list(tag) if tag else []

        try:
            capture = capture_from_clipboard(title=title, tags=tags, project=project)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        _run_pipeline(capture, json_out=json_out, defer=defer)

    # ------------------------------------------------------------------
    # sb watch
    # ------------------------------------------------------------------
    @app.command("watch")
    def watch_cmd(
        path: Path = typer.Argument(..., help="Drop-folder path to ingest"),
        once: bool = typer.Option(False, "--once", help="Process the current folder contents once"),
        interval_seconds: int = typer.Option(
            30, "--interval-seconds", help="Polling interval when not using --once"
        ),
        archive: bool = typer.Option(
            True, "--archive/--no-archive", help="Move processed files to an archive folder"
        ),
        archive_dir: Optional[Path] = typer.Option(
            None, "--archive-dir", help="Archive folder (defaults to <path>/archive)"
        ),
        quarantine: bool = typer.Option(
            True, "--quarantine/--no-quarantine", help="Move failed files to a quarantine folder"
        ),
        quarantine_dir: Optional[Path] = typer.Option(
            None, "--quarantine-dir", help="Quarantine folder (defaults to <path>/quarantine)"
        ),
        meeting: bool = typer.Option(
            False, "--meeting", help="Treat imported files as meeting captures"
        ),
        project: Optional[str] = typer.Option(None, "--project", "-p", help="Project name"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        defer: bool = typer.Option(
            True,
            "--defer/--process-now",
            help="Queue captures immediately instead of fully processing inline",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Watch a drop folder and ingest supported files."""
        from brain.ingest.adapters.file_import import capture_from_file
        from brain.ingest.adapters.watch_folder import (
            archive_processed_file,
            collect_watch_files,
            quarantine_failed_file,
            write_watch_manifest,
        )
        from brain.ingest.pipeline import persist_capture, process_capture

        settings = get_settings()
        watch_root = path.resolve()
        archive_root = (archive_dir or (watch_root / "archive")).resolve()
        quarantine_root = (quarantine_dir or (watch_root / "quarantine")).resolve()
        tags = list(tag) if tag else []
        intent = UserIntent.MEETING if meeting else UserIntent.UNKNOWN
        store = get_capture_store()
        event_log = get_event_log()
        vector_store = get_vector_store()

        def _drain_once() -> list[dict[str, str | None]]:
            files = collect_watch_files(
                watch_root,
                supported_extensions=tuple(settings.ingest.supported_extensions),
                skip_hidden=settings.ingest.skip_hidden,
            )
            results: list[dict[str, str | None]] = []
            for file_path in files:
                archived_to: str | None = None
                quarantined_to: str | None = None
                manifest_path: str | None = None
                disposition = "left_in_place"
                result_status = CaptureStatus.FAILED.value
                capture_id: str | None = None
                vault_path: str | None = None
                error: str | None = None
                try:
                    cap = capture_from_file(file_path, tags=tags, project=project, intent=intent)
                    capture_id = cap.capture_id
                    if defer:
                        result = persist_capture(
                            cap,
                            capture_store=store,
                            event_log=event_log,
                        )
                    else:
                        result = process_capture(
                            cap,
                            capture_store=store,
                            vault_root=settings.paths.vault,
                            event_log=event_log,
                            vector_store=vector_store,
                            entity_registry_path=settings.capture.entity_registry_path,
                        )
                    result_status = result.status.value
                    vault_path = result.vault_path
                    error = result.error
                except Exception as exc:
                    error = str(exc)

                if result_status == CaptureStatus.FAILED.value:
                    if quarantine:
                        quarantined_to = str(quarantine_failed_file(file_path, quarantine_root))
                        disposition = "quarantined"
                elif archive:
                    archived_to = str(archive_processed_file(file_path, archive_root))
                    disposition = "archived"

                final_path = archived_to or quarantined_to or str(file_path)
                if disposition != "left_in_place":
                    manifest_path = str(
                        write_watch_manifest(
                            final_path,
                            original_path=str(file_path),
                            disposition=disposition,
                            status=result_status,
                            capture_id=capture_id,
                            vault_path=vault_path,
                            error=error,
                            metadata={
                                "user_intent": intent.value,
                                "project": project,
                                "tags": tags,
                            },
                        )
                    )

                _log_watch_outcome(
                    event_log,
                    disposition=disposition,
                    original_path=str(file_path),
                    final_path=final_path,
                    manifest_path=manifest_path,
                    capture_id=capture_id,
                    status=result_status,
                    vault_path=vault_path,
                    error=error,
                )

                results.append(
                    {
                        "file": str(file_path),
                        "capture_id": capture_id,
                        "status": result_status,
                        "vault_path": vault_path,
                        "error": error,
                        "archived_to": archived_to,
                        "quarantined_to": quarantined_to,
                        "manifest_path": manifest_path,
                        "disposition": disposition,
                    }
                )
            return results

        if once:
            results = _drain_once()
            if json_out:
                typer.echo(json.dumps({"results": results}, indent=2))
                return
            for result in results:
                status = result["status"]
                file_name = Path(result["file"] or "").name
                if status == CaptureStatus.FAILED.value:
                    if result["quarantined_to"]:
                        console.print(
                            f"[red]fail[/red] {file_name}: {result['error']} [dim](quarantined)[/dim]"  # noqa: E501
                        )
                    else:
                        console.print(f"[red]fail[/red] {file_name}: {result['error']}")
                elif status == CaptureStatus.DUPLICATE.value:
                    console.print(f"[yellow]skip[/yellow] {file_name} (duplicate)")
                elif status == CaptureStatus.PERSISTED.value:
                    console.print(f"[green]queued[/green] {file_name}")
                else:
                    console.print(f"[green]ok[/green] {file_name}")
            return

        console.print(f"[bold green]Watching[/bold green] {watch_root}")
        try:
            while True:
                results = _drain_once()
                if not json_out:
                    for result in results:
                        file_name = Path(result["file"] or "").name
                        console.print(f"[dim]processed[/dim] {file_name} -> {result['status']}")
                time.sleep(max(interval_seconds, 1))
        except KeyboardInterrupt:
            console.print("\n[dim]Stopped watching.[/dim]")

    # ------------------------------------------------------------------
    # sb capture (sub-app)
    # ------------------------------------------------------------------
    capture_app = typer.Typer(help="Capture management and status.")
    app.add_typer(capture_app, name="capture")

    @capture_app.command("note")
    def capture_note(
        text: Optional[str] = typer.Argument(
            None, help="Note text (omit to read from stdin or editor)"
        ),
        stdin: bool = typer.Option(False, "--stdin", help="Read from stdin"),
        title: Optional[str] = typer.Option(None, "--title", "-t", help="Note title"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        project: Optional[str] = typer.Option(None, "--project", "-p", help="Project name"),
        meeting: bool = typer.Option(False, "--meeting", help="Mark as meeting note"),
        decision: bool = typer.Option(False, "--decision", help="Mark as decision"),
        task: bool = typer.Option(False, "--task", help="Mark as task"),
        file: Optional[Path] = typer.Option(None, "--file", "-f", help="Read text from file"),
        defer: bool = typer.Option(False, "--defer", help="Persist now and process later"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Canonical note capture path."""
        tags = list(tag) if tag else []
        try:
            capture = _resolve_note_capture(
                text=text,
                stdin=stdin,
                title=title,
                tags=tags,
                project=project,
                meeting=meeting,
                decision=decision,
                task=task,
                file=file,
            )
        except (FileNotFoundError, ValueError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        _run_pipeline(capture, json_out=json_out, defer=defer)

    @capture_app.command("clip")
    def capture_clip(
        title: Optional[str] = typer.Option(
            None, "--title", "-t", help="Title for the clipped content"
        ),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        project: Optional[str] = typer.Option(None, "--project", "-p", help="Project name"),
        defer: bool = typer.Option(False, "--defer", help="Persist now and process later"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Canonical clipboard capture path."""
        from brain.ingest.adapters.clipboard import capture_from_clipboard

        tags = list(tag) if tag else []
        try:
            capture = capture_from_clipboard(title=title, tags=tags, project=project)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        _run_pipeline(capture, json_out=json_out, defer=defer)

    @capture_app.command("file")
    def capture_file(
        path: Path = typer.Argument(..., help="File to capture"),
        title: Optional[str] = typer.Option(None, "--title", "-t", help="Optional title override"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        project: Optional[str] = typer.Option(None, "--project", "-p", help="Project name"),
        meeting: bool = typer.Option(False, "--meeting", help="Treat file as meeting capture"),
        decision: bool = typer.Option(False, "--decision", help="Treat file as decision input"),
        task: bool = typer.Option(False, "--task", help="Treat file as task input"),
        defer: bool = typer.Option(False, "--defer", help="Persist now and process later"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Canonical file capture path for docs, notes, and transcripts."""
        from brain.ingest.adapters.file_import import capture_from_file

        tags = list(tag) if tag else []
        intent = _resolve_intent(meeting=meeting, decision=decision, task=task)
        try:
            capture = capture_from_file(path, tags=tags, project=project, intent=intent)
        except FileNotFoundError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        if title:
            capture.title_hint = title
        _run_pipeline(capture, json_out=json_out, defer=defer)

    @capture_app.command("meeting")
    def capture_meeting(
        title: str = typer.Option(..., "--title", "-t", help="Meeting title"),
        file: Optional[Path] = typer.Option(
            None, "--file", "-f", help="Path to transcript or notes file"
        ),
        text: Optional[str] = typer.Option(None, "--text", help="Inline transcript text"),
        project: Optional[str] = typer.Option(None, "--project", "-p", help="Project name"),
        people: Optional[str] = typer.Option(
            None, "--people", help="Comma-separated participant names"
        ),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        date: Optional[str] = typer.Option(None, "--date", help="Meeting date (YYYY-MM-DD)"),
        defer: bool = typer.Option(False, "--defer", help="Persist now and process later"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Canonical meeting capture path."""
        tags = list(tag) if tag else []
        try:
            capture = _resolve_meeting_capture(
                title=title,
                transcript_file=file,
                text=text,
                project=project,
                people=people,
                tags=tags,
                date=date,
            )
        except (FileNotFoundError, ValueError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        _run_pipeline(capture, json_out=json_out, defer=defer)

    @capture_app.command("web")
    def capture_web(
        url: str = typer.Argument(..., help="Web URL to capture as a reference artifact"),
        title: Optional[str] = typer.Option(None, "--title", "-t", help="Optional title override"),
        note: Optional[str] = typer.Option(None, "--note", help="Short operator note"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        project: Optional[str] = typer.Option(None, "--project", "-p", help="Project name"),
        defer: bool = typer.Option(False, "--defer", help="Persist now and process later"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Capture a URL and operator note into the unified capture pipeline."""
        tags = list(tag) if tag else []
        try:
            capture = _capture_from_url(
                url=url,
                title=title,
                note=note,
                tags=tags,
                project=project,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        _run_pipeline(capture, json_out=json_out, defer=defer)

    @capture_app.command("status")
    def capture_status(
        limit: int = typer.Option(20, "--limit", "-n", help="Number of recent captures"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show recent capture status and summary counts."""
        store = get_capture_store()
        counts = store.status_counts()
        recent = store.recent(limit=limit)

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "counts": counts,
                        "recent": [
                            {
                                "capture_id": c.capture_id,
                                "status": c.status.value,
                                "source_type": c.source_type.value,
                                "title_hint": c.title_hint,
                                "captured_at": c.captured_at.isoformat(),
                            }
                            for c in recent
                        ],
                    },
                    indent=2,
                )
            )
            return

        # Summary counts
        total = sum(counts.values())
        console.print(f"[bold]Captures:[/bold] {total} total")
        for status_name, cnt in sorted(counts.items()):
            color = {
                "indexed": "green",
                "normalized": "green",
                "failed": "red",
                "duplicate": "yellow",
            }.get(status_name, "white")
            console.print(f"  [{color}]{status_name}[/{color}]: {cnt}")

        if not recent:
            console.print("\n[dim]No captures yet.[/dim]")
            return

        console.print("")
        table = Table(title=f"Recent Captures (last {limit})")
        table.add_column("ID", style="dim", max_width=16)
        table.add_column("Status", style="cyan")
        table.add_column("Source", style="white")
        table.add_column("Title", max_width=40)
        table.add_column("When", style="dim")

        for c in recent:
            status_style = {
                "indexed": "[green]indexed[/green]",
                "normalized": "[green]normalized[/green]",
                "failed": "[red]failed[/red]",
                "duplicate": "[yellow]duplicate[/yellow]",
            }.get(c.status.value, c.status.value)

            table.add_row(
                c.capture_id[:16],
                status_style,
                c.source_type.value,
                (c.title_hint or "")[:40],
                c.captured_at.strftime("%Y-%m-%d %H:%M"),
            )
        console.print(table)

    @capture_app.command("retry")
    def capture_retry(
        failed_only: bool = typer.Option(
            True,
            "--failed/--all",
            help="Retry only failed captures (--all retries failed + persisted + classified)",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Re-process captures through the pipeline."""
        from brain.ingest.pipeline import process_capture

        store = get_capture_store()
        settings = get_settings()
        if failed_only:
            captures = store.by_status(CaptureStatus.FAILED)
        else:
            # Retry anything that didn't reach indexed/normalized
            captures = (
                store.by_status(CaptureStatus.FAILED)
                + store.by_status(CaptureStatus.PERSISTED)
                + store.by_status(CaptureStatus.CLASSIFIED)
            )

        if not captures:
            console.print("[dim]No failed captures to retry.[/dim]")
            return

        console.print(f"Retrying {len(captures)} failed capture(s)...")
        results = []
        for cap in captures:
            cap.status = CaptureStatus.RECEIVED
            cap.failure_reason = None
            r = process_capture(
                cap,
                capture_store=store,
                vault_root=settings.paths.vault,
                event_log=get_event_log(),
                vector_store=get_vector_store(),
                entity_registry_path=settings.capture.entity_registry_path,
            )
            results.append(r)

        succeeded = sum(1 for r in results if r.status not in (CaptureStatus.FAILED,))
        still_failed = len(results) - succeeded

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "retried": len(results),
                        "succeeded": succeeded,
                        "still_failed": still_failed,
                    },
                    indent=2,
                )
            )
        else:
            console.print(
                f"[green]{succeeded} succeeded[/green], [red]{still_failed} still failed[/red]"
            )

    @capture_app.command("process")
    def capture_process(
        limit: int = typer.Option(20, "--limit", "-n", help="Maximum queued captures to process"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Process deferred captures that were only persisted."""
        results = _process_queued_captures(limit)
        if not results:
            if json_out:
                typer.echo(json.dumps({"processed": 0, "results": []}, indent=2))
            else:
                console.print("[dim]No queued captures to process.[/dim]")
            return

        if json_out:
            typer.echo(json.dumps({"processed": len(results), "results": results}, indent=2))
            return

        succeeded = sum(1 for result in results if result["status"] != CaptureStatus.FAILED.value)
        failed = len(results) - succeeded
        console.print(f"[green]{succeeded} processed[/green], [red]{failed} failed[/red]")

    @capture_app.command("worker")
    def capture_worker(
        once: bool = typer.Option(False, "--once", help="Run one queue-processing cycle and exit"),
        batch_size: int = typer.Option(
            20, "--batch-size", help="Maximum queued captures to process per cycle"
        ),
        interval_seconds: int = typer.Option(
            10, "--interval-seconds", help="Sleep interval between queue-processing cycles"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run a background worker for deferred capture normalization."""
        cycles = 0
        total_processed = 0
        total_failed = 0
        all_results: list[dict[str, object]] = []

        def _run_cycle() -> list[dict[str, object]]:
            nonlocal cycles, total_processed, total_failed
            cycles += 1
            results = _process_queued_captures(batch_size)
            total_processed += len(results)
            total_failed += sum(
                1 for result in results if result["status"] == CaptureStatus.FAILED.value
            )
            all_results.extend(results)
            return results

        if once:
            results = _run_cycle()
            if json_out:
                typer.echo(
                    json.dumps(
                        {
                            "cycles": cycles,
                            "processed": len(results),
                            "failed": total_failed,
                            "results": results,
                        },
                        indent=2,
                    )
                )
                return
            if not results:
                console.print("[dim]No queued captures to process.[/dim]")
                return
            succeeded = len(results) - total_failed
            console.print(f"[green]{succeeded} processed[/green], [red]{total_failed} failed[/red]")
            return

        console.print("[bold green]Capture worker started[/bold green]")
        try:
            while True:
                results = _run_cycle()
                if json_out:
                    typer.echo(
                        json.dumps(
                            {
                                "cycle": cycles,
                                "processed": len(results),
                                "failed": sum(
                                    1
                                    for result in results
                                    if result["status"] == CaptureStatus.FAILED.value
                                ),
                                "results": results,
                            },
                            indent=2,
                        )
                    )
                elif results:
                    cycle_failed = sum(
                        1 for result in results if result["status"] == CaptureStatus.FAILED.value
                    )
                    console.print(
                        f"[green]cycle {cycles}[/green] processed {len(results) - cycle_failed}, failed {cycle_failed}"  # noqa: E501
                    )
                time.sleep(max(interval_seconds, 1))
        except KeyboardInterrupt:
            if not json_out:
                console.print(
                    f"\n[dim]Stopped worker after {cycles} cycle(s), {total_processed} processed, {total_failed} failed.[/dim]"  # noqa: E501
                )

    @capture_app.command("quarantine-list")
    def capture_quarantine_list(
        path: Path = typer.Argument(..., help="Quarantine directory containing watch manifests"),
        limit: int = typer.Option(50, "--limit", "-n", help="Maximum manifest records to show"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List quarantined watch imports from sidecar manifests."""
        rows, _summary = _summarize_watch_manifests(path, limit=limit)

        if json_out:
            typer.echo(json.dumps({"items": rows}, indent=2))
            return

        if not rows:
            console.print("[dim]No quarantine manifests found.[/dim]")
            return

        table = Table(title=f"Quarantine Items ({len(rows)})")
        table.add_column("File", max_width=36)
        table.add_column("Status", style="cyan")
        table.add_column("When", style="dim")
        table.add_column("Exists", style="white")
        table.add_column("Error", max_width=48)
        for row in rows:
            table.add_row(
                Path(row["file_path"]).name,
                str(row["status"]),
                str(row["recorded_at"] or ""),
                "yes" if row["exists"] else "no",
                str(row["error"] or ""),
            )
        console.print(table)

    @capture_app.command("quarantine-report")
    def capture_quarantine_report(
        path: Path = typer.Argument(..., help="Directory containing quarantine manifests"),
        limit: int = typer.Option(
            200, "--limit", "-n", help="Maximum manifest records to summarize"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Summarize quarantine/archive manifest outcomes for operator review."""
        _items, summary = _summarize_watch_manifests(path, limit=limit)

        if json_out:
            typer.echo(json.dumps(summary, indent=2))
            return

        console.print(f"[bold]Manifest items:[/bold] {summary['total']}")
        console.print(f"[bold]Retries:[/bold] {summary['retry_total']}")
        console.print(f"[bold]Missing files:[/bold] {summary['missing_files']}")
        console.print(f"[bold]Acknowledged:[/bold] {summary['acknowledged_count']}")
        console.print(f"[bold]Needs attention:[/bold] {summary['attention_count']}")
        console.print(f"[bold]Stale items:[/bold] {summary['stale_count']}")
        console.print(f"[bold]Repeated failures:[/bold] {summary['repeated_failure_count']}")

        if summary["status_counts"]:
            console.print("\n[bold]By Status[/bold]")
            for status_name, count in sorted(summary["status_counts"].items()):
                console.print(f"  {status_name}: {count}")

        if summary["disposition_counts"]:
            console.print("\n[bold]By Disposition[/bold]")
            for disposition_name, count in sorted(summary["disposition_counts"].items()):
                console.print(f"  {disposition_name}: {count}")

        if summary["top_errors"]:
            console.print("\n[bold]Top Errors[/bold]")
            for item in summary["top_errors"]:
                console.print(f"  {item['count']}x {item['error']}")

    @capture_app.command("quarantine-stale")
    def capture_quarantine_stale(
        path: Path = typer.Argument(..., help="Directory containing quarantine manifests"),
        older_than_hours: int = typer.Option(
            24, "--older-than-hours", help="Flag quarantined items older than this age"
        ),
        min_retries: int = typer.Option(
            2, "--min-retries", help="Flag items retried at least this many times"
        ),
        include_acknowledged: bool = typer.Option(
            False, "--include-acknowledged", help="Include already acknowledged manifests"
        ),
        limit: int = typer.Option(50, "--limit", "-n", help="Maximum stale items to show"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List quarantined manifests that need operator attention."""
        from brain.ingest.adapters.watch_folder import collect_watch_manifests, load_watch_manifest

        now = datetime.now(timezone.utc)
        rows = []
        for manifest_path in collect_watch_manifests(path):
            data = load_watch_manifest(manifest_path)
            attention = _manifest_attention(
                data,
                now=now,
                older_than_hours=older_than_hours,
                min_retries=min_retries,
                include_acknowledged=include_acknowledged,
            )
            if not attention["reasons"]:
                continue
            rows.append(
                {
                    "manifest_path": str(manifest_path),
                    "file_path": str(data.get("final_path") or ""),
                    "status": data.get("status"),
                    "disposition": data.get("disposition"),
                    "retry_count": int(data.get("retry_count") or 0),
                    "age_hours": attention["age_hours"],
                    "attention_reasons": attention["reasons"],
                    "acknowledged_at": data.get("acknowledged_at"),
                    "acknowledgment_note": data.get("acknowledgment_note"),
                    "error": data.get("error"),
                }
            )
            if len(rows) >= limit:
                break

        if json_out:
            typer.echo(json.dumps({"items": rows}, indent=2))
            return

        if not rows:
            console.print("[dim]No stale or repeated-failure quarantine items.[/dim]")
            return

        table = Table(title=f"Quarantine Attention ({len(rows)})")
        table.add_column("File", max_width=30)
        table.add_column("Status", style="cyan")
        table.add_column("Age (h)", justify="right")
        table.add_column("Retries", justify="right")
        table.add_column("Reasons", max_width=28)
        for row in rows:
            table.add_row(
                Path(str(row["file_path"])).name,
                str(row["status"] or ""),
                str(row["age_hours"]),
                str(row["retry_count"]),
                ", ".join(str(reason) for reason in row["attention_reasons"]),
            )
        console.print(table)

    @capture_app.command("quarantine-ack")
    def capture_quarantine_ack(
        manifest_path: Path = typer.Argument(..., help="Path to a quarantine manifest sidecar"),
        note: Optional[str] = typer.Option(None, "--note", help="Optional acknowledgement note"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Acknowledge a quarantined manifest so it stops appearing in attention views."""
        from brain.ingest.adapters.watch_folder import update_watch_manifest

        data = update_watch_manifest(manifest_path, acknowledged=True, note=note)
        _log_watch_outcome(
            get_event_log(),
            event_type="capture.watch.quarantine.acknowledged",
            disposition=str(data.get("disposition") or "quarantined"),
            original_path=str(data.get("original_path") or ""),
            final_path=str(data.get("final_path") or ""),
            manifest_path=str(Path(manifest_path).resolve()),
            capture_id=data.get("capture_id"),
            status=str(data.get("status") or ""),
            vault_path=data.get("vault_path"),
            error=data.get("error"),
        )

        payload = {
            "manifest_path": str(Path(manifest_path).resolve()),
            "acknowledged_at": data.get("acknowledged_at"),
            "acknowledgment_note": data.get("acknowledgment_note"),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Acknowledged[/green] {payload['manifest_path']}")

    @capture_app.command("quarantine-unack")
    def capture_quarantine_unack(
        manifest_path: Path = typer.Argument(..., help="Path to a quarantine manifest sidecar"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Remove acknowledgement from a quarantined manifest."""
        from brain.ingest.adapters.watch_folder import update_watch_manifest

        data = update_watch_manifest(manifest_path, acknowledged=False)
        _log_watch_outcome(
            get_event_log(),
            event_type="capture.watch.quarantine.unacknowledged",
            disposition=str(data.get("disposition") or "quarantined"),
            original_path=str(data.get("original_path") or ""),
            final_path=str(data.get("final_path") or ""),
            manifest_path=str(Path(manifest_path).resolve()),
            capture_id=data.get("capture_id"),
            status=str(data.get("status") or ""),
            vault_path=data.get("vault_path"),
            error=data.get("error"),
        )

        payload = {
            "manifest_path": str(Path(manifest_path).resolve()),
            "acknowledged_at": data.get("acknowledged_at"),
            "acknowledgment_note": data.get("acknowledgment_note"),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Reopened[/green] {payload['manifest_path']}")

    @capture_app.command("quarantine-retry")
    def capture_quarantine_retry(
        path: Path = typer.Argument(..., help="Quarantine directory containing watch manifests"),
        limit: int = typer.Option(20, "--limit", "-n", help="Maximum quarantined files to retry"),
        archive: bool = typer.Option(
            True, "--archive/--no-archive", help="Move successful retries to an archive folder"
        ),
        archive_dir: Optional[Path] = typer.Option(
            None, "--archive-dir", help="Archive folder for successful retries"
        ),
        defer: bool = typer.Option(
            False, "--defer", help="Persist retried captures now and process them later"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Retry quarantined watch imports from their sidecar manifests."""
        from brain.ingest.adapters.file_import import capture_from_file
        from brain.ingest.adapters.watch_folder import (
            archive_processed_file,
            collect_watch_manifests,
            infer_file_path_from_manifest,
            load_watch_manifest,
            write_watch_manifest,
        )
        from brain.ingest.pipeline import persist_capture, process_capture

        quarantine_root = path.resolve()
        success_archive_root = (archive_dir or (quarantine_root.parent / "archive")).resolve()
        manifests = collect_watch_manifests(quarantine_root)[:limit]
        settings = get_settings()
        store = get_capture_store()
        event_log = get_event_log()
        vector_store = get_vector_store()
        results = []

        for manifest_path in manifests:
            manifest = load_watch_manifest(manifest_path)
            metadata = manifest.get("metadata") or {}
            original_path = str(manifest.get("original_path") or "")
            file_path = Path(
                manifest.get("final_path") or infer_file_path_from_manifest(manifest_path)
            )
            result_status = CaptureStatus.FAILED.value
            capture_id: str | None = None
            vault_path: str | None = None
            error: str | None = None
            archived_to: str | None = None
            new_manifest_path: str | None = None
            disposition = "quarantined"

            if not file_path.exists():
                error = "quarantined file missing"
            else:
                try:
                    capture = capture_from_file(
                        file_path,
                        tags=list(metadata.get("tags") or []),
                        project=metadata.get("project"),
                        intent=_intent_from_name(metadata.get("user_intent")),
                    )
                    capture_id = capture.capture_id
                    if defer:
                        pipeline_result = persist_capture(
                            capture,
                            capture_store=store,
                            event_log=event_log,
                        )
                    else:
                        pipeline_result = process_capture(
                            capture,
                            capture_store=store,
                            vault_root=settings.paths.vault,
                            event_log=event_log,
                            vector_store=vector_store,
                            entity_registry_path=settings.capture.entity_registry_path,
                        )
                    result_status = pipeline_result.status.value
                    vault_path = pipeline_result.vault_path
                    error = pipeline_result.error
                except Exception as exc:
                    error = str(exc)

            if result_status != CaptureStatus.FAILED.value and archive and file_path.exists():
                archived_file = archive_processed_file(file_path, success_archive_root)
                archived_to = str(archived_file)
                disposition = "archived"
                new_manifest_path = str(
                    write_watch_manifest(
                        archived_file,
                        original_path=original_path or str(file_path),
                        disposition=disposition,
                        status=result_status,
                        capture_id=capture_id,
                        vault_path=vault_path,
                        error=error,
                        metadata=metadata,
                        previous=manifest,
                    )
                )
                if Path(manifest_path).exists():
                    Path(manifest_path).unlink()
            else:
                if file_path.exists():
                    new_manifest_path = str(
                        write_watch_manifest(
                            file_path,
                            original_path=original_path or str(file_path),
                            disposition=disposition,
                            status=result_status,
                            capture_id=capture_id,
                            vault_path=vault_path,
                            error=error,
                            metadata=metadata,
                            previous=manifest,
                        )
                    )

            _log_watch_outcome(
                event_log,
                event_type=(
                    "capture.watch.retry.succeeded"
                    if result_status != CaptureStatus.FAILED.value
                    else "capture.watch.retry.failed"
                ),
                disposition=disposition,
                original_path=original_path or str(file_path),
                final_path=archived_to or str(file_path),
                manifest_path=new_manifest_path,
                capture_id=capture_id,
                status=result_status,
                vault_path=vault_path,
                error=error,
            )

            results.append(
                {
                    "manifest_path": str(manifest_path),
                    "file_path": str(file_path),
                    "status": result_status,
                    "capture_id": capture_id,
                    "vault_path": vault_path,
                    "error": error,
                    "disposition": disposition,
                    "archived_to": archived_to,
                    "new_manifest_path": new_manifest_path,
                }
            )

        if json_out:
            typer.echo(json.dumps({"retried": len(results), "results": results}, indent=2))
            return

        if not results:
            console.print("[dim]No quarantine manifests to retry.[/dim]")
            return

        succeeded = sum(1 for result in results if result["status"] != CaptureStatus.FAILED.value)
        failed = len(results) - succeeded
        console.print(f"[green]{succeeded} retried[/green], [red]{failed} failed[/red]")
