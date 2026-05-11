"""``sb backup`` --- create a timestamped file-level state backup."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

console = Console()


def _dir_size_mb(path: Path) -> float:
    total = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    return round(total / (1024 * 1024), 2)


def register(app: typer.Typer) -> None:
    """Register the ``sb backup`` command."""

    @app.command("backup")
    def backup_cmd(
        out: Optional[Path] = typer.Option(
            None,
            "--out",
            help="Parent directory for the backup (default: sibling of state dir).",
        ),
    ) -> None:
        """Create a timestamped backup of SecondBrain state (SQLite + vectors + artifacts).

        Examples:

            sb backup
            sb backup --out /tmp/sb-backups
        """
        from brain.config import get_settings

        settings = get_settings()
        state_dir = settings.paths.state_dir

        if not state_dir.is_dir():
            console.print(f"[red]State directory not found:[/red] {state_dir}")
            raise typer.Exit(code=1)

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        parent = out or state_dir.parent
        backup_dir = parent / f"secondbrain-backup-{stamp}"

        if backup_dir.exists():
            console.print(f"[red]Backup directory already exists:[/red] {backup_dir}")
            raise typer.Exit(code=1)

        # Copy everything except SQLite DB files (they need VACUUM INTO)
        db_names = {
            "runtime.db",
            "runtime.db-wal",
            "runtime.db-shm",
            "memory.db",
            "memory.db-wal",
            "memory.db-shm",
            "knowledge.db",
            "knowledge.db-wal",
            "knowledge.db-shm",
            "work.db",
            "work.db-wal",
            "work.db-shm",
            "travel.db",
            "travel.db-wal",
            "travel.db-shm",
            "antahkarana.db",
            "antahkarana.db-wal",
            "antahkarana.db-shm",
        }

        def _ignore_dbs(directory: str, contents: list[str]) -> list[str]:
            if Path(directory) == state_dir:
                return [c for c in contents if c in db_names]
            return []

        console.print(f"[dim]Backing up {state_dir} ...[/dim]")
        shutil.copytree(state_dir, backup_dir, ignore=_ignore_dbs)

        # WAL-safe SQLite backup via VACUUM INTO
        for db_name in (
            "runtime.db",
            "memory.db",
            "knowledge.db",
            "work.db",
            "travel.db",
            "antahkarana.db",
        ):
            db_path = state_dir / db_name
            if not db_path.is_file():
                continue
            backup_db = backup_dir / db_name
            try:
                conn = sqlite3.connect(str(db_path))
                conn.execute(f"VACUUM INTO '{backup_db}'")
                conn.close()
                console.print(f"[green]OK[/green] SQLite backup via VACUUM INTO ({db_name})")
            except Exception as exc:
                console.print(
                    f"[yellow]SQLite VACUUM INTO failed for {db_name} ({exc}), falling back to file copy[/yellow]"  # noqa: E501
                )
                shutil.copy2(db_path, backup_db)

        size_mb = _dir_size_mb(backup_dir)
        console.print(f"[green]OK[/green] Backup created: [bold]{backup_dir}[/bold] ({size_mb} MB)")
