"""Ingest commands."""

import json
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Optional

import typer
from rich.console import Console
from rich.table import Table

from brain.cli._factory import (
    console,
    get_context_refinery_service,
    get_event_log,
    get_file_hash_store,
    get_ingest_source_store,
    get_vector_store,
)
from brain.config import get_settings
from brain.ingest import (
    GitIngestOptions,
    IngestFileResult,
    IngestOptions,
    IngestService,
    IngestSummary,
    clone_and_ingest,
)
from brain.utils.hidden_paths import is_hidden_path


def _make_progress_cb(cons: Console) -> Callable[[int, int, str], None]:
    def _cb(indexed: int, total: int, path: str) -> None:
        short = Path(path).name
        cons.print(f"  [{indexed}/{total}] {short}", end="\r")

    return _cb


def _run_ingest(path: Path, recursive: bool, force: bool) -> IngestSummary:
    """Shared ingest logic used by both `ingest` and `refresh`."""
    settings = get_settings()
    event_log = get_event_log()
    vector_store = get_vector_store()
    file_hash_store = get_file_hash_store()
    ingest_service = IngestService(vector_store, file_hash_store, event_log)

    ingest_options = IngestOptions(
        supported_extensions=tuple(settings.ingest.supported_extensions),
        recursive=recursive,
        skip_hidden=settings.ingest.skip_hidden,
        trusted_root=path if path.is_dir() else path.parent,
        incremental=settings.ingest.incremental,
        force=force,
        max_chunk_size=settings.chunking.max_chunk_size,
        overlap=settings.chunking.overlap,
        continue_on_error=True,
        on_progress=_make_progress_cb(console),
    )
    return ingest_service.ingest_path(path, ingest_options)


def _vault_output_path(vault_root: Path, raw_path: str | None) -> Path | None:
    if not raw_path:
        return None
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else vault_root / candidate


def _chunk_count_for_paths(vault_root: Path, paths: list[str]) -> int:
    from brain.ingest.chunker import chunk_document
    from brain.ingest.parser import parse_file

    settings = get_settings()
    total = 0
    for raw_path in paths:
        path = _vault_output_path(vault_root, raw_path)
        if path is None or not path.exists():
            continue
        doc = parse_file(path)
        total += len(
            chunk_document(
                doc,
                max_chunk_size=settings.chunking.max_chunk_size,
                overlap=settings.chunking.overlap,
            )
        )
    return total


def _mark_filed_notes_as_ingested(file_hash_store, vault_root: Path, paths: list[str]) -> None:
    """Record the notes ingest just wrote, so the next run does not ingest them.

    They were new files as far as change detection knew. Each run captured the
    notes the previous one had filed and filed a copy of every one, so a vault
    kept growing without anybody editing it.
    """
    for raw_path in paths:
        path = _vault_output_path(vault_root, raw_path)
        if path is not None and path.is_file():
            path = path.resolve()  # the next run compares resolved paths
            chunk_count = _chunk_count_for_paths(vault_root, [str(path)])
            file_hash_store.record_ingest(path, file_hash_store.compute_hash(path), chunk_count)


def _repo_effective_path(repo: str, *, vault_path: Path) -> Path:
    local_repo = Path(repo)
    if local_repo.exists():
        return local_repo.resolve()
    from brain.ingest.git_ingest import _repo_name

    return (vault_path / "08_git_docs_links" / _repo_name(repo)).resolve()


def _repo_target_path(repo: str, clone_dir: Path, file_path: Path, *, vault_path: Path) -> Path:
    relative = file_path.relative_to(clone_dir)
    local_repo = Path(repo)
    if local_repo.exists():
        return (local_repo.resolve() / relative).resolve()
    return (_repo_effective_path(repo, vault_path=vault_path) / relative).resolve()


def _target_needs_update(file_hash_store, source_path: Path, target_path: Path) -> tuple[bool, str]:
    content_hash = file_hash_store.compute_hash(source_path)
    record = file_hash_store.get_record(str(target_path.resolve()))
    if record is None:
        return True, content_hash
    return record.content_hash != content_hash, content_hash


def _run_capture_ingest(
    path: Path,
    *,
    recursive: bool,
    force: bool,
    project: Optional[str],
    tags: list[str],
    meeting: bool,
    defer: bool,
) -> IngestSummary:
    from brain.cli._factory import get_capture_store
    from brain.ingest.adapters.file_import import capture_from_file, collect_files
    from brain.ingest.models import CaptureStatus, UserIntent
    from brain.ingest.pipeline import persist_capture, process_capture
    from brain.ingest.replaced import withdraw_earlier_versions

    settings = get_settings()
    capture_store = get_capture_store()
    event_log = get_event_log()
    vector_store = get_vector_store()
    file_hash_store = get_file_hash_store()

    files = collect_files(
        path,
        recursive=recursive,
        supported_extensions=tuple(settings.ingest.supported_extensions),
        skip_hidden=False,  # filtered below so the count can be reported
    )
    summary = IngestSummary()
    if settings.ingest.skip_hidden and path.is_dir():
        visible = [fp for fp in files if not is_hidden_path(fp, path.resolve())]
        summary.skipped_hidden = len(files) - len(visible)
        summary.skipped_count += summary.skipped_hidden
        files = visible
    intent = UserIntent.MEETING if meeting else UserIntent.UNKNOWN

    for fp in files:
        try:
            content_hash: str | None = None
            if settings.ingest.incremental and not force:
                needs_update, content_hash = file_hash_store.needs_update(fp)
                if not needs_update:
                    summary.skipped_count += 1
                    summary.skipped_unchanged += 1
                    continue
            else:
                content_hash = file_hash_store.compute_hash(fp)

            capture = capture_from_file(fp, tags=tags, project=project, intent=intent)
            if defer:
                result = persist_capture(
                    capture,
                    capture_store=capture_store,
                    event_log=event_log,
                )
            else:
                result = process_capture(
                    capture,
                    capture_store=capture_store,
                    vault_root=settings.paths.vault,
                    event_log=event_log,
                    vector_store=vector_store,
                    entity_registry_path=settings.capture.entity_registry_path,
                )

            routing = result.routing_decision.value
            summary.routing_counts[routing] = summary.routing_counts.get(routing, 0) + 1

            if not defer and result.status != CaptureStatus.FAILED:
                withdrawn = withdraw_earlier_versions(
                    fp,
                    current_capture_id=result.duplicate_of or result.capture_id,
                    capture_store=capture_store,
                    event_log=event_log,
                    file_hash_store=file_hash_store,
                    vector_store=vector_store,
                    vault_root=settings.paths.vault,
                )
                summary.replaced_copies += withdrawn.trashed
                summary.kept_edited_copies += withdrawn.kept_edited

            if result.status == CaptureStatus.DUPLICATE:
                summary.skipped_count += 1
                if content_hash is not None:
                    file_hash_store.record_ingest(fp, content_hash, 0)
                summary.files.append(
                    IngestFileResult(
                        path=str(fp),
                        status="duplicate",
                        doc_type="capture",
                        chunk_count=0,
                    )
                )
                continue

            if result.status == CaptureStatus.FAILED:
                summary.error_count += 1
                summary.files.append(
                    IngestFileResult(
                        path=str(fp),
                        status="error",
                        error=result.error,
                    )
                )
                continue

            written_paths = [p for p in [result.vault_path, *result.related_vault_paths] if p]
            chunk_count = (
                0 if defer else _chunk_count_for_paths(settings.paths.vault, written_paths)
            )
            summary.indexed_count += 1
            summary.total_chunks += chunk_count
            if content_hash is not None:
                # The chunks are indexed under the filed notes, so they are counted there.
                file_hash_store.record_ingest(fp, content_hash, 0 if written_paths else chunk_count)
            if not defer:
                _mark_filed_notes_as_ingested(file_hash_store, settings.paths.vault, written_paths)
            if event_log is not None:
                event_log.log_ingest(
                    path=str(fp),
                    doc_type="capture_source",
                    chunk_count=chunk_count,
                    metadata={
                        "capture_id": result.capture_id,
                        "routing_decision": result.routing_decision.value,
                        "promotion_state": result.promotion_state.value,
                        "vault_path": result.vault_path,
                        "related_vault_paths": list(result.related_vault_paths),
                    },
                )
            summary.files.append(
                IngestFileResult(
                    path=str(fp),
                    status="queued" if result.status == CaptureStatus.PERSISTED else "indexed",
                    doc_type="capture",
                    chunk_count=chunk_count,
                )
            )
        except Exception as exc:
            summary.error_count += 1
            summary.files.append(
                IngestFileResult(
                    path=str(fp),
                    status="error",
                    error=str(exc),
                )
            )

    return summary


def _run_repo_capture_ingest(
    repo: str,
    *,
    force: bool,
    git_options: GitIngestOptions,
) -> tuple[IngestSummary, str, Path]:
    from brain.cli._factory import get_capture_store
    from brain.ingest.adapters.file_import import capture_from_file
    from brain.ingest.git_ingest import _clone_repo, _filter_by_globs, _validate_repo
    from brain.ingest.models import CaptureStatus, UserIntent
    from brain.ingest.pipeline import process_capture
    from brain.ingest.replaced import withdraw_earlier_versions
    from brain.ingest.service import IngestFileResult
    from brain.ingest.service import IngestOptions as LegacyIngestOptions
    from brain.ingest.service import IngestService as LegacyIngestService

    _validate_repo(repo)
    settings = get_settings()
    capture_store = get_capture_store()
    event_log = get_event_log()
    vector_store = get_vector_store()
    file_hash_store = get_file_hash_store()
    summary = IngestSummary()

    ingest_options = LegacyIngestOptions(
        supported_extensions=tuple(settings.ingest.supported_extensions),
        recursive=True,
        skip_hidden=settings.ingest.skip_hidden,
        incremental=settings.ingest.incremental,
        force=force,
        max_chunk_size=settings.chunking.max_chunk_size,
        overlap=settings.chunking.overlap,
        continue_on_error=True,
    )

    with tempfile.TemporaryDirectory(prefix="sb_git_capture_") as tmpdir:
        clone_dir = Path(tmpdir) / "repo"
        sha = _clone_repo(repo, clone_dir, git_options)
        collector = LegacyIngestService(vector_store, file_hash_store, event_log)
        files = collector.collect_files(clone_dir, ingest_options)
        if ingest_options.skip_hidden:
            files = [f for f in files if not is_hidden_path(f, clone_dir)]
        if git_options.include_globs:
            files = _filter_by_globs(files, clone_dir, git_options.include_globs)

        for temp_file in files:
            try:
                target_path = _repo_target_path(
                    repo,
                    clone_dir,
                    temp_file,
                    vault_path=settings.paths.vault,
                )
                needs_update, content_hash = _target_needs_update(
                    file_hash_store,
                    temp_file,
                    target_path,
                )
                if not force and settings.ingest.incremental and not needs_update:
                    summary.skipped_count += 1
                    summary.skipped_unchanged += 1
                    continue

                if not Path(repo).exists():
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(temp_file, target_path)

                capture = capture_from_file(
                    temp_file,
                    tags=["git_repo"],
                    project=_repo_effective_path(repo, vault_path=settings.paths.vault).name,
                    intent=UserIntent.REFERENCE,
                )
                capture.source_ref = str(target_path)
                if capture.attachment_paths:
                    capture.attachment_paths = [str(target_path)]
                capture.metadata.update(
                    {
                        "git_remote": repo,
                        "git_sha": sha,
                        "git_branch": git_options.branch or "HEAD",
                        "original_clone_path": str(temp_file),
                    }
                )

                result = process_capture(
                    capture,
                    capture_store=capture_store,
                    vault_root=settings.paths.vault,
                    event_log=event_log,
                    vector_store=vector_store,
                    entity_registry_path=settings.capture.entity_registry_path,
                )
                routing = result.routing_decision.value
                summary.routing_counts[routing] = summary.routing_counts.get(routing, 0) + 1

                if result.status != CaptureStatus.FAILED:
                    withdrawn = withdraw_earlier_versions(
                        target_path,
                        current_capture_id=result.duplicate_of or result.capture_id,
                        capture_store=capture_store,
                        event_log=event_log,
                        file_hash_store=file_hash_store,
                        vector_store=vector_store,
                        vault_root=settings.paths.vault,
                    )
                    summary.replaced_copies += withdrawn.trashed
                    summary.kept_edited_copies += withdrawn.kept_edited

                if result.status == CaptureStatus.DUPLICATE:
                    summary.skipped_count += 1
                    if target_path.exists():
                        file_hash_store.record_ingest(target_path, content_hash, 0)
                    summary.files.append(
                        IngestFileResult(
                            path=str(target_path),
                            status="duplicate",
                            doc_type="git_capture",
                            chunk_count=0,
                        )
                    )
                    continue

                if result.status == CaptureStatus.FAILED:
                    summary.error_count += 1
                    summary.files.append(
                        IngestFileResult(
                            path=str(target_path),
                            status="error",
                            error=result.error,
                        )
                    )
                    continue

                written_paths = [p for p in [result.vault_path, *result.related_vault_paths] if p]
                chunk_count = _chunk_count_for_paths(settings.paths.vault, written_paths)
                if target_path.exists():
                    file_hash_store.record_ingest(
                        target_path, content_hash, 0 if written_paths else chunk_count
                    )
                _mark_filed_notes_as_ingested(file_hash_store, settings.paths.vault, written_paths)
                if event_log is not None:
                    event_log.log_ingest(
                        path=str(target_path),
                        doc_type="git_capture_source",
                        chunk_count=chunk_count,
                        metadata={
                            "capture_id": result.capture_id,
                            "routing_decision": result.routing_decision.value,
                            "promotion_state": result.promotion_state.value,
                            "vault_path": result.vault_path,
                            "related_vault_paths": list(result.related_vault_paths),
                            "git_remote": repo,
                            "git_sha": sha,
                            "git_branch": git_options.branch or "HEAD",
                        },
                    )
                summary.indexed_count += 1
                summary.total_chunks += chunk_count
                summary.files.append(
                    IngestFileResult(
                        path=str(target_path),
                        status="indexed",
                        doc_type="git_capture",
                        chunk_count=chunk_count,
                    )
                )
            except Exception as exc:
                summary.error_count += 1
                summary.files.append(
                    IngestFileResult(
                        path=str(temp_file),
                        status="error",
                        error=str(exc),
                    )
                )

        if event_log is not None:
            event_log.log_ingest(
                path=repo,
                doc_type="git_repo",
                chunk_count=summary.total_chunks,
                metadata={
                    "git_remote": repo,
                    "git_sha": sha,
                    "git_branch": git_options.branch or "HEAD",
                    "git_depth": git_options.depth,
                    "files_indexed": summary.indexed_count,
                    "mode": "capture_promotion",
                },
            )

    return summary, sha, _repo_effective_path(repo, vault_path=settings.paths.vault)


def _emit_json(payload: object) -> None:
    typer.echo(json.dumps(payload, indent=2, default=str))


def register(app: typer.Typer) -> None:
    @app.command()
    def ingest(
        path: Path = typer.Argument(..., help="Path to file or directory to ingest"),
        recursive: bool = typer.Option(
            True, "--recursive/--no-recursive", "-r/-R", help="Recursively ingest directories"
        ),
        force: bool = typer.Option(
            False, "--force", "-f", help="Force re-ingest even if unchanged"
        ),
        no_register: bool = typer.Option(
            False, "--no-register", help="Do not register this path as a refresh source"
        ),
        interval: int = typer.Option(
            30, "--interval", "-i", help="Refresh interval in minutes (for source registration)"
        ),
        project: Optional[str] = typer.Option(
            None, "--project", "-p", help="Tag ingested files with a project name"
        ),
        tag: Optional[list[str]] = typer.Option(
            None, "--tag", help="Tags for ingested files (repeatable)"
        ),
        meeting: bool = typer.Option(False, "--meeting", help="Treat files as meeting transcripts"),
        normalize: bool = typer.Option(
            False,
            "--normalize/--no-normalize",
            help="Compatibility flag. The capture/promotion pipeline is now the default path.",
        ),
        defer: bool = typer.Option(
            False, "--defer", help="Persist captures now and normalize them later"
        ),
        legacy_index: bool = typer.Option(
            False,
            "--legacy-index",
            help="Use the old parse -> chunk -> embed flow instead of the promotion-aware capture pipeline.",  # noqa: E501
        ),
    ):
        """Ingest markdown/pdf/text files into the local knowledge store."""
        path = Path(path).resolve()
        if not path.exists():
            console.print(f"[red]Error:[/red] Path does not exist: {path}")
            raise typer.Exit(1)

        tags = list(tag) if tag else []
        if legacy_index and defer:
            console.print("[red]Error:[/red] --defer is only supported with the capture pipeline.")
            raise typer.Exit(1)

        console.print(
            "[bold green]Ingesting files via "
            + ("legacy vector indexing" if legacy_index else "capture + promotion pipeline")
            + "...[/bold green]"
        )
        summary = (
            _run_ingest(path, recursive, force)
            if legacy_index
            else _run_capture_ingest(
                path,
                recursive=recursive,
                force=force,
                project=project,
                tags=tags,
                meeting=meeting,
                defer=defer,
            )
        )
        console.print()  # clear the progress line

        table = Table(title="Ingested Files")
        table.add_column("File", style="cyan")
        table.add_column("Type", style="green")
        table.add_column("Chunks", justify="right", style="magenta")
        table.add_column("Status", style="dim")

        for row in summary.files:
            if row.status == "indexed":
                table.add_row(row.path, row.doc_type or "", str(row.chunk_count), "indexed")
            elif row.status == "queued":
                table.add_row(row.path, row.doc_type or "", str(row.chunk_count), "queued")
            elif row.status == "duplicate":
                table.add_row(row.path, row.doc_type or "", str(row.chunk_count), "duplicate")
            elif row.status == "error":
                console.print(f"[red]Error processing {row.path}:[/red] {row.error}")

        console.print(table)
        console.print(
            f"\n[green]Total:[/green] {summary.indexed_count} files indexed, {summary.total_chunks} chunks"  # noqa: E501
        )
        if summary.routing_counts:
            routing_bits = ", ".join(
                f"{name}={count}" for name, count in sorted(summary.routing_counts.items())
            )
            console.print(f"[dim]Routing:[/dim] {routing_bits}")
        if summary.skipped_unchanged > 0:
            console.print(
                f"[dim]Skipped {summary.skipped_unchanged} unchanged files (use --force to re-ingest)[/dim]"  # noqa: E501
            )
        if summary.skipped_hidden > 0:
            console.print(
                f"[dim]Skipped {summary.skipped_hidden} hidden files "
                "(set ingest.skip_hidden to false to include them)[/dim]"
            )
        if summary.replaced_copies > 0:
            console.print(
                f"[dim]Moved {summary.replaced_copies} outdated copies of edited notes "
                "to .trash in the vault[/dim]"
            )
        if summary.kept_edited_copies > 0:
            console.print(
                f"[yellow]Kept {summary.kept_edited_copies} outdated copies because they may "
                "hold your own edits. Search still finds them.[/yellow]"
            )

        # Auto-register as a source for future refresh
        if not no_register:
            source_store = get_ingest_source_store()
            source_store.register(
                path,
                recursive=recursive,
                refresh_interval_minutes=interval,
            )
            source_store.record_refresh(
                path,
                files=summary.indexed_count,
                chunks=summary.total_chunks,
                skipped=summary.skipped_unchanged,
                errors=summary.error_count,
            )
            console.print(
                f"[dim]Source registered for refresh (interval: {interval}m). "
                f"Run [cyan]sb ingest-refresh[/cyan] to refresh all sources.[/dim]"
            )

        if normalize:
            console.print(
                "[dim]Note: --normalize is now redundant; the capture pipeline is the default.[/dim]"  # noqa: E501
            )
        if legacy_index:
            console.print(
                "[dim]Legacy mode used. Prefer default ingest for promotion-aware memory.[/dim]"
            )
        console.print('[dim]Next: sb ask "<question>" or sb chat[/dim]')

    @app.command(name="ingest-add")
    def ingest_add(
        path_or_uri: str = typer.Argument(
            ..., help="Path to file or directory to add as raw artifacts"
        ),
        recursive: bool = typer.Option(
            True, "--recursive/--no-recursive", "-r/-R", help="Recursively add directories"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Add raw artifacts to the context refinery without promoting them yet."""
        service = get_context_refinery_service()
        try:
            summary = service.add_path(path_or_uri, recursive=recursive)
        except FileNotFoundError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(1) from exc
        payload = {
            "added_count": len(summary.added),
            "deduped_count": len(summary.deduped),
            "artifact_ids": [artifact.artifact_id for artifact in summary.added],
            "deduped_artifact_ids": [artifact.artifact_id for artifact in summary.deduped],
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(
            f"[green]Added[/green] {payload['added_count']} artifact(s), "
            f"[yellow]deduped[/yellow] {payload['deduped_count']}"
        )
        for artifact in summary.added[:10]:
            console.print(f"- {artifact.artifact_id} {artifact.title or artifact.source_uri or ''}")

    @app.command(name="ingest-normalize")
    def ingest_normalize(
        artifact_id: Optional[list[str]] = typer.Option(
            None, "--artifact-id", help="Artifact id to normalize"
        ),
        limit: int = typer.Option(25, "--limit", min=1, max=500),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Normalize raw artifacts into semantic segments."""
        service = get_context_refinery_service()
        normalized = service.normalize(artifact_ids=artifact_id or None, limit=limit)
        payload = {
            "artifacts": {
                key: [segment.model_dump(mode="json") for segment in value]
                for key, value in normalized.items()
            }
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(f"[green]Normalized[/green] {len(normalized)} artifact(s)")
        for key, value in normalized.items():
            console.print(f"- {key}: {len(value)} segment(s)")

    @app.command(name="ingest-score")
    def ingest_score(
        artifact_id: Optional[list[str]] = typer.Option(
            None, "--artifact-id", help="Artifact id to score"
        ),
        limit: int = typer.Option(25, "--limit", min=1, max=500),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Score normalized segments for searchability and promotion."""
        service = get_context_refinery_service()
        scored = service.score(artifact_ids=artifact_id or None, limit=limit)
        payload = {
            "artifacts": {
                key: [score.model_dump(mode="json") for score in value]
                for key, value in scored.items()
            }
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(f"[green]Scored[/green] {len(scored)} artifact(s)")
        for key, value in scored.items():
            promote_count = sum(
                1
                for score in value
                if score.utility_score >= get_settings().scoring.utility_threshold_promote
            )
            console.print(f"- {key}: {len(value)} score(s), {promote_count} promotable")

    @app.command(name="ingest-promote")
    def ingest_promote(
        artifact_id: Optional[list[str]] = typer.Option(
            None, "--artifact-id", help="Artifact id to promote"
        ),
        min_utility: float = typer.Option(None, "--min-utility", min=0.0, max=1.0),
        limit: int = typer.Option(25, "--limit", min=1, max=500),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Show promotion candidates without writing"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Promote eligible scored segments into typed knowledge stores."""
        service = get_context_refinery_service()
        promoted = service.promote(
            artifact_ids=artifact_id or None,
            min_utility=min_utility,
            limit=limit,
            dry_run=dry_run,
        )
        payload = {
            "artifacts": {
                key: {
                    "promotion_records": [
                        record.model_dump(mode="json") for record in value.promotion_records
                    ],
                    "facts": value.facts,
                    "workflows": value.workflows,
                    "open_loops": value.open_loops,
                    "decisions": value.decisions,
                    "profile_memories": value.profile_memories,
                }
                for key, value in promoted.items()
            }
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(f"[green]Promoted[/green] {len(promoted)} artifact(s)")
        for key, value in promoted.items():
            console.print(
                f"- {key}: facts={len(value.facts)} workflows={len(value.workflows)} "
                f"decisions={len(value.decisions)} open_loops={len(value.open_loops)} "
                f"profile_memories={len(value.profile_memories)}"
            )

    @app.command(name="ingest-pipeline")
    def ingest_pipeline(
        path_or_uri: str = typer.Argument(..., help="Path to file or directory to process"),
        recursive: bool = typer.Option(
            True, "--recursive/--no-recursive", "-r/-R", help="Recursively add directories"
        ),
        min_utility: float = typer.Option(None, "--min-utility", min=0.0, max=1.0),
        dry_run: bool = typer.Option(False, "--dry-run", help="Run without writing promotions"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run add -> normalize -> score -> promote for a path."""
        service = get_context_refinery_service()
        try:
            add_summary, normalized, scored, promoted = service.pipeline(
                path_or_uri,
                recursive=recursive,
                min_utility=min_utility,
                dry_run=dry_run,
            )
        except FileNotFoundError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(1) from exc
        payload = {
            "added_count": len(add_summary.added),
            "deduped_count": len(add_summary.deduped),
            "normalized_segments": {key: len(value) for key, value in normalized.items()},
            "scored_segments": {key: len(value) for key, value in scored.items()},
            "promotions": {key: len(value.promotion_records) for key, value in promoted.items()},
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(
            f"[green]Pipeline complete[/green] added={payload['added_count']} deduped={payload['deduped_count']}"  # noqa: E501
        )
        for key in payload["normalized_segments"]:
            console.print(
                f"- {key}: segments={payload['normalized_segments'][key]} "
                f"scores={payload['scored_segments'].get(key, 0)} "
                f"promotions={payload['promotions'].get(key, 0)}"
            )

    @app.command(name="ingest-reprocess")
    def ingest_reprocess(
        path_or_uri: str = typer.Argument(..., help="Path to file or directory to reprocess"),
        recursive: bool = typer.Option(
            True, "--recursive/--no-recursive", "-r/-R", help="Recursively scan directories"
        ),
        min_utility: float = typer.Option(None, "--min-utility", min=0.0, max=1.0),
        dry_run: bool = typer.Option(False, "--dry-run", help="Run promotion without writing"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Reprocess an existing corpus through normalize -> score -> promote."""
        service = get_context_refinery_service()
        try:
            add_summary, normalized, scored, promoted = service.reprocess_path(
                path_or_uri,
                recursive=recursive,
                min_utility=min_utility,
                dry_run=dry_run,
            )
        except FileNotFoundError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(1) from exc
        payload = {
            "selected_count": len(add_summary.selected or []),
            "added_count": len(add_summary.added),
            "reused_count": len(add_summary.deduped),
            "normalized_segments": {key: len(value) for key, value in normalized.items()},
            "scored_segments": {key: len(value) for key, value in scored.items()},
            "promotions": {key: len(value.promotion_records) for key, value in promoted.items()},
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(
            f"[green]Reprocessed[/green] selected={payload['selected_count']} "
            f"added={payload['added_count']} reused={payload['reused_count']}"
        )
        for key in payload["normalized_segments"]:
            console.print(
                f"- {key}: segments={payload['normalized_segments'][key]} "
                f"scores={payload['scored_segments'].get(key, 0)} "
                f"promotions={payload['promotions'].get(key, 0)}"
            )

    @app.command(name="ingest-stats")
    def ingest_stats(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show context-refinery artifact and promotion stats."""
        service = get_context_refinery_service()
        payload = service.stats()
        if json_out:
            _emit_json(payload)
            return
        console.print("[bold]Context Refinery Stats[/bold]")
        counts = payload.get("counts", {})
        for key, value in counts.items():
            console.print(f"- {key}: {value}")
        console.print(f"- duplicate_checksum_groups: {payload.get('duplicate_checksum_groups', 0)}")
        console.print(
            f"- noise_threshold_quarantine: {payload.get('noise_threshold_quarantine', 0.0):.2f}"
        )
        for key, value in payload.get("by_source", {}).items():
            console.print(f"- source.{key}: {value}")
        for key, value in payload.get("by_classification", {}).items():
            console.print(f"- classification.{key}: {value}")
        for key, value in payload.get("by_promotion_type", {}).items():
            console.print(f"- promotion_type.{key}: {value}")
        for key, value in payload.get("by_promotion_status", {}).items():
            console.print(f"- promotion_status.{key}: {value}")
        for key, value in payload.get("by_utility_band", {}).items():
            console.print(f"- utility_band.{key}: {value}")
        top_artifacts = payload.get("top_artifacts", [])
        if top_artifacts:
            console.print("[bold]Top Artifacts[/bold]")
            for item in top_artifacts[:5]:
                console.print(
                    f"- {item['artifact_id']} [{item['source_type']}] "
                    f"segments={item['segment_count']} promotions={item['promotion_count']} "
                    f"high_signal={item['high_signal_segment_count']} "
                    f"quarantine={item['quarantine_segment_count']} "
                    f"label={item['label']}"
                )

    @app.command(name="ingest-inspect")
    def ingest_inspect(
        artifact_id: str = typer.Argument(..., help="Artifact id to inspect"),
        segment_limit: int = typer.Option(50, "--segment-limit", min=1, max=500),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Inspect one context-refinery artifact with segments, scores, and promotions."""
        service = get_context_refinery_service()
        payload = service.inspect_artifact(artifact_id, segment_limit=segment_limit)
        if payload is None:
            console.print(f"[red]Unknown artifact:[/red] {artifact_id}")
            raise typer.Exit(1)
        if json_out:
            _emit_json(payload)
            return
        artifact = payload["artifact"]
        summary = payload["summary"]
        console.print(f"[bold]Artifact[/bold] {artifact['artifact_id']}")
        console.print(f"- source_type: {artifact['source_type']}")
        console.print(f"- source_uri: {artifact.get('source_uri') or ''}")
        console.print(f"- title: {artifact.get('title') or ''}")
        console.print(f"- extraction_status: {artifact.get('extraction_status') or ''}")
        console.print(f"- segments: {summary['segment_count']}")
        console.print(f"- scored_segments: {summary['scored_segment_count']}")
        console.print(f"- promotion_records: {summary['promotion_record_count']}")
        for key, value in summary.get("classification_counts", {}).items():
            console.print(f"- classification.{key}: {value}")
        for key, value in summary.get("promotion_type_counts", {}).items():
            console.print(f"- promotion_type.{key}: {value}")
        joined_segments = payload.get("joined_segments", [])
        if joined_segments:
            console.print("[bold]Segments[/bold]")
            for item in joined_segments[:10]:
                segment = item["segment"]
                score = item["score"] or {}
                explanation = item.get("explanation") or {}
                snippet = str(segment["normalized_text"]).replace("\n", " ")[:120]
                console.print(
                    f"- {segment['segment_id']} [{segment['segment_type']}] "
                    f"classification={score.get('classification_label', 'unscored')} "
                    f"utility={float(score.get('utility_score', 0.0)):.2f} "
                    f"noise={float(score.get('noise_score', 0.0)):.2f} "
                    f"text={snippet}"
                )
                if explanation:
                    console.print(f"  summary: {explanation.get('summary', '')}")
                    if explanation.get("signals"):
                        console.print(
                            "  signals: " + ", ".join(str(v) for v in explanation["signals"][:4])
                        )
                    if explanation.get("blockers"):
                        console.print(
                            "  blockers: " + ", ".join(str(v) for v in explanation["blockers"][:3])
                        )

    @app.command(name="ingest-quarantine")
    def ingest_quarantine(
        artifact_id: Optional[list[str]] = typer.Option(
            None, "--artifact-id", help="Artifact id to inspect"
        ),
        limit: int = typer.Option(25, "--limit", min=1, max=500),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Inspect likely low-signal or quarantine-worthy segments."""
        service = get_context_refinery_service()
        payload = {
            "items": service.quarantine(artifact_ids=artifact_id or None, limit=limit),
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(f"[yellow]Quarantine candidates[/yellow] {len(payload['items'])}")
        for item in payload["items"]:
            console.print(
                f"- {item['segment_id']} [{item['classification_label']}] "
                f"artifact={item['artifact_id']} type={item['segment_type']} "
                f"utility={item['utility_score']:.2f} noise={item['noise_score']:.2f}"
            )

    @app.command(name="ingest-repo")
    def ingest_repo(
        repo: str = typer.Argument(
            ..., help="Git repository URL or local path to clone and ingest"
        ),
        branch: Optional[str] = typer.Option(None, "--branch", "-b", help="Branch to clone"),
        depth: int = typer.Option(
            1, "--depth", "-d", help="Shallow clone depth (0 for full clone)"
        ),
        include: Optional[str] = typer.Option(
            None, "--include", "-i", help="Comma-separated glob filters (e.g. 'docs/**,*.md')"
        ),
        force: bool = typer.Option(
            False, "--force", "-f", help="Force re-ingest even if unchanged"
        ),
        legacy_index: bool = typer.Option(
            False,
            "--legacy-index",
            help="Use the old raw chunk indexing path instead of the capture/promotion pipeline.",
        ),
        no_register: bool = typer.Option(
            False, "--no-register", help="Do not register this repo as a refresh source"
        ),
        interval: int = typer.Option(30, "--refresh-interval", help="Refresh interval in minutes"),
    ):
        """Clone a git repository and ingest its documentation files."""
        settings = get_settings()

        include_globs = [g.strip() for g in include.split(",") if g.strip()] if include else []
        git_options = GitIngestOptions(
            branch=branch,
            depth=depth,
            include_globs=include_globs,
        )

        try:
            with console.status(
                f"[bold green]Cloning and ingesting {repo} via "
                + ("legacy indexing" if legacy_index else "capture + promotion")
                + "...[/bold green]"
            ):
                if legacy_index:
                    event_log = get_event_log()
                    vector_store = get_vector_store()
                    file_hash_store = get_file_hash_store()
                    ingest_options = IngestOptions(
                        supported_extensions=tuple(settings.ingest.supported_extensions),
                        recursive=True,
                        skip_hidden=settings.ingest.skip_hidden,
                        incremental=settings.ingest.incremental,
                        force=force,
                        max_chunk_size=settings.chunking.max_chunk_size,
                        overlap=settings.chunking.overlap,
                        continue_on_error=True,
                    )
                    summary = clone_and_ingest(
                        repo,
                        vector_store=vector_store,
                        file_hash_store=file_hash_store,
                        event_log=event_log,
                        ingest_options=ingest_options,
                        git_options=git_options,
                        vault_path=settings.paths.vault,
                    )
                    source_path = _repo_effective_path(repo, vault_path=settings.paths.vault)
                else:
                    summary, _, source_path = _run_repo_capture_ingest(
                        repo,
                        force=force,
                        git_options=git_options,
                    )
        except (ValueError, RuntimeError) as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(1)

        table = Table(title=f"Ingested from {repo}")
        table.add_column("File", style="cyan")
        table.add_column("Type", style="green")
        table.add_column("Chunks", justify="right", style="magenta")
        table.add_column("Status", style="dim")

        for row in summary.files:
            if row.status == "indexed":
                table.add_row(row.path, row.doc_type or "", str(row.chunk_count), "indexed")
            elif row.status == "error":
                console.print(f"[red]Error processing {row.path}:[/red] {row.error}")

        console.print(table)
        console.print(
            f"\n[green]Total:[/green] {summary.indexed_count} files indexed, {summary.total_chunks} chunks"  # noqa: E501
        )
        if summary.routing_counts:
            routing_bits = ", ".join(
                f"{name}={count}" for name, count in sorted(summary.routing_counts.items())
            )
            console.print(f"[dim]Routing:[/dim] {routing_bits}")
        if summary.skipped_unchanged > 0:
            console.print(
                f"[dim]Skipped {summary.skipped_unchanged} unchanged files (use --force to re-ingest)[/dim]"  # noqa: E501
            )

        # Auto-register the effective on-disk path as a source
        if not no_register:
            source_store = get_ingest_source_store()
            source_store.register(
                source_path,
                label=f"git:{repo}",
                recursive=True,
                refresh_interval_minutes=interval,
            )
            source_store.record_refresh(
                source_path,
                files=summary.indexed_count,
                chunks=summary.total_chunks,
                skipped=summary.skipped_unchanged,
                errors=summary.error_count,
            )
            console.print(f"[dim]Source registered: {source_path} (interval: {interval}m)[/dim]")
        if legacy_index:
            console.print(
                "[dim]Legacy repo ingest used. Prefer default ingest-repo for promotion-aware memory.[/dim]"  # noqa: E501
            )

    @app.command(name="ingest-sources")
    def ingest_sources(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List all registered ingest sources and their staleness."""
        source_store = get_ingest_source_store()
        sources = source_store.list_sources()

        if not sources:
            console.print("[yellow]No ingest sources registered.[/yellow]")
            console.print(
                "[dim]Run [cyan]sb ingest <path>[/cyan] to register a source automatically.[/dim]"
            )
            raise typer.Exit(0)

        if json_out:
            import dataclasses

            data = [dataclasses.asdict(s) for s in sources]
            for d in data:
                d["is_stale"] = next(s for s in sources if s.root_path == d["root_path"]).is_stale
            console.print(json.dumps(data, indent=2))
            return

        table = Table(title="Ingest Sources")
        table.add_column("Path", style="cyan")
        table.add_column("Label", style="dim")
        table.add_column("Enabled", justify="center")
        table.add_column("Interval", justify="right")
        table.add_column("Last Refresh", style="dim")
        table.add_column("Files", justify="right")
        table.add_column("Chunks", justify="right")
        table.add_column("Status", justify="center")

        for s in sources:
            status = "[red]stale[/red]" if s.is_stale else "[green]fresh[/green]"
            enabled = "[green]yes[/green]" if s.enabled else "[red]no[/red]"
            last = s.last_refreshed_at[:19] if s.last_refreshed_at else "never"
            table.add_row(
                s.root_path,
                s.label or "",
                enabled,
                f"{s.refresh_interval_minutes}m",
                last,
                str(s.last_refresh_files),
                str(s.last_refresh_chunks),
                status,
            )

        console.print(table)
        stale = [s for s in sources if s.is_stale and s.enabled]
        if stale:
            console.print(
                f"\n[yellow]{len(stale)} source(s) stale.[/yellow] "
                f"Run [cyan]sb ingest-refresh[/cyan] to update."
            )

    @app.command(name="ingest-refresh")
    def ingest_refresh(
        force: bool = typer.Option(
            False, "--force", "-f", help="Force re-ingest even if unchanged"
        ),
        all_sources: bool = typer.Option(
            False, "--all", "-a", help="Refresh all sources, not just stale ones"
        ),
        legacy_index: bool = typer.Option(
            False,
            "--legacy-index",
            help="Use the old parse -> chunk -> embed refresh path instead of the capture/promotion pipeline.",  # noqa: E501
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON summary"),
    ):
        """Refresh all registered ingest sources (incremental by default)."""
        source_store = get_ingest_source_store()

        if all_sources:
            sources = source_store.list_sources(enabled_only=True)
        else:
            sources = source_store.get_stale_sources()

        if not sources:
            if all_sources:
                console.print("[yellow]No enabled ingest sources found.[/yellow]")
            else:
                console.print("[green]All sources are fresh.[/green] Use --all to refresh anyway.")
            raise typer.Exit(0)

        console.print(f"[bold]Refreshing {len(sources)} source(s)...[/bold]\n")

        results = []
        for src in sources:
            root = Path(src.root_path)
            if not root.exists():
                console.print(f"[red]Skipping missing path:[/red] {src.root_path}")
                results.append({"path": src.root_path, "status": "missing"})
                continue

            console.print(f"[cyan]{src.root_path}[/cyan]")
            try:
                summary = (
                    _run_ingest(root, src.recursive, force)
                    if legacy_index
                    else _run_capture_ingest(
                        root,
                        recursive=src.recursive,
                        force=force,
                        project=None,
                        tags=[],
                        meeting=False,
                        defer=False,
                    )
                )
                console.print()  # clear progress line
                source_store.record_refresh(
                    root,
                    files=summary.indexed_count,
                    chunks=summary.total_chunks,
                    skipped=summary.skipped_unchanged,
                    errors=summary.error_count,
                )
                console.print(
                    f"  [green]{summary.indexed_count} indexed[/green], "
                    f"{summary.skipped_unchanged} skipped, "
                    f"{summary.error_count} errors\n"
                )
                results.append(
                    {
                        "path": src.root_path,
                        "status": "ok",
                        "indexed": summary.indexed_count,
                        "chunks": summary.total_chunks,
                        "skipped": summary.skipped_unchanged,
                        "errors": summary.error_count,
                    }
                )
            except Exception as exc:
                console.print(f"  [red]Error:[/red] {exc}\n")
                results.append({"path": src.root_path, "status": "error", "error": str(exc)})

        if json_out:
            console.print(json.dumps(results, indent=2))
        else:
            total_indexed = sum(r.get("indexed", 0) for r in results)
            total_chunks = sum(r.get("chunks", 0) for r in results)
            console.print(
                f"[bold green]Done.[/bold green] {total_indexed} files indexed, {total_chunks} chunks across {len(results)} source(s)."  # noqa: E501
            )
            if legacy_index:
                console.print(
                    "[dim]Legacy refresh mode used. Prefer default refresh for promotion-aware ingest.[/dim]"  # noqa: E501
                )

    @app.command(name="ingest-source-remove")
    def ingest_source_remove(
        path: Path = typer.Argument(..., help="Root path to remove from the source registry"),
    ):
        """Remove a path from the ingest source registry."""
        source_store = get_ingest_source_store()
        if source_store.remove(path):
            console.print(f"[green]Removed:[/green] {path}")
        else:
            console.print(f"[yellow]Not found:[/yellow] {path}")

    @app.command(name="ingest-source-disable")
    def ingest_source_disable(
        path: Path = typer.Argument(..., help="Root path to disable"),
    ):
        """Disable a source (skip during refresh without removing it)."""
        source_store = get_ingest_source_store()
        if source_store.set_enabled(path, False):
            console.print(f"[green]Disabled:[/green] {path}")
        else:
            console.print(f"[yellow]Not found:[/yellow] {path}")

    @app.command(name="ingest-source-enable")
    def ingest_source_enable(
        path: Path = typer.Argument(..., help="Root path to enable"),
    ):
        """Re-enable a previously disabled source."""
        source_store = get_ingest_source_store()
        if source_store.set_enabled(path, True):
            console.print(f"[green]Enabled:[/green] {path}")
        else:
            console.print(f"[yellow]Not found:[/yellow] {path}")

    @app.command(name="ingest-source-interval")
    def ingest_source_interval(
        path: Path = typer.Argument(..., help="Root path to update"),
        minutes: int = typer.Argument(..., help="New refresh interval in minutes"),
    ):
        """Change the refresh interval for a source."""
        source_store = get_ingest_source_store()
        if source_store.set_interval(path, minutes):
            console.print(f"[green]Updated:[/green] {path} → {minutes}m interval")
        else:
            console.print(f"[yellow]Not found:[/yellow] {path}")
