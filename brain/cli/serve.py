"""Local daemon command for desktop/UI integration."""

from __future__ import annotations

import os

import typer

from brain.serve import create_serve_app, ensure_local_auth_token

from ._factory import _ensure_initialized, console


_UNSAFE_LOCAL_OVERRIDE_ENV = "SB_UNSAFE_LOCAL_OK"


def _unsafe_local_override_enabled() -> bool:
    return str(os.environ.get(_UNSAFE_LOCAL_OVERRIDE_ENV) or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def register(app: typer.Typer) -> None:
    @app.command("serve")
    def serve_cmd(
        port: int = typer.Option(
            8765, "--port", min=1, max=65535, help="Daemon port on localhost."
        ),
        token: str | None = typer.Option(
            None,
            "--token",
            help="Explicit auth token (also persisted to local auth file).",
        ),
        no_auth: bool = typer.Option(
            False,
            "--no-auth",
            help="Disable token auth for local development only.",
        ),
        no_approvals: bool = typer.Option(
            False,
            "--no-approvals",
            help="Disable approval gating for side-effecting /cli/run commands.",
        ),
        grpc_port: int = typer.Option(
            0,
            "--grpc-port",
            min=0,
            max=65535,
            help="Optional local gRPC A2A port (0 disables).",
        ),
        log_level: str = typer.Option("info", "--log-level", help="Uvicorn log level."),
    ) -> None:
        """Start localhost API server for UI clients (command parity daemon)."""
        _ensure_initialized()
        unsafe_override = _unsafe_local_override_enabled()
        if (no_auth or no_approvals) and not unsafe_override:
            console.print(
                f"[red]Unsafe local serve flags require {_UNSAFE_LOCAL_OVERRIDE_ENV}=1.[/red]"
            )
            raise typer.Exit(code=1)
        try:
            import uvicorn
        except Exception as exc:  # pragma: no cover - runtime dependency path
            raise RuntimeError("uvicorn is required to run sb serve.") from exc

        auth_token = None
        auth_path = None
        if not no_auth:
            auth_token, auth_path = ensure_local_auth_token(explicit_token=token)
            console.print(f"[dim]Auth token file:[/dim] {auth_path}")
        else:
            console.print("[yellow]Auth disabled for localhost daemon.[/yellow]")
        if not no_approvals:
            console.print("[dim]Approval inbox enforced for side-effecting CLI runs.[/dim]")
        else:
            console.print("[yellow]Approval inbox disabled for CLI runs.[/yellow]")
        if no_auth or no_approvals:
            console.print(
                f"[yellow]Unsafe local override active via {_UNSAFE_LOCAL_OVERRIDE_ENV}.[/yellow]"
            )

        api_app = create_serve_app(
            auth_token=auth_token,
            enforce_approvals=not no_approvals,
            grpc_port=(grpc_port if grpc_port > 0 else None),
        )
        grpc_server = None
        if grpc_port > 0:
            from brain.a2a import create_a2a_grpc_server

            grpc_server = create_a2a_grpc_server(
                settings=api_app.state.settings,
                event_log=api_app.state.services.event_log,
                auth_token=auth_token,
            )
            bound_port = grpc_server.add_insecure_port(f"127.0.0.1:{grpc_port}")
            if bound_port <= 0:
                console.print(f"[red]Failed to bind gRPC daemon:[/red] 127.0.0.1:{grpc_port}")
                raise typer.Exit(code=1)
            grpc_server.start()
            console.print(f"[green]SecondBrain gRPC:[/green] 127.0.0.1:{bound_port}")
        console.print(f"[green]SecondBrain daemon:[/green] http://127.0.0.1:{port}")
        try:
            uvicorn.run(api_app, host="127.0.0.1", port=port, log_level=log_level)
        finally:
            if grpc_server is not None:
                grpc_server.stop(grace=2)
