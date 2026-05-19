"""``sb daemon`` CLI — lifecycle and inspection for the SB daemon."""

from __future__ import annotations

import datetime as _dt
import json
import subprocess

import typer

from brain.cli._factory import console
from brain.daemon.heartbeat import DEFAULT_TICK_SECONDS
from brain.daemon.service import (
    RestartResult,
    StartResult,
    StopResult,
    build_default_workers,
    daemon_log_path,
    restart_daemon,
    run_foreground,
    start_daemon,
    stop_daemon,
)
from brain.daemon.service import (
    status as read_status,
)
from brain.daemon.supervisor import Supervisor, SupervisorConfig


def register(app: typer.Typer) -> None:
    @app.command("start")
    def daemon_start(
        foreground: bool = typer.Option(
            False,
            "--foreground",
            "-f",
            help="Run in the current terminal instead of detaching.",
        ),
        tick_seconds: int = typer.Option(
            DEFAULT_TICK_SECONDS,
            "--tick-seconds",
            "-t",
            help="Supervisor tick interval (seconds).",
        ),
        wait_seconds: float = typer.Option(
            5.0,
            "--wait",
            help="Seconds to wait for first heartbeat before returning.",
        ),
    ) -> None:
        """Start the SB daemon (detaches to background by default)."""
        if foreground:
            console.print(
                f"[dim]Starting daemon in foreground; tick={tick_seconds}s. Ctrl-C to stop.[/dim]"
            )
            run_foreground(tick_seconds=tick_seconds)
            return

        result: StartResult = start_daemon(
            tick_seconds=tick_seconds,
            wait_for_heartbeat_s=wait_seconds,
        )
        if result.started:
            console.print(f"[green]{result.message}[/green]")
            console.print(f"[dim]log: {result.log_path}[/dim]")
        else:
            console.print(f"[yellow]{result.message}[/yellow]")
            if result.pid:
                console.print(
                    f"[dim]tip: `sb daemon status` or `sb daemon stop` on pid {result.pid}[/dim]"
                )
            raise typer.Exit(1)

    @app.command("restart")
    def daemon_restart(
        tick_seconds: int = typer.Option(
            DEFAULT_TICK_SECONDS,
            "--tick-seconds",
            "-t",
            help="Supervisor tick interval (seconds) for the new daemon.",
        ),
        wait_seconds: float = typer.Option(
            5.0,
            "--wait",
            help="Seconds to wait for first heartbeat before returning.",
        ),
        timeout: float = typer.Option(
            30.0,
            "--timeout",
            help="Seconds to wait for graceful stop before starting again.",
        ),
        force: bool = typer.Option(
            False,
            "--force",
            help="Send SIGKILL instead of SIGTERM when stopping the current daemon.",
        ),
    ) -> None:
        """Restart the SB daemon, starting it if it is not running."""
        result: RestartResult = restart_daemon(
            tick_seconds=tick_seconds,
            wait_for_heartbeat_s=wait_seconds,
            stop_timeout_s=timeout,
            force=force,
        )
        if result.restarted:
            if result.stop_result.stopped:
                console.print(f"[green]{result.stop_result.message}[/green]")
            else:
                console.print(f"[dim]{result.stop_result.message}; starting daemon[/dim]")
            console.print(f"[green]{result.message}[/green]")
            if result.start_result is not None:
                console.print(f"[dim]log: {result.start_result.log_path}[/dim]")
            return

        console.print(f"[yellow]{result.message}[/yellow]")
        if result.start_result is not None:
            console.print(f"[dim]log: {result.start_result.log_path}[/dim]")
        raise typer.Exit(1)

    @app.command("stop")
    def daemon_stop(
        timeout: float = typer.Option(
            30.0, "--timeout", "-t", help="Seconds to wait for graceful SIGTERM."
        ),
        force: bool = typer.Option(False, "--force", help="Send SIGKILL instead of SIGTERM."),
    ) -> None:
        """Stop the running daemon (SIGTERM; --force for SIGKILL)."""
        result: StopResult = stop_daemon(timeout_s=timeout, force=force)
        if result.stopped:
            console.print(f"[green]{result.message}[/green]")
            return
        console.print(f"[yellow]{result.message}[/yellow]")
        raise typer.Exit(1)

    @app.command("status")
    def daemon_status(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Show daemon runtime status + worker stats."""
        state = read_status()
        if json_out:
            typer.echo(json.dumps(state.to_dict(), indent=2))
            return

        console.print(f"[bold]runtime_status[/bold]: {state.runtime_status.value}")
        if state.pid:
            alive = "alive" if state.pid_alive else "[red]dead[/red]"
            console.print(f"[bold]pid[/bold]:            {state.pid}  ({alive})")
        if state.started_at:
            console.print(f"[bold]started_at[/bold]:     {_fmt_epoch(state.started_at)}")
        if state.last_tick_at:
            console.print(
                f"[bold]last_tick_at[/bold]:   {_fmt_epoch(state.last_tick_at)}  "
                f"({state.stale_for_seconds:.1f}s ago)"
            )
        console.print(f"[bold]tick_count[/bold]:     {state.tick_count}")
        console.print(f"[bold]tick_seconds[/bold]:   {state.tick_seconds}")

        if state.workers:
            from rich.table import Table

            table = Table(show_header=True, header_style="bold")
            table.add_column("worker")
            table.add_column("ticks", justify="right")
            table.add_column("errors", justify="right")
            table.add_column("last_ms", justify="right")
            table.add_column("last")
            for name, ws in state.workers.items():
                last = (
                    json.dumps(ws.last_payload, ensure_ascii=False)[:60] if ws.last_payload else "—"
                )
                table.add_row(
                    name,
                    str(ws.ticks_run),
                    str(ws.errors),
                    f"{ws.last_duration_ms:.1f}",
                    last,
                )
            console.print(table)

    @app.command("tick")
    def daemon_tick(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Run one tick of the default worker set synchronously (for dev/test).

        Useful when you want to verify the sweeper or task-queue without
        starting the daemon in the background.
        """
        workers = build_default_workers()
        sup = Supervisor(
            workers,
            SupervisorConfig(install_signal_handlers=False),
        )
        report = sup.tick_once()
        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "tick_number": report.tick_number,
                        "worker_reports": report.worker_reports,
                    },
                    indent=2,
                )
            )
            return
        console.print(f"[bold]tick_number[/bold]: {report.tick_number}")
        for worker_name, payload in report.worker_reports.items():
            console.print(f"  [dim]{worker_name}[/dim]  {json.dumps(payload, ensure_ascii=False)}")

    @app.command("logs")
    def daemon_logs(
        follow: bool = typer.Option(
            False, "--follow", "-f", help="Stream new log lines (tail -f)."
        ),
        lines: int = typer.Option(100, "--lines", "-n", help="Show last N lines."),
    ) -> None:
        """Tail the daemon log file."""
        log_path = daemon_log_path()
        if not log_path.exists():
            console.print(f"[dim]No log yet at {log_path}[/dim]")
            raise typer.Exit(0)
        cmd = ["tail", f"-{int(max(1, lines))}"]
        if follow:
            cmd.append("-f")
        cmd.append(str(log_path))
        try:
            subprocess.run(cmd, check=False)  # noqa: S603 — tail, fixed args
        except FileNotFoundError:
            console.print("[red]`tail` not on PATH.[/red]")
            raise typer.Exit(1)

    @app.command("fleet")
    def daemon_fleet(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
        stale_after: float = typer.Option(
            90.0,
            "--stale-after",
            min=1.0,
            help="Seconds after which a heartbeat counts as stale.",
        ),
    ) -> None:
        """List per-host serve-daemon heartbeats (alive / stale)."""
        from brain.config import get_state_dir
        from brain.runtime.heartbeat import list_daemons

        daemons = list_daemons(get_state_dir(), stale_after_seconds=stale_after)
        if json_out:
            typer.echo(json.dumps([d.to_dict() for d in daemons], indent=2))
            return
        if not daemons:
            console.print("[dim]No heartbeats found.[/dim]")
            return
        from rich.table import Table

        table = Table(show_header=True, header_style="bold")
        table.add_column("host")
        table.add_column("pid", justify="right")
        table.add_column("status")
        table.add_column("age (s)", justify="right")
        table.add_column("alive")
        table.add_column("step")
        for d in daemons:
            alive_label = "[green]yes[/green]" if d.alive else "[red]no[/red]"
            table.add_row(
                d.host,
                str(d.pid),
                d.status,
                f"{d.age_seconds:.1f}",
                alive_label,
                d.step or "—",
            )
        console.print(table)


def _fmt_epoch(epoch: float) -> str:
    try:
        return _dt.datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return str(epoch)
