"""Slash command: /reindex — clear and rebuild index from chat REPL."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.table import Table

from .base import CommandContext, confirm_mutating_command


class ReindexCommand:
    name = "reindex"
    aliases: tuple[str, ...] = ()
    help_text = "/reindex <path> --yes"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        # Parse optional flags
        force_yes = "--yes" in tokens or "-y" in tokens
        # Parse --include <globs>
        include_globs: list[str] = []
        remaining: list[str] = []
        skip_next = False
        for i, t in enumerate(tokens[1:], 1):
            if skip_next:
                skip_next = False
                continue
            if t in {"--yes", "-y"}:
                continue
            if t == "--include" and i + 1 < len(tokens):
                raw = tokens[i + 1]
                include_globs = [g.strip() for g in raw.split(",") if g.strip()]
                skip_next = True
                continue
            remaining.append(t)
        target_path_str = remaining[0] if remaining else None

        if not confirm_mutating_command(state, ctx, command_name="/reindex", force_yes=force_yes):
            return False

        from brain.cli._factory import get_file_hash_store, get_vector_store
        from brain.config import get_settings
        from brain.ingest import IngestOptions, IngestService

        settings = get_settings()
        target_path = Path(target_path_str) if target_path_str else settings.paths.vault

        if not target_path.exists():
            ctx.console.print(f"[red]Error:[/red] Path does not exist: {target_path}")
            return False

        vector_store = get_vector_store()
        file_hash_store = get_file_hash_store()

        # Clear
        vectors_cleared = vector_store.clear_all()
        ctx.console.print(f"  Cleared {vectors_cleared} embeddings.")
        hashes_cleared = file_hash_store.clear_all()
        ctx.console.print(f"  Cleared {hashes_cleared} hash records.")

        # Re-ingest
        ingest_service = IngestService(vector_store, file_hash_store, ctx.event_log)
        ingest_options = IngestOptions(
            supported_extensions=tuple(settings.ingest.supported_extensions),
            recursive=True,
            skip_hidden=settings.ingest.skip_hidden,
            trusted_root=target_path if target_path.is_dir() else target_path.parent,
            incremental=False,
            force=True,
            max_chunk_size=settings.chunking.max_chunk_size,
            overlap=settings.chunking.overlap,
            continue_on_error=True,
            include_globs=tuple(include_globs),
        )

        summary = ingest_service.ingest_path(target_path, ingest_options)

        ctx.event_log.log_event(
            event_type="reindex",
            actor="chat",
            inputs={"path": str(target_path)},
            outputs={
                "vectors_cleared": vectors_cleared,
                "hashes_cleared": hashes_cleared,
                "files_indexed": summary.indexed_count,
                "total_chunks": summary.total_chunks,
            },
        )

        # Summary
        table = Table(title="Reindex Summary")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", justify="right", style="green")
        table.add_row("Embeddings cleared", str(vectors_cleared))
        table.add_row("Hash records cleared", str(hashes_cleared))
        table.add_row("Files re-indexed", str(summary.indexed_count))
        table.add_row("Total chunks", str(summary.total_chunks))
        ctx.console.print(table)
        return False
