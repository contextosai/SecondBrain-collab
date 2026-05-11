"""sb cache — inspect and manage the LLM response cache."""

from __future__ import annotations

import typer

cache_app = typer.Typer(help="Manage the LLM response cache.")


def register(app: typer.Typer) -> None:
    app.add_typer(cache_app, name="cache")


def _get_cache() -> "ResponseCache":  # noqa: F821
    from brain.cache import ResponseCache
    from brain.config import get_settings

    settings = get_settings()
    db_path = getattr(getattr(settings, "paths", None), "response_cache_db_path", None)
    return ResponseCache(db_path=db_path)


@cache_app.command("status")
def cache_status() -> None:
    """Show cache statistics."""
    try:
        import rich
        from rich import print as rprint
        from rich.table import Table
    except ImportError:
        rich = None  # type: ignore[assignment]

    cache = _get_cache()
    stats = cache.status()

    if rich:
        table = Table(title="LLM Response Cache", show_header=False, min_width=50)
        table.add_column("Key", style="cyan", no_wrap=True)
        table.add_column("Value")
        for k, v in stats.items():
            if k == "oldest_alive_ts" and v:
                import datetime

                v = datetime.datetime.fromtimestamp(float(v)).strftime("%Y-%m-%d %H:%M:%S")
            table.add_row(k, str(v))
        rprint(table)
    else:
        for k, v in stats.items():
            print(f"{k}: {v}")


@cache_app.command("clear")
def cache_clear(
    expired_only: bool = typer.Option(False, "--expired-only", help="Remove only expired entries."),
) -> None:
    """Clear cached responses."""
    scope = "expired entries" if expired_only else "all entries"
    if not expired_only:
        confirm = typer.confirm(f"Clear {scope} from the response cache?")
        if not confirm:
            raise typer.Abort()
    cache = _get_cache()
    deleted = cache.clear(expired_only=expired_only)
    typer.echo(f"Removed {deleted} entr{'y' if deleted == 1 else 'ies'} ({scope}).")
