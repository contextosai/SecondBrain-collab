"""CLI commands for the codebase sensor.

Commands:
    sb codebase index        — walk the repo and populate the codebase index
    sb codebase status       — show index statistics
    sb codebase search       — substring search over symbols
    sb codebase promote      — promote module summaries into Chitta
    sb codebase working-set  — render a synthetic working-set context block
    sb codebase context      — generate the ambient repo briefing
    sb codebase lsp servers  — list installed language servers
    sb codebase lsp symbols  — fetch symbols for a file via LSP
"""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from brain.cli._factory import get_settings
from brain.codebase import CodebaseIndex, CodebaseSensor
from brain.codebase.sensor import SensorReport

_rc = Console()


def _index_for_settings() -> CodebaseIndex:
    settings = get_settings()
    return CodebaseIndex(settings.paths.codebase_db_path)


def _repo_root() -> Path:
    settings = get_settings()
    return Path(settings.shell_exec.cwd_root).resolve()


def register(app: typer.Typer) -> None:
    @app.command("index")
    def index_cmd(
        root: Path = typer.Option(
            None, "--root", help="Repo root to scan (default: configured cwd_root)"
        ),
        limit: int = typer.Option(0, "--limit", help="Stop after N files (0 = unlimited)"),
        clean: bool = typer.Option(
            False, "--clean", help="Remove files from index that no longer exist on disk"
        ),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Walk the repo, parse Python files, populate the codebase index."""
        repo_root = Path(root).resolve() if root else _repo_root()
        sensor = CodebaseSensor(repo_root)
        report = SensorReport()
        with _index_for_settings() as index:
            seen: set[str] = set()
            count = 0
            for result in sensor.scan(report):
                existing_sha = index.file_sha(result.file.path)
                if existing_sha != result.file.sha256:
                    index.upsert_file(result.file)
                    index.replace_symbols(result.file.path, result.symbols)
                seen.add(result.file.path)
                count += 1
                if limit and count >= limit:
                    break
            removed = 0
            if clean:
                for path in index.known_paths() - seen:
                    index.delete_file(path)
                    removed += 1
            stats = index.stats()

        payload = {
            "repo_root": str(repo_root),
            "files_scanned": report.files_scanned,
            "files_parsed": report.files_parsed,
            "files_skipped": report.files_skipped,
            "symbols_found": report.symbols_found,
            "syntax_errors": report.syntax_errors,
            "files_removed": removed,
            "index_file_count": stats.file_count,
            "index_symbol_count": stats.symbol_count,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        typer.echo(f"scanned {report.files_scanned} files in {repo_root}")
        typer.echo(
            f"  parsed={report.files_parsed} "
            f"skipped={report.files_skipped} "
            f"syntax_errors={report.syntax_errors}"
        )
        typer.echo(f"  symbols_found={report.symbols_found}")
        if clean:
            typer.echo(f"  removed_stale={removed}")
        typer.echo(f"index now: files={stats.file_count} symbols={stats.symbol_count}")

    @app.command("status")
    def status_cmd(
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Show codebase index statistics."""
        with _index_for_settings() as index:
            stats = index.stats()
        payload = {
            "file_count": stats.file_count,
            "symbol_count": stats.symbol_count,
            "last_indexed_at": stats.last_indexed_at,
            "by_kind": stats.by_kind,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        typer.echo(f"files: {stats.file_count}")
        typer.echo(f"symbols: {stats.symbol_count}")
        typer.echo(f"last_indexed_at: {stats.last_indexed_at or '(never)'}")
        if stats.by_kind:
            typer.echo("by kind:")
            for kind, cnt in sorted(stats.by_kind.items()):
                typer.echo(f"  {kind:16s} {cnt}")

    @app.command("search")
    def search_cmd(
        query: str = typer.Argument(..., help="Substring to find in symbol names"),
        kind: str = typer.Option(
            None, "--kind", help="Filter by kind (class, function, method, ...)"
        ),
        limit: int = typer.Option(25, "--limit", help="Max results"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Search the symbol index by substring."""
        with _index_for_settings() as index:
            hits = index.search_symbols(query, kind=kind, limit=limit)
        if json_out:
            payload = [
                {
                    "name": h.symbol.name,
                    "qualified_name": h.symbol.qualified_name,
                    "kind": h.symbol.kind.value,
                    "file_path": h.file_path,
                    "line_start": h.symbol.line_start,
                    "line_end": h.symbol.line_end,
                    "signature": h.symbol.signature,
                    "is_public": h.symbol.is_public,
                }
                for h in hits
            ]
            typer.echo(json.dumps(payload, indent=2))
            return
        if not hits:
            typer.echo(f"(no matches for '{query}')")
            return
        table = Table(title=f"symbols matching '{query}'")
        table.add_column("kind", style="cyan")
        table.add_column("qualified", style="bold")
        table.add_column("file:line")
        for h in hits:
            table.add_row(
                h.symbol.kind.value,
                h.symbol.qualified_name,
                f"{h.file_path}:{h.symbol.line_start}",
            )
        _rc.print(table)

    @app.command("working-set")
    def working_set_cmd(
        paths: list[str] = typer.Option(
            None,
            "--path",
            help="Repo-relative file path to mark as touched (repeatable).",
        ),
        symbols: list[str] = typer.Option(
            None,
            "--symbol",
            help="Qualified symbol name to mark as touched (repeatable).",
        ),
        reason: str = typer.Option("read", "--reason", help="Reason for the touch"),
        markdown: bool = typer.Option(
            False, "--markdown", help="Render compact markdown for LLM injection"
        ),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Build a WorkingSet from --path/--symbol flags and print its enriched view."""
        from brain.codebase import WorkingSet, enrich

        ws = WorkingSet()
        if paths:
            ws.touch_files(paths, reason=reason)
        if symbols:
            ws.touch_symbols(symbols, reason="inspect")
        with _index_for_settings() as index:
            ctx = enrich(ws, index)
        if markdown:
            typer.echo(ctx.to_markdown())
            return
        if json_out:
            typer.echo(json.dumps(ctx.to_dict(), indent=2))
            return
        typer.echo(
            f"files: {len(ctx.files)} (unindexed: {len(ctx.unknown_files)})  "
            f"extra symbols: {len(ctx.symbols_extra)}"
        )
        for fc in ctx.files:
            module = fc.file.module_dotted if fc.file else "(unindexed)"
            typer.echo(f"  {fc.entry.key:40s} {module}")
            for s in fc.public_symbols:
                typer.echo(f"      {s.kind.value:8s} {s.name} (line {s.line_start})")

    @app.command("context")
    def context_cmd(
        focus: str = typer.Option(
            None, "--focus", help="Filter modules whose dotted name or path contains this substring"
        ),
        out: Path = typer.Option(
            None, "--out", help="Write the document to this path (otherwise stdout)"
        ),
        max_packages: int = typer.Option(12, "--max-packages"),
        samples_per_package: int = typer.Option(5, "--samples-per-package"),
        max_top_modules: int = typer.Option(15, "--max-top-modules"),
        recent_commits: int = typer.Option(10, "--recent-commits"),
        json_out: bool = typer.Option(False, "--json", help="JSON output (forces stdout)"),
    ) -> None:
        """Generate an ambient context document from the codebase index."""
        from brain.codebase import build_context_document

        repo_root = _repo_root()
        with _index_for_settings() as index:
            doc = build_context_document(
                index,
                repo_root=repo_root,
                focus=focus,
                max_packages=max_packages,
                samples_per_package=samples_per_package,
                max_top_modules=max_top_modules,
                recent_commits=recent_commits,
            )
        if json_out:
            typer.echo(json.dumps(doc.to_dict(), indent=2))
            return
        rendered = doc.to_markdown()
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(rendered)
            typer.echo(f"wrote {out}")
            return
        typer.echo(rendered)

    @app.command("docs-index")
    def docs_index_cmd(
        docs_root: Path = typer.Option(
            None, "--docs-root", help="docs/ directory (default: <repo>/docs)"
        ),
        write: bool = typer.Option(
            False, "--write", help="Write INDEX.md to docs_root (otherwise stdout)"
        ),
        exclude: list[str] = typer.Option(
            None, "--exclude", help="Subdir name to skip (repeatable; default: archive)"
        ),
        json_out: bool = typer.Option(False, "--json", help="JSON output (forces stdout)"),
    ) -> None:
        """Build the progressive-disclosure docs index for the docs/ tree."""
        from brain.codebase.docs_index import (
            build_docs_index,
            write_docs_index,
        )

        root = Path(docs_root).resolve() if docs_root else (_repo_root() / "docs")
        if not root.is_dir():
            typer.echo(f"error: docs root not found: {root}")
            raise typer.Exit(code=1)
        excluded = list(exclude) if exclude else ["archive"]

        if json_out:
            idx = build_docs_index(root, exclude_dirs=excluded)
            typer.echo(json.dumps(idx.to_dict(), indent=2))
            return

        if write:
            out = write_docs_index(root, exclude_dirs=excluded)
            typer.echo(f"wrote {out}")
            return

        idx = build_docs_index(root, exclude_dirs=excluded)
        typer.echo(idx.to_markdown())

    lsp_app = typer.Typer(help="LSP bridge — talk to language servers.")
    app.add_typer(lsp_app, name="lsp")

    @lsp_app.command("servers")
    def lsp_servers_cmd(
        language: str = typer.Option(None, "--language", help="Filter by language"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """List installed LSP servers detected on PATH."""
        from brain.codebase.lsp import available_servers

        servers = available_servers(language=language)
        payload = [{"name": s.name, "language": s.language, "command": s.command} for s in servers]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not servers:
            typer.echo("(no LSP servers found on PATH)")
            return
        for s in servers:
            typer.echo(f"  {s.name:32s} {s.language:10s} {' '.join(s.command)}")

    @lsp_app.command("symbols")
    def lsp_symbols_cmd(
        file: Path = typer.Argument(..., help="Path to source file"),
        language: str = typer.Option("python", "--language"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Fetch symbols for a file via the auto-detected LSP server."""
        from brain.codebase.lsp import probe_file

        result = probe_file(file.resolve(), language=language, repo_root=_repo_root())
        if not result.ok:
            typer.echo(f"error: {result.error or 'unknown'}")
            raise typer.Exit(code=1)
        if json_out:
            payload = {
                "server": result.server.name if result.server else None,
                "symbols": [
                    {
                        "name": s.name,
                        "qualified_name": s.qualified_name,
                        "kind": s.kind.value,
                        "line_start": s.line_start,
                        "line_end": s.line_end,
                        "parent": s.parent_qualified,
                        "signature": s.signature,
                    }
                    for s in result.symbols
                ],
            }
            typer.echo(json.dumps(payload, indent=2))
            return
        typer.echo(f"server: {result.server.name if result.server else '(none)'}")
        for s in result.symbols:
            typer.echo(
                f"  {s.kind.value:8s} {s.qualified_name:40s} lines {s.line_start}-{s.line_end}"
            )

    @app.command("promote")
    def promote_cmd(
        limit: int = typer.Option(0, "--limit", help="Stop after N files (0 = unlimited)"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Promote module summaries/docstrings into Chitta as ``code`` memories."""
        from brain.antahkarana.chitta.store import ChittaStore
        from brain.codebase.bridge import ChittaCodeBridge

        settings = get_settings()
        chitta = ChittaStore(settings.paths.antahkarana_db_path)
        with _index_for_settings() as index:
            bridge = ChittaCodeBridge(index, chitta)
            report = bridge.promote_all(limit=limit or None)

        payload = {
            "files_considered": report.files_considered,
            "files_promoted": report.files_promoted,
            "files_skipped": report.files_skipped,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        typer.echo(
            f"considered={report.files_considered} "
            f"promoted={report.files_promoted} "
            f"skipped={report.files_skipped}"
        )
